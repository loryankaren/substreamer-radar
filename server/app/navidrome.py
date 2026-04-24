from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from app.settings import settings


def _md5_hex(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _salt(n: int = 12) -> str:
    return os.urandom(n).hex()


@dataclass(frozen=True)
class Seeds:
    artists: list[str]
    albums: list[str]
    genres: list[str]


class NavidromeClient:
    def __init__(self, base_url: str, user: str, password: str, client: str = "music-radar"):
        self.base_url = base_url.rstrip("/")
        self.user = user
        self.password = password
        self.client = client

    def _auth_params(self) -> dict[str, str]:
        salt = _salt()
        token = _md5_hex(self.password + salt)
        return {
            "u": self.user,
            "t": token,
            "s": salt,
            "v": settings.NAVIDROME_VERSION,
            "c": self.client,
            "f": "json",
        }

    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential_jitter(initial=0.4, max=4.0),
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.TransportError)),
    )
    async def _get(self, http: httpx.AsyncClient, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}/rest/{endpoint}.view"
        r = await http.get(url, params=params)
        r.raise_for_status()
        data = r.json()
        return data

    async def get_seeds(self, http: httpx.AsyncClient) -> Seeds:
        if not self.base_url or not self.user or not self.password:
            return Seeds(artists=[], albums=[], genres=[])

        auth = self._auth_params()
        try:
            starred = await self._get(http, "getStarred2", {**auth})
            frequent = await self._get(http, "getAlbumList2", {**auth, "type": "frequent", "size": 40})
            recent = await self._get(http, "getAlbumList2", {**auth, "type": "recent", "size": 40})
            genres = await self._get(http, "getGenres", {**auth})
        except Exception:
            return Seeds(artists=[], albums=[], genres=[])

        artists: list[str] = []
        albums: list[str] = []
        genres_out: list[str] = []

        def norm(x: str) -> str:
            return " ".join(x.strip().lower().split())

        # Favorites (starred)
        try:
            s = (starred.get("subsonic-response") or {}).get("starred2") or {}
            for a in s.get("artist", []) or []:
                name = a.get("name")
                if name:
                    artists.append(name)
            for al in s.get("album", []) or []:
                name = al.get("name")
                if name:
                    albums.append(name)
                an = al.get("artist")
                if an:
                    artists.append(an)
        except Exception:
            pass

        # Frequent/Recent albums -> artist/name
        def harvest_album_list(payload: dict[str, Any]) -> None:
            try:
                al = (payload.get("subsonic-response") or {}).get("albumList2") or {}
                for item in al.get("album", []) or []:
                    an = item.get("artist")
                    nm = item.get("name")
                    if an:
                        artists.append(an)
                    if nm:
                        albums.append(nm)
            except Exception:
                return

        harvest_album_list(frequent)
        harvest_album_list(recent)

        # Genres -> top 10-12 by songCount
        try:
            gl = (genres.get("subsonic-response") or {}).get("genres") or {}
            gitems = gl.get("genre", []) or []
            gitems_sorted = sorted(gitems, key=lambda x: int(x.get("songCount") or 0), reverse=True)
            for g in gitems_sorted[:12]:
                name = g.get("value") or g.get("name")
                if name:
                    genres_out.append(name)
        except Exception:
            pass

        # Normalize + unique, keep order
        def uniq_limit(xs: list[str], limit: int) -> list[str]:
            seen: set[str] = set()
            out: list[str] = []
            for x in xs:
                nx = norm(x)
                if not nx or nx in seen:
                    continue
                seen.add(nx)
                out.append(x.strip())
                if len(out) >= limit:
                    break
            return out

        return Seeds(
            artists=uniq_limit(artists, 20),
            albums=uniq_limit(albums, 20),
            genres=uniq_limit(genres_out, 12),
        )

    async def start_scan(self, http: httpx.AsyncClient, full_scan: bool = False) -> dict[str, Any]:
        if not self.base_url or not self.user or not self.password:
            return {"error": "navidrome_not_configured"}
        auth = self._auth_params()
        payload = await self._get(http, "startScan", {**auth, "fullScan": "true" if full_scan else "false"})
        return payload

    async def get_scan_status(self, http: httpx.AsyncClient) -> dict[str, Any]:
        if not self.base_url or not self.user or not self.password:
            return {"error": "navidrome_not_configured"}
        auth = self._auth_params()
        payload = await self._get(http, "getScanStatus", {**auth})
        return payload

    async def search3(self, http: httpx.AsyncClient, query: str, song_count: int = 20) -> dict[str, Any]:
        if not self.base_url or not self.user or not self.password:
            return {"error": "navidrome_not_configured"}
        auth = self._auth_params()
        payload = await self._get(
            http,
            "search3",
            {**auth, "query": query, "songCount": song_count, "albumCount": 0, "artistCount": 0},
        )
        return payload


def extract_scan_status(payload: dict[str, Any]) -> dict[str, Any]:
    sr = payload.get("subsonic-response") or {}
    status = sr.get("scanStatus") or {}
    # Navidrome adds lastScan/folderCount; scanning sometimes present depending on server version
    out = {
        "lastScan": status.get("lastScan"),
        "folderCount": status.get("folderCount"),
        "scanning": status.get("scanning"),
        "raw": payload,
        "ts": int(time.time()),
    }
    return out

