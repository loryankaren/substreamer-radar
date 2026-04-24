from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass

import httpx

from app.db import Db
from app.models import RadarCandidate
from app.navidrome import NavidromeClient, Seeds
from app.providers.internet_archive import InternetArchiveProvider
from app.providers.jamendo import JamendoProvider
from app.settings import settings


def _norm(s: str | None) -> str:
    if not s:
        return ""
    return " ".join(s.strip().lower().split())


def _tokenize(q: str) -> list[str]:
    tokens = [t for t in _norm(q).replace('"', " ").split(" ") if len(t) >= 3]
    return tokens[:8]


def build_queries(seeds: Seeds) -> list[str]:
    artists = list(seeds.artists or [])
    albums = list(seeds.albums or [])
    genres = list(seeds.genres or [])

    queries: list[str] = []

    for i, a in enumerate(artists[:8]):
        queries.append(a if i < 5 else f"{a} similar")
    for i, g in enumerate(genres[:6]):
        queries.append(g if i % 2 == 0 else f"{g} instrumental")
    for al in albums[:4]:
        queries.append(al)

    if not queries:
        queries = ["ambient", "indie", "electronic", "jazz"]

    seen: set[str] = set()
    out: list[str] = []
    for q in queries:
        nq = _norm(q)
        if not nq or nq in seen:
            continue
        seen.add(nq)
        out.append(q.strip())
        if len(out) >= 12:
            break
    return out


def _stable_page_seed(q: str) -> int:
    h = hashlib.md5(_norm(q).encode("utf-8")).hexdigest()
    return int(h[:8], 16)


def _stable_track_id(source: str, source_id: str) -> str:
    return f"{source}:{source_id}"


@dataclass(frozen=True)
class RadarBuildResult:
    items: list[RadarCandidate]
    generated_at: int
    expires_at: int


