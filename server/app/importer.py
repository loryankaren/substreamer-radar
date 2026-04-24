from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from mutagen.id3 import APIC, ID3, TALB, TCON, TIT2, TPE1, ID3NoHeaderError
from mutagen.mp4 import MP4, MP4Cover

from app.settings import settings


_FILENAME_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe_name(s: str, fallback: str) -> str:
    s = (s or "").strip()
    if not s:
        s = fallback
    s = _FILENAME_BAD.sub("_", s)
    s = re.sub(r"\s+", " ", s).strip().strip(".")
    return s[:160] if len(s) > 160 else s


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


async def download_to_partial(
    http: httpx.AsyncClient,
    url: str,
    partial_path: Path,
    *,
    headers: dict[str, str] | None = None,
    timeout_seconds: float | None = None,
) -> None:
    partial_path.parent.mkdir(parents=True, exist_ok=True)
    timeout = httpx.Timeout(timeout_seconds) if timeout_seconds else None
    async with http.stream("GET", url, headers=headers, timeout=timeout) as r:
        r.raise_for_status()
        with partial_path.open("wb") as f:
            async for chunk in r.aiter_bytes():
                if chunk:
                    f.write(chunk)


async def maybe_fetch_cover(http: httpx.AsyncClient, url: str | None) -> bytes | None:
    if not url:
        return None
    try:
        r = await http.get(url)
        r.raise_for_status()
        ct = (r.headers.get("content-type") or "").lower()
        if "image/" not in ct:
            return None
        return r.content
    except Exception:
        return None


def tag_mp3(path: Path, *, title: str | None, artist: str | None, album: str | None, genre: str | None, cover: bytes | None) -> None:
    try:
        id3 = ID3(str(path))
    except ID3NoHeaderError:
        id3 = ID3()

    if title:
        id3["TIT2"] = TIT2(encoding=3, text=title)
    if artist:
        id3["TPE1"] = TPE1(encoding=3, text=artist)
    if album:
        id3["TALB"] = TALB(encoding=3, text=album)
    if genre:
        id3["TCON"] = TCON(encoding=3, text=genre)
    if cover:
        # Replace existing cover
        try:
            id3.delall("APIC")
        except Exception:
            pass
        mime = "image/jpeg"
        if cover.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        id3.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=cover))

    id3.save(str(path))


def tag_m4a(path: Path, *, title: str | None, artist: str | None, album: str | None, genre: str | None, cover: bytes | None) -> None:
    mp4 = MP4(str(path))
    if title:
        mp4["\xa9nam"] = [title]
    if artist:
        mp4["\xa9ART"] = [artist]
    if album:
        mp4["\xa9alb"] = [album]
    if genre:
        mp4["\xa9gen"] = [genre]
    if cover:
        fmt = MP4Cover.FORMAT_JPEG
        if cover.startswith(b"\x89PNG\r\n\x1a\n"):
            fmt = MP4Cover.FORMAT_PNG
        mp4["covr"] = [MP4Cover(cover, imageformat=fmt)]
    mp4.save()


def tag_audio(path: Path, *, title: str | None, artist: str | None, album: str | None, genre: str | None, cover: bytes | None) -> None:
    ext = path.suffix.lower()
    if ext == ".mp3":
        tag_mp3(path, title=title, artist=artist, album=album, genre=genre, cover=cover)
    elif ext in (".m4a", ".mp4"):
        tag_m4a(path, title=title, artist=artist, album=album, genre=genre, cover=cover)

@dataclass(frozen=True)
class ImportResult:
    final_path: Path
    sha256: str


def compute_destination(*, music_dir: Path, artist: str | None, album: str | None, title: str | None, ext: str) -> Path:
    artist_dir = _safe_name(artist or "", "Unknown Artist")
    album_dir = _safe_name(album or "", "Unknown Album")
    title_name = _safe_name(title or "", "Track")
    base = music_dir / artist_dir / album_dir
    base.mkdir(parents=True, exist_ok=True)
    dst = base / f"{title_name}{ext}"
    if not dst.exists():
        return dst
    # collision
    for i in range(2, 200):
        cand = base / f"{title_name} ({i}){ext}"
        if not cand.exists():
            return cand
    return base / f"{title_name} ({os.getpid()}){ext}"


