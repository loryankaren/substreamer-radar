from __future__ import annotations

from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from app.models import RadarCandidate
from app.settings import settings


class JamendoProvider:
    source = "jamendo"

    def __init__(self, client_id: str):
        self.client_id = client_id

    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential_jitter(initial=0.4, max=4.0),
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.TransportError)),
    )
    async def search(self, http: httpx.AsyncClient, query: str, limit: int, offset: int) -> list[dict[str, Any]]:
        if not self.client_id:
            return []
        params = {
            "client_id": self.client_id,
            "format": "json",
            "search": query,
            "limit": limit,
            "offset": offset,
            "audioformat": "mp32",
            "audiodlformat": "mp32",
        }
        r = await http.get("https://api.jamendo.com/v3.0/tracks/", params=params, timeout=10.0)
        r.raise_for_status()
        data = r.json()
        return (data.get("results") or []) if isinstance(data, dict) else []

    def to_candidates(self, rows: list[dict[str, Any]]) -> list[RadarCandidate]:
        out: list[RadarCandidate] = []
        for t in rows:
            source_id = str(t.get("id") or "").strip()
            if not source_id:
                continue
            downloadable = bool(t.get("audiodownload_allowed"))
            cand = RadarCandidate(
                id="",  # assigned later
                source="jamendo",
                sourceId=source_id,
                title=(t.get("name") or "").strip() or None,
                artist=(t.get("artist_name") or "").strip() or None,
                album=(t.get("album_name") or "").strip() or None,
                duration=int(t.get("duration") or 0) or None,
                coverUrl=(t.get("image") or t.get("album_image") or "").strip() or None,
                previewUrl=(t.get("audio") or "").strip() or None,
                downloadUrl=(t.get("audiodownload") or "").strip() or None,
                downloadable=downloadable and bool(t.get("audiodownload")),
            )
            out.append(cand)
        return out

