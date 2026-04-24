from __future__ import annotations

import os
import time
import json
import uuid
import hashlib
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from app.db import Db
from app.http_client import make_async_client
from app.importer import (
    atomic_move,
    compute_destination,
    detect_ext_from_file,
    download_with_media_downloader,
    download_to_partial,
    guess_ext_from_url,
    maybe_fetch_cover,
    minimal_metadata,
    sha256_file,
    tag_audio,
    transcode_to_mp3,
)
from app.models import DownloadResponse, RadarCandidate, RadarFeedResponse, RadarTracksResponse, ScanStatusResponse, TrackOut
from app.navidrome import NavidromeClient, extract_scan_status
from app.providers.internet_archive import InternetArchiveProvider
from app.providers.jamendo import JamendoProvider
from app.providers.media_extractor import OpenMediaExtractor
from app.radar import RadarService
from app.settings import settings

app = FastAPI(title="Music Radar", version="1.0.0")
app.router.redirect_slashes = False

# Android APK can be on another host; allow all origins by default (LAN service).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def _startup() -> None:
    app.state.db = Db(settings.DB_PATH)
    await app.state.db.connect()
    app.state.http = make_async_client()
    app.state.navidrome = NavidromeClient(
        base_url=settings.NAVIDROME_URL,
        user=settings.NAVIDROME_USER,
        password=settings.NAVIDROME_PASSWORD,
        client=settings.NAVIDROME_CLIENT,
    )
    app.state.archive = InternetArchiveProvider()
    app.state.jamendo = JamendoProvider(settings.JAMENDO_CLIENT_ID) if settings.JAMENDO_CLIENT_ID else None
    app.state.media_extractor = OpenMediaExtractor()
    app.state.radar = RadarService(
        db=app.state.db,
        navidrome=app.state.navidrome,
        archive=app.state.archive,
        jamendo=app.state.jamendo,
    )


@app.on_event("shutdown")
async def _shutdown() -> None:
    http: httpx.AsyncClient = app.state.http
    await http.aclose()
    db: Db = app.state.db
    await db.close()


def _friendly_error(msg: str, status: int = 400) -> HTTPException:
    return HTTPException(status_code=status, detail={"message": msg})


def _to_track_out(c: RadarCandidate) -> TrackOut:
    title = (c.title or "").strip() or "Unknown title"
    artist = (c.artist or "").strip() or "Unknown artist"
    return TrackOut(
        id=c.id,
        source=str(c.source),
        sourceId=str(c.sourceId),
        title=title,
        artist=artist,
        durationSeconds=c.duration if c.duration is not None else None,
        coverUrl=c.coverUrl,
        previewUrl=c.previewUrl,
        downloadUrl=c.downloadUrl,
        downloadable=bool(c.downloadable),
        state=c.state if c.state in ("not-downloaded", "imported", "failed") else "not-downloaded",
        score=int(c.score) if c.score is not None else None,
    )


def _stable_track_id(source: str, source_id: str) -> str:
    # Stable id helps client keep playback state / dedupe UI.
    return f"{source}:{source_id}"


def _feed_params(
    *,
    mode: str,
    q: str | None,
    mood: str | None,
    genre: str | None,
) -> dict[str, Any]:
    return {
        "mode": (mode or "").strip() or "for-you",
        "q": (" ".join((q or "").strip().split()) if q is not None else None),
        "mood": (mood or "").strip() if mood else None,
        "genre": (genre or "").strip() if genre else None,
    }


def _make_feed_id(params: dict[str, Any]) -> str:
    raw = json.dumps(params, sort_keys=True, ensure_ascii=False).encode("utf-8")
    h = hashlib.sha1(raw).hexdigest()[:12]
    return f"{h}-{uuid.uuid4().hex[:12]}"


async def _build_candidates_for_feed(
    *,
    params: dict[str, Any],
    needed: int,
    force: bool,
) -> list[RadarCandidate]:
    http: httpx.AsyncClient = app.state.http
    radar: RadarService = app.state.radar

    mode = str(params.get("mode") or "for-you")
    q = str(params.get("q") or "").strip()
    mood = str(params.get("mood") or "").strip()
    genre = str(params.get("genre") or "").strip()

    if mode == "for-you":
        built, _cache_hit = await radar.get_or_build(http, force=force, target_limit=needed)
        return list(built.items or [])

    # Other modes: deterministic query string.
    base_q = "music"
    if mode == "new":
        base_q = "new music"
    elif mode == "charts":
        base_q = "top songs"
    elif mode == "moods":
        base_q = mood or "mood music"
    elif mode == "genres":
        base_q = genre or "genre music"

    final_q = " ".join([x for x in [q, base_q] if x]).strip() or base_q
    cap = max(1, min(needed, 200))
    cands = await radar.search_candidates(http, query=final_q, limit=cap)
    return cands


