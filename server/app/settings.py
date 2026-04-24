from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Server
    RADAR_PORT: int = 8092

    # Core params
    RADAR_LIMIT: int = 15
    HISTORY_WINDOW: int = 200
    CACHE_TTL_SECONDS: int = 1200
    SCAN_FULLSCAN_DEFAULT: bool = False

    # Paths
    INBOX_DIR: str = "/data/inbox"
    MUSIC_DIR: str = "/music"
    DB_PATH: str = "/data/music-radar.sqlite"

    # Navidrome (Subsonic)
    NAVIDROME_URL: str = "http://navidrome:4533"
    NAVIDROME_USER: str = ""
    NAVIDROME_PASSWORD: str = ""
    NAVIDROME_CLIENT: str = "music-radar"
    NAVIDROME_VERSION: str = "1.16.1"

    # Optional provider settings
    JAMENDO_CLIENT_ID: str = ""

    # HTTP
    USER_AGENT: str = "SubstreamerRadar/1.0"
    HTTP_TIMEOUT_SECONDS: float = 20.0
    DOWNLOAD_TIMEOUT_SECONDS: float = 300.0
    DOWNLOAD_RETRIES: int = 3


settings = Settings()

