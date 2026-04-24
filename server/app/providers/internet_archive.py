from __future__ import annotations

import re
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from app.models import RadarCandidate


_BAD_NAME_RE = re.compile(
    r"(?i)("
    r"_thumb|spectrogram|waveform|metadata|_meta|\.m3u|\.pls|\.cue|\.txt|\.json|\.xml|\.md|\.jpg|\.png|\.gif"
    r")"
)


class InternetArchiveProvider:
    source = "internet-archive"

    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential_jitter(initial=0.4, max=4.0),
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.TransportError)),
    )
    async def advanced_search(self, http: httpx.AsyncClient, query: str, rows: int, page: int) -> list[dict[str, Any]]:
        q = f'mediatype:audio AND ({query}) AND -access-restricted-item:true'
        params = {
            "q": q,
            "fl[]": ["identifier", "title", "creator", "subject"],
            "rows": rows,
            "page": page,
            "output": "json",
        }
        r = await http.get("https://archive.org/advancedsearch.php", params=params, timeout=10.0)
        r.raise_for_status()
        data = r.json()
        docs = (((data or {}).get("response") or {}).get("docs") or []) if isinstance(data, dict) else []
        return docs

    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential_jitter(initial=0.4, max=4.0),
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.TransportError)),
    )
    async def metadata(self, http: httpx.AsyncClient, identifier: str) -> dict[str, Any]:
        r = await http.get(f"https://archive.org/metadata/{identifier}", timeout=8.0)
        r.raise_for_status()
        return r.json()

    async def resolve_mp3_download_url(self, http: httpx.AsyncClient, identifier: str) -> str | None:
        """
        Best-effort: fetch IA metadata and pick a reasonable .mp3 file.
        Returns a direct download URL or None.
        """
        meta = await self.metadata(http, identifier)
        fname = self._pick_mp3(meta)
        if not fname:
            return None
        return f"https://archive.org/download/{identifier}/{fname}"

    def _pick_mp3(self, meta: dict[str, Any]) -> str | None:
        files = (meta.get("files") or []) if isinstance(meta, dict) else []
        best: tuple[int, str] | None = None
        for f in files:
            name = str(f.get("name") or "")
            if not name or not name.lower().endswith(".mp3"):
                continue
            if _BAD_NAME_RE.search(name):
                continue
            # Prefer original/source first
            source = str(f.get("source") or "").lower()
            fmt = str(f.get("format") or "").lower()
            score = 0
            if source == "original":
                score += 30
            if "mp3" in fmt:
                score += 10
            # Avoid tiny stubs
            try:
                size = int(f.get("size") or 0)
            except Exception:
                size = 0
            if size and size < 200_000:
                score -= 50
            if best is None or score > best[0]:
                best = (score, name)
        return best[1] if best else None

    def to_candidates(
        self,
        docs: list[dict[str, Any]],
        metas: dict[str, dict[str, Any]],
    ) -> list[RadarCandidate]:
        out: list[RadarCandidate] = []
        for d in docs:
            identifier = str(d.get("identifier") or "").strip()
            if not identifier:
                continue
            meta = metas.get(identifier) or {}
            fname = self._pick_mp3(meta)
            if not fname:
                # If metadata wasn't fetched (or failed), we don't know yet if it's downloadable.
                # Keep downloadable=True so the client can try "Download" which will resolve metadata lazily.
                download_url = None
                preview_url = None
                downloadable = True
            else:
                download_url = f"https://archive.org/download/{identifier}/{fname}"
                preview_url = download_url
                downloadable = True

            title = str(d.get("title") or "").strip() or None
            creator = d.get("creator")
            if isinstance(creator, list):
                artist = str(creator[0]).strip() if creator else None
            else:
                artist = str(creator).strip() if creator else None

            subj = d.get("subject")
            if isinstance(subj, list):
                genre = str(subj[0]).strip() if subj else None
            else:
                genre = str(subj).strip() if subj else None

            cand = RadarCandidate(
                id="",
                source="internet-archive",
                sourceId=identifier,
                title=title,
                artist=artist,
                album=None,
                genre=genre,
                duration=None,
                coverUrl=f"https://archive.org/services/img/{identifier}",
                previewUrl=preview_url,
                downloadUrl=download_url,
                downloadable=downloadable,
            )
            out.append(cand)
        return out

