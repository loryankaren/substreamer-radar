from __future__ import annotations

import json
import subprocess
from typing import Any


class OpenMediaExtractor:
    """
    Generic media page extractor based on yt-dlp.
    Works with supported open web sources and returns a direct audio URL.
    """

    def resolve_audio_url(self, page_url: str) -> dict[str, Any]:
        cmd = [
            "yt-dlp",
            "--dump-single-json",
            "--no-playlist",
            "-f",
            "bestaudio/best",
            page_url,
        ]
        result = subprocess.run(cmd, check=True, capture_output=True, text=True)
        info = json.loads(result.stdout or "{}")

        if isinstance(info, dict) and info.get("entries"):
            info = next((e for e in info["entries"] if e), info)

        fmts = (info or {}).get("formats") or []
        with_url = [f for f in fmts if f.get("url")]
        if not with_url:
            raise ValueError("media extractor did not return formats with URL")

        audio_only = [f for f in with_url if f.get("vcodec") == "none"]
        chosen = (audio_only or with_url)[-1]
        return {
            "title": (info or {}).get("title"),
            "id": (info or {}).get("id"),
            "webpage_url": (info or {}).get("webpage_url"),
            "audio_url": chosen.get("url"),
            "ext": chosen.get("ext"),
            "http_headers": chosen.get("http_headers") or (info or {}).get("http_headers") or {},
        }