class RadarService:
    def __init__(
        self,
        *,
        db: Db,
        navidrome: NavidromeClient,
        archive: InternetArchiveProvider,
        jamendo: JamendoProvider | None,
    ):
        self.db = db
        self.navidrome = navidrome
        self.archive = archive
        self.jamendo = jamendo

    async def _archive_fetch(self, http: httpx.AsyncClient, query: str, page: int) -> list[RadarCandidate]:
        cached = await self.db.provider_cache_get("internet-archive", query, page)
        if cached is not None:
            return [RadarCandidate.model_validate(x) for x in (cached.get("items") or [])]

        docs = await self.archive.advanced_search(http, query=query, rows=25, page=max(1, page + 1))
        candidates = self.archive.to_candidates(docs, metas={})
        await self.db.provider_cache_set(
            "internet-archive",
            query,
            page,
            {"items": [c.model_dump() for c in candidates]},
            ttl_seconds=settings.CACHE_TTL_SECONDS,
        )
        return candidates

    async def _jamendo_fetch(self, http: httpx.AsyncClient, query: str, page: int) -> list[RadarCandidate]:
        if not self.jamendo:
            return []
        cached = await self.db.provider_cache_get("jamendo", query, page)
        if cached is not None:
            return [RadarCandidate.model_validate(x) for x in (cached.get("items") or [])]

        rows = await self.jamendo.search(http, query=query, limit=25, offset=max(0, page) * 25)
        candidates = self.jamendo.to_candidates(rows)
        await self.db.provider_cache_set(
            "jamendo",
            query,
            page,
            {"items": [c.model_dump() for c in candidates]},
            ttl_seconds=settings.CACHE_TTL_SECONDS,
        )
        return candidates

    async def search_candidates(self, http: httpx.AsyncClient, *, query: str, limit: int) -> list[RadarCandidate]:
        query = " ".join((query or "").split())
        if not query:
            return []
        limit = max(1, min(limit, 200))

        gathered: list[RadarCandidate] = []
        page = 0
        while len(gathered) < limit * 3 and page < 4:
            archive_items, jamendo_items = await _gather(
                [
                    self._archive_fetch(http, query=query, page=page),
                    self._jamendo_fetch(http, query=query, page=page),
                ]
            )
            gathered.extend(archive_items)
            gathered.extend(jamendo_items)
            if not archive_items and not jamendo_items:
                break
            page += 1

        out_by_key: dict[str, RadarCandidate] = {}
        for c in gathered:
            if not c.sourceId:
                continue
            prev = out_by_key.get(c.key)
            if not prev:
                out_by_key[c.key] = c
                continue
            if (not prev.downloadable and c.downloadable) or (not prev.previewUrl and c.previewUrl):
                out_by_key[c.key] = c
        return list(out_by_key.values())[:limit]

    async def get_or_build(self, http: httpx.AsyncClient, *, force: bool, target_limit: int | None = None) -> tuple[RadarBuildResult, bool]:
        tl = int(target_limit or settings.RADAR_LIMIT)
        tl = max(1, min(tl, 200))
        cache_key = f"radar:default:{tl}"
        last_good_key = f"radar:last_good:{tl}"

        if not force:
            cached = await self.db.cache_get(cache_key)
            if cached:
                payload = cached.payload
                items = [RadarCandidate.model_validate(x) for x in (payload.get("items") or [])]
                return RadarBuildResult(items=items, generated_at=payload["generatedAt"], expires_at=payload["expiresAt"]), True

        previous_any = await self.db.cache_get_any(cache_key)
        previous_items: list[dict] = []
        if previous_any:
            previous_items = previous_any.payload.get("items") or []

        built = await self._build(http, target_limit=tl)
        if not built.items:
            if previous_items:
                payload = previous_any.payload  # type: ignore[union-attr]
                items = [RadarCandidate.model_validate(x) for x in (payload.get("items") or [])]
                return RadarBuildResult(items=items, generated_at=payload["generatedAt"], expires_at=payload["expiresAt"]), True
            last_good = await self.db.cache_get_any(last_good_key)
            if last_good and (last_good.payload.get("items") or []):
                payload = last_good.payload
                items = [RadarCandidate.model_validate(x) for x in (payload.get("items") or [])]
                return (
                    RadarBuildResult(
                        items=items,
                        generated_at=payload.get("generatedAt", int(time.time())),
                        expires_at=payload.get("expiresAt", int(time.time())),
                    ),
                    True,
                )
            return built, False

        payload = {
            "generatedAt": built.generated_at,
            "expiresAt": built.expires_at,
            "items": [x.model_dump() for x in built.items],
        }
        await self.db.cache_set(cache_key, payload, ttl_seconds=settings.CACHE_TTL_SECONDS)
        await self.db.cache_set(last_good_key, payload, ttl_seconds=60 * 60 * 24 * 14)
        return built, False

    async def _build(self, http: httpx.AsyncClient, *, target_limit: int) -> RadarBuildResult:
        generated_at = int(time.time())
        expires_at = generated_at + settings.CACHE_TTL_SECONDS
        await self.db.radar_items_prune_expired()

        import asyncio

        async def _inner() -> RadarBuildResult:
            seeds = await self.navidrome.get_seeds(http)
            queries = build_queries(seeds)
            recent_keys = await self.db.history_recent_keys(settings.HISTORY_WINDOW)
            candidates_by_key: dict[str, RadarCandidate] = {}

            async def add_candidates(xs: list[RadarCandidate]) -> None:
                for c in xs:
                    if not c.sourceId:
                        continue
                    existing = candidates_by_key.get(c.key)
                    if not existing:
                        candidates_by_key[c.key] = c
                        continue
                    if (not existing.downloadable and c.downloadable) or (not existing.previewUrl and c.previewUrl):
                        candidates_by_key[c.key] = c

            rounds = 0
            max_rounds = 2
            while rounds < max_rounds and len(candidates_by_key) < settings.RADAR_LIMIT * 6:
                rounds += 1
                tasks = []
                for q in queries[:10]:
                    seed = _stable_page_seed(q)
                    pages = [0, ((seed + rounds) % 2)]
                    for page in pages:
                        tasks.append(self._archive_fetch(http, q, page))
                        tasks.append(self._jamendo_fetch(http, q, page))

                all_lists = await _gather(tasks)
                for lst in all_lists:
                    await add_candidates(lst)

                if rounds == 2 and not seeds.artists and not seeds.genres and not seeds.albums:
                    queries = build_queries(Seeds(artists=[], albums=[], genres=[])) + ["lofi", "downtempo", "classical"]

            scored: list[RadarCandidate] = []
            for c in candidates_by_key.values():
                if await self.db.imported_has_key(c.key):
                    continue
                score = 10
                if c.previewUrl:
                    score += 3
                if c.downloadable:
                    score += 4
                if c.key in recent_keys:
                    score -= 12
                hay = " ".join([_norm(c.title), _norm(c.artist), _norm(c.album), _norm(c.genre)])
                for q in queries[:10]:
                    for t in _tokenize(q):
                        if t in hay:
                            score += 2
                c.score = score
                scored.append(c)

            scored.sort(key=lambda x: x.score, reverse=True)
            picked = scored[:target_limit]
            for c in picked:
                c.id = _stable_track_id(str(c.source), str(c.sourceId))
                await self.db.radar_item_put(c.id, c.key, c.model_dump(), ttl_seconds=max(settings.CACHE_TTL_SECONDS, 3600))

            await self.db.history_add([c.key for c in picked])
            await self.db.history_prune(settings.HISTORY_WINDOW)
            state_map = await self.db.imported_get_state_map([c.key for c in picked])
            for c in picked:
                c.state = state_map.get(c.key, "not-downloaded")  # type: ignore[assignment]
            return RadarBuildResult(items=picked, generated_at=generated_at, expires_at=expires_at)

        try:
            return await asyncio.wait_for(_inner(), timeout=10.0)
        except asyncio.TimeoutError:
            return RadarBuildResult(items=[], generated_at=generated_at, expires_at=expires_at)


async def _gather(coros):
    import asyncio

    if not coros:
        return []
    return await asyncio.gather(*coros, return_exceptions=False)

