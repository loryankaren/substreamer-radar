from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


SourceName = str


class RadarCandidate(BaseModel):
    id: str
    source: SourceName
    sourceId: str
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    genre: str | None = None
    duration: int | None = None
    coverUrl: str | None = None
    previewUrl: str | None = None
    downloadUrl: str | None = None
    downloadable: bool = False
    score: int = 0
    state: Literal["not-downloaded", "imported", "failed"] = "not-downloaded"

    @property
    def key(self) -> str:
        return f"{self.source}:{self.sourceId}"


class RadarResponse(BaseModel):
    items: list[RadarCandidate]
    cacheHit: bool = False
    generatedAt: int = Field(..., description="Unix seconds")
    expiresAt: int = Field(..., description="Unix seconds")


class TrackOut(BaseModel):
    id: str
    source: str
    sourceId: str
    title: str
    artist: str
    durationSeconds: int | None = None
    coverUrl: str | None = None
    previewUrl: str | None = None
    downloadUrl: str | None = None
    downloadable: bool
    state: Literal["not-downloaded", "downloading", "imported", "failed"] = "not-downloaded"

    # Optional/debug fields (client must not depend on them)
    score: int | None = None
    raw: dict[str, Any] | None = None


class RadarTracksResponse(BaseModel):
    tracks: list[TrackOut]
    # Optional backward compatibility (old client): items == tracks mapped to old-ish shape
    items: list[dict[str, Any]] | None = None


class RadarFeedResponse(BaseModel):
    tracks: list[TrackOut]
    feedId: str
    nextOffset: int | None
    hasMore: bool


class DownloadResponse(BaseModel):
    status: Literal["ok", "already_imported", "duplicate", "not_downloadable", "not_found", "error"]
    message: str
    key: str | None = None
    path: str | None = None
    sha256: str | None = None


class ScanStatusResponse(BaseModel):
    lastScan: str | None = None
    folderCount: int | None = None
    scanning: bool | None = None
    raw: dict | None = None