async def _feed_response(
    *,
    mode: str,
    q: str | None,
    mood: str | None,
    genre: str | None,
    limit: int,
    offset: int,
    feed_id: str | None,
    force: bool,
) -> RadarFeedResponse:
    db: Db = app.state.db
    await db.feed_sessions_prune_expired()

    if limit < 1:
        limit = 20
    if limit > 50:
        limit = 50
    if offset < 0:
        offset = 0

    params = _feed_params(mode=mode, q=q, mood=mood, genre=genre)
    ttl = max(settings.CACHE_TTL_SECONDS, 3600)

    session = await db.feed_get(feed_id) if feed_id else None
    if session and isinstance(session.get("params"), dict) and session.get("params") != params:
        session = None

    if not session:
        fid = feed_id or _make_feed_id(params)
        # build enough to cover requested page
        needed = min(200, max(20, offset + limit))
        cands = await _build_candidates_for_feed(params=params, needed=needed, force=force)

        ids: list[str] = []
        for c in cands:
            if not c.sourceId:
                continue
            if not c.id:
                c.id = _stable_track_id(str(c.source), str(c.sourceId))
            ids.append(c.id)
            await db.radar_item_put(c.id, c.key, c.model_dump(), ttl_seconds=ttl)

        seen: set[str] = set()
        uniq_ids: list[str] = []
        for x in ids:
            if x in seen:
                continue
            seen.add(x)
            uniq_ids.append(x)

        await db.feed_put(feed_id=fid, params=params, ids=uniq_ids, ttl_seconds=ttl)
        session = {"params": params, "ids": uniq_ids}
        feed_id = fid

    fid = str(feed_id or _make_feed_id(params))
    ids = list(session.get("ids") or [])
    page_ids = ids[offset : offset + limit]

    payloads = await db.radar_items_get_many(page_ids)
    tracks: list[TrackOut] = []
    for tid in page_ids:
        p = payloads.get(tid)
        if not isinstance(p, dict):
            continue
        try:
            c = RadarCandidate.model_validate(p)
            tracks.append(_to_track_out(c))
        except Exception:
            continue

    next_offset = offset + len(page_ids)
    has_more = next_offset < len(ids)
    return RadarFeedResponse(
        tracks=tracks,
        feedId=fid,
        nextOffset=(next_offset if has_more else None),
        hasMore=has_more,
    )


async def _radar_payload(*, force: bool) -> RadarTracksResponse:
    radar: RadarService = app.state.radar
    http: httpx.AsyncClient = app.state.http
    built, _cache_hit = await radar.get_or_build(http, force=force)
    tracks = [_to_track_out(x) for x in (built.items or [])]
    return RadarTracksResponse(tracks=tracks, items=[t.model_dump() for t in tracks])


async def _search_payload(*, q: str, limit: int) -> RadarTracksResponse:
    qn = " ".join((q or "").strip().split())
    if len(qn) < 1:
        raise _friendly_error("q is required", status=400)
    if limit < 1:
        raise _friendly_error("limit must be >= 1", status=400)
    if limit > 50:
        limit = 50

    http: httpx.AsyncClient = app.state.http
    db: Db = app.state.db
    radar: RadarService = app.state.radar

    cands = await radar.search_candidates(http, query=qn, limit=limit)
    # Ensure stable ids and persist to radar_items so /api/tracks/{id}/download can resolve items
    # even for search results (not only for /api/radar cached picks).
    for c in cands:
        c.id = _stable_track_id(str(c.source), str(c.sourceId))
        await db.radar_item_put(
            c.id,
            c.key,
            c.model_dump(),
            ttl_seconds=max(settings.CACHE_TTL_SECONDS, 3600),
        )

    state_map = await db.imported_get_state_map([c.key for c in cands])
    for c in cands:
        c.state = state_map.get(c.key, "not-downloaded")  # type: ignore[assignment]

    tracks = [_to_track_out(x) for x in cands]
    return RadarTracksResponse(tracks=tracks, items=[t.model_dump() for t in tracks])