def atomic_move(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(src, dst)
    except OSError:
        shutil.move(str(src), str(dst))


def guess_ext_from_url(url: str) -> str:
    u = url.lower()
    if ".flac" in u:
        return ".flac"
    if ".ogg" in u:
        return ".ogg"
    return ".mp3"


def detect_ext_from_file(path: Path) -> str | None:
    """
    Detect container format using ffprobe and map to a reasonable file extension.
    Returns None if detection fails or ffprobe is not available.
    """
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(r.stdout or "{}")
        fmt = ((data.get("format") or {}).get("format_name") or "").lower()
        streams = data.get("streams") or []
        if not fmt:
            return None

        # Containers first
        if "matroska" in fmt or "webm" in fmt:
            return ".webm"
        if "mp3" in fmt:
            return ".mp3"
        if "flac" in fmt:
            return ".flac"
        if "ogg" in fmt:
            return ".ogg"
        if "wav" in fmt:
            return ".wav"
        if "aac" in fmt and "mp4" not in fmt:
            return ".aac"

        if any(x in fmt for x in ("m4a", "mp4", "mov", "3gp", "3g2", "mj2")):
            # Prefer .m4a for audio-only mp4 containers when possible
            for s in streams:
                if not isinstance(s, dict):
                    continue
                if (s.get("codec_type") or "").lower() == "audio":
                    codec = (s.get("codec_name") or "").lower()
                    if codec in ("aac", "alac"):
                        return ".m4a"
            return ".mp4"

        return None
    except Exception:
        return None


def download_with_media_downloader(*, url: str, out_dir: Path, base_name: str) -> Path:
    """
    Download media using yt-dlp to out_dir with a stable basename.
    Returns the resulting file path (with correct extension).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    template = str(out_dir / f"{base_name}.%(ext)s")

    # yt-dlp is a robust generic fallback for media URLs.
    cmd = [
        "yt-dlp",
        "--no-playlist",
        "--retries",
        "10",
        "--fragment-retries",
        "10",
        "--concurrent-fragments",
        "4",
        "--no-progress",
        "--no-warnings",
        "-f",
        # Prefer audio-in-mp4 (m4a/aac) for better compatibility with music scanners.
        # Fall back to whatever best audio is available (often webm/opus).
        "bestaudio[ext=m4a]/bestaudio[acodec^=mp4a]/bestaudio/best",
        "-o",
        template,
        url,
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)

    # Find resulting file (exclude partials)
    cands = sorted(out_dir.glob(f"{base_name}.*"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in cands:
        if p.suffix == ".part":
            continue
        if p.name.endswith(".ytdl"):
            continue
        if p.is_file():
            return p
    raise FileNotFoundError(f"yt-dlp finished but no output file found for {base_name}")


def transcode_to_mp3(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    if tmp.exists():
        tmp.unlink()
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src),
        "-vn",
        "-c:a",
        "libmp3lame",
        "-q:a",
        "2",
        str(tmp),
    ]
    subprocess.run(cmd, check=True)
    os.replace(tmp, dst)


def minimal_metadata(candidate: dict[str, Any]) -> dict[str, Any]:
    title = candidate.get("title") or candidate.get("name")
    artist = candidate.get("artist") or candidate.get("artist_name") or candidate.get("creator")
    album = candidate.get("album") or candidate.get("album_name")
    genre = candidate.get("genre")
    return {
        "title": title.strip() if isinstance(title, str) and title.strip() else None,
        "artist": artist.strip() if isinstance(artist, str) and artist.strip() else None,
        "album": album.strip() if isinstance(album, str) and album.strip() else None,
        "genre": genre.strip() if isinstance(genre, str) and genre.strip() else None,
    }