@app.get("/", response_model=RadarTracksResponse)
async def api_root() -> RadarTracksResponse:
    # Some clients probe base URL; return canonical payload.
    return await _radar_payload(force=False)


@app.get("/api", response_model=RadarTracksResponse)
@app.get("/api/", response_model=RadarTracksResponse)
async def api_api_root() -> RadarTracksResponse:
    return await _radar_payload(force=False)


@app.get("/api/radar", response_model=RadarFeedResponse)
@app.get("/api/radar/", response_model=RadarFeedResponse)
async def api_radar(
    q: str | None = None,
    mode: str = Query("for-you"),
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0),
    feedId: str | None = None,
    mood: str | None = None,
    genre: str | None = None,
) -> RadarFeedResponse:
    # Backward-compatible: if q is passed, treat it as search.
    if q is not None and q.strip():
        return await _feed_response(mode=mode, q=q, mood=mood, genre=genre, limit=limit, offset=offset, feed_id=feedId, force=False)
    return await _feed_response(mode=mode, q=None, mood=mood, genre=genre, limit=limit, offset=offset, feed_id=feedId, force=False)


@app.get("/api/radar/search", response_model=RadarFeedResponse)
@app.get("/api/radar/search/", response_model=RadarFeedResponse)
async def api_radar_search(
    q: str = Query(..., min_length=1),
    mode: str = Query("for-you"),
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0),
    feedId: str | None = None,
    mood: str | None = None,
    genre: str | None = None,
) -> RadarFeedResponse:
    return await _feed_response(mode=mode, q=q, mood=mood, genre=genre, limit=limit, offset=offset, feed_id=feedId, force=False)


@app.post("/api/radar/refresh", response_model=RadarFeedResponse)
@app.post("/api/radar/refresh/", response_model=RadarFeedResponse)
@app.get("/api/radar/refresh", response_model=RadarFeedResponse)
@app.get("/api/radar/refresh/", response_model=RadarFeedResponse)
async def api_radar_refresh(
    mode: str = Query("for-you"),
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0),
    feedId: str | None = None,
    mood: str | None = None,
    genre: str | None = None,
) -> RadarFeedResponse:
    return await _feed_response(mode=mode, q=None, mood=mood, genre=genre, limit=limit, offset=offset, feed_id=feedId, force=True)


@app.post("/api/tracks/{track_id}/download", response_model=DownloadResponse)
async def api_track_download(track_id: str) -> DownloadResponse:
    db: Db = app.state.db
    http: httpx.AsyncClient = app.state.http
    nav: NavidromeClient = app.state.navidrome

    item = await db.radar_item_get(track_id)
    if not item:
        return DownloadResponse(status="not_found", message="Трек не найден (истёк кэш радара)")

    key = str(item.get("source")) + ":" + str(item.get("sourceId"))
    source = str(item.get("source") or "")
    source_id = str(item.get("sourceId") or "")
    download_url = str(item.get("downloadUrl") or "")
    dl_headers: dict[str, str] | None = None
    downloadable = bool(item.get("downloadable"))
    archive: InternetArchiveProvider = app.state.archive
    media_extractor: OpenMediaExtractor = app.state.media_extractor

    existing_path_to_cleanup: Path | None = None
    existing = await db.imported_get(key)
    if existing:
        try:
            existing_path = str(existing.get("path") or "")
            if existing_path and Path(existing_path).exists():
                # If previously imported as .webm, allow re-import to a Navidrome-friendly container.
                if Path(existing_path).suffix.lower() == ".webm":
                    existing_path_to_cleanup = Path(existing_path)
                else:
                    # Best-effort: ensure tags exist (helps Navidrome display)
                    try:
                        meta = minimal_metadata(item)
                        title = meta.get("title") or item.get("title") or "Track"
                        artist = meta.get("artist") or item.get("artist") or "Unknown Artist"
                        album = meta.get("album") or item.get("album") or "Unknown Album"
                        genre = meta.get("genre") or item.get("genre")
                        cover_bytes = await maybe_fetch_cover(http, item.get("coverUrl"))
                        tag_audio(Path(existing_path), title=title, artist=artist, album=album, genre=genre, cover=cover_bytes)
                    except Exception:
                        pass
                    return DownloadResponse(status="already_imported", message="Трек уже импортирован", key=key, path=existing_path)
        except Exception:
            # If we can't verify file existence, fall back to treating as imported.
            return DownloadResponse(status="already_imported", message="Трек уже импортирован", key=key)
        # Stale DB entry (file was deleted/moved) — allow re-import.

    if source == "internet-archive" and (not download_url) and downloadable:
        try:
            resolved = await archive.resolve_mp3_download_url(http, source_id)
            if resolved:
                download_url = resolved
        except Exception:
            pass

    if (not download_url) and str(item.get("previewUrl") or "").strip():
        try:
            resolved = media_extractor.resolve_audio_url(str(item.get("previewUrl") or ""))
            if isinstance(resolved, dict) and resolved.get("audio_url"):
                download_url = str(resolved.get("audio_url"))
                extracted_headers = resolved.get("http_headers")
                if isinstance(extracted_headers, dict):
                    dl_headers = {str(k): str(v) for k, v in extracted_headers.items() if v is not None}
                downloadable = True
        except Exception:
            pass

    if not downloadable or not download_url:
        return DownloadResponse(status="not_downloadable", message="Не найден прямой файл для скачивания", key=key)

    inbox_dir = Path(settings.INBOX_DIR)
    music_dir = Path(settings.MUSIC_DIR)
    inbox_dir.mkdir(parents=True, exist_ok=True)

    final_inbox_path: Path | None = None
    try:
        looks_like_direct = bool(
            download_url.startswith("http://")
            or download_url.startswith("https://")
        ) and any(
            x in download_url.lower() for x in (".mp3", ".m4a", ".flac", ".ogg", ".wav", ".aac", ".webm")
        )

        if looks_like_direct:
            guessed_ext = guess_ext_from_url(download_url)
            partial_path = inbox_dir / f"{track_id}.partial"
            downloaded_path = inbox_dir / f"{track_id}.download"

            await download_to_partial(
                http,
                download_url,
                partial_path,
                headers=dl_headers,
                timeout_seconds=settings.DOWNLOAD_TIMEOUT_SECONDS,
            )
            os.replace(partial_path, downloaded_path)

            ext = detect_ext_from_file(downloaded_path) or guessed_ext
            final_inbox_path = inbox_dir / f"{track_id}{ext}"
            try:
                if final_inbox_path.exists():
                    final_inbox_path.unlink()
            except Exception:
                pass
            os.replace(downloaded_path, final_inbox_path)
        else:
            final_inbox_path = download_with_media_downloader(
                url=download_url, out_dir=inbox_dir, base_name=track_id
            )

        if final_inbox_path.suffix.lower() == ".webm":
            mp3_path = final_inbox_path.with_suffix(".mp3")
            transcode_to_mp3(final_inbox_path, mp3_path)
            try:
                final_inbox_path.unlink()
            except Exception:
                pass
            final_inbox_path = mp3_path
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 403:
            return DownloadResponse(status="error", message="Источник временно недоступен (403)", key=key)
        return DownloadResponse(status="error", message="Ошибка скачивания трека", key=key)
    except Exception as e:
        return DownloadResponse(status="error", message=f"Ошибка скачивания трека ({type(e).__name__})", key=key)

    assert final_inbox_path is not None
    ext = final_inbox_path.suffix.lower() or ".mp3"
    sha = sha256_file(final_inbox_path)
    existing_by_sha = await db.imported_get_by_sha(sha)
    if existing_by_sha:
        try:
            existing_sha_key = str(existing_by_sha.get("key") or "")
            existing_sha_path = str(existing_by_sha.get("path") or "")
            sha_path_exists = bool(existing_sha_path) and Path(existing_sha_path).exists()
        except Exception:
            existing_sha_key = ""
            existing_sha_path = ""
            sha_path_exists = True  # be conservative

        # If sha matches the same track key, treat as already imported only when file exists.
        if existing_sha_key == key and sha_path_exists:
            try:
                final_inbox_path.unlink()
            except Exception:
                pass
            return DownloadResponse(status="already_imported", message="Трек уже импортирован", key=key, path=existing_sha_path, sha256=sha)

        # If sha exists for another track and file exists, avoid duplicating bytes.
        if existing_sha_key and existing_sha_key != key and sha_path_exists:
            try:
                final_inbox_path.unlink()
            except Exception:
                pass
            return DownloadResponse(status="duplicate", message="Дубликат (файл уже есть в библиотеке)", key=key, path=existing_sha_path, sha256=sha)
        # Else: stale sha record (file missing) — continue with import.

    meta = minimal_metadata(item)
    # Fallbacks
    title = meta.get("title") or item.get("title") or "Track"
    artist = meta.get("artist") or item.get("artist") or "Unknown Artist"
    album = meta.get("album") or item.get("album") or "Unknown Album"
    genre = meta.get("genre") or item.get("genre")

    cover_bytes = await maybe_fetch_cover(http, item.get("coverUrl"))
    try:
        tag_audio(final_inbox_path, title=title, artist=artist, album=album, genre=genre, cover=cover_bytes)
    except Exception:
        # tagging is best-effort; don't fail import
        pass

    dst = compute_destination(music_dir=music_dir, artist=artist, album=album, title=title, ext=ext)
    try:
        atomic_move(final_inbox_path, dst)
    except Exception:
        # best-effort cleanup
        try:
            if final_inbox_path.exists():
                final_inbox_path.unlink()
        except Exception:
            pass
        return DownloadResponse(status="error", message="Не удалось переместить файл в библиотеку", key=key, sha256=sha)

    # Best-effort cleanup: remove old webm after successful replacement
    if existing_path_to_cleanup:
        try:
            if str(existing_path_to_cleanup).startswith(str(music_dir)) and existing_path_to_cleanup.exists() and existing_path_to_cleanup != dst:
                existing_path_to_cleanup.unlink()
        except Exception:
            pass

    # Trigger scan (best-effort)
    nav_song_id: str | None = None
    try:
        await nav.start_scan(http, full_scan=settings.SCAN_FULLSCAN_DEFAULT)
    except Exception:
        pass

    # Try to map to Navidrome song id (best-effort)
    try:
        q = f"{artist} {title}"
        res = await nav.search3(http, q, song_count=20)
        sr = res.get("subsonic-response") or {}
        search = sr.get("searchResult3") or {}
        songs = search.get("song") or []
        if isinstance(songs, dict):
            songs = [songs]
        best = None
        for s in songs:
            if not isinstance(s, dict):
                continue
            sn = (s.get("title") or "").strip().lower()
            sa = (s.get("artist") or "").strip().lower()
            if sn and sa and sn == str(title).strip().lower() and sa == str(artist).strip().lower():
                best = s
                break
        if best:
            nav_song_id = str(best.get("id") or "") or None
    except Exception:
        pass

    # Persist import record
    await db.imported_insert(
        key=key,
        source=source,
        source_id=source_id,
        sha256=sha,
        path=str(dst),
        title=str(title) if title else None,
        artist=str(artist) if artist else None,
        album=str(album) if album else None,
        navidrome_song_id=nav_song_id,
    )

    return DownloadResponse(status="ok", message="Импортировано в библиотеку и поставлено на сканирование", key=key, path=str(dst), sha256=sha)


@app.get("/api/navidrome/scan-status", response_model=ScanStatusResponse)
async def api_scan_status() -> ScanStatusResponse:
    http: httpx.AsyncClient = app.state.http
    nav: NavidromeClient = app.state.navidrome
    try:
        payload = await nav.get_scan_status(http)
        s = extract_scan_status(payload)
        return ScanStatusResponse(
            lastScan=s.get("lastScan"),
            folderCount=s.get("folderCount"),
            scanning=s.get("scanning"),
            raw=s.get("raw"),
        )
    except Exception:
        raise _friendly_error("Navidrome временно недоступен", status=503)


@app.post("/api/navidrome/start-scan")
async def api_start_scan(fullScan: bool | None = None) -> dict[str, Any]:
    http: httpx.AsyncClient = app.state.http
    nav: NavidromeClient = app.state.navidrome
    try:
        payload = await nav.start_scan(http, full_scan=bool(fullScan) if fullScan is not None else settings.SCAN_FULLSCAN_DEFAULT)
        return {"status": "ok", "raw": payload, "ts": int(time.time())}
    except Exception:
        raise _friendly_error("Не удалось запустить сканирование Navidrome", status=503)

