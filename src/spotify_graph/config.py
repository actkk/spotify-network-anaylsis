from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    """Runtime settings, read from environment variables and ``.env``.

    Credentials are optional: public profiles can be crawled without logging
    in, and a manual browser login never needs the password on disk.
    """

    model_config = SettingsConfigDict(env_file=ENV_PATH, env_file_encoding="utf-8", extra="ignore")

    spotify_username: Optional[str] = None
    spotify_password: Optional[SecretStr] = None
    spotify_base_url: str = "https://open.spotify.com"
    spotify_login_url: str = "https://accounts.spotify.com/en/login?&allow_password=1"
    crawl_max_depth: int = Field(1, ge=1)
    follower_threshold: int = Field(1000, ge=0)
    followers_download_limit: int = Field(250, ge=0)
    chrome_driver_path: Optional[str] = None
    crawl_workers: int = Field(3, ge=1, le=8)
    page_timeout_seconds: float = Field(10.0, ge=1.0)
    # Starting gap between page loads across all sessions. The crawler widens
    # it when Spotify pushes back and narrows it again while things go well.
    request_delay_seconds: float = Field(1.8, ge=0.0)
    save_every: int = Field(20, ge=1)
    scroll_pause_seconds: float = Field(0.3, ge=0.0)
    max_scroll_iterations: int = Field(30, ge=1)
    manual_login_timeout_seconds: int = Field(300, ge=30)

    @field_validator("spotify_username", "spotify_password", "chrome_driver_path", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("spotify_base_url")
    @classmethod
    def _https_base_url(cls, value: str) -> str:
        value = value.rstrip("/")
        if not value.startswith("https://"):
            raise ValueError("SPOTIFY_BASE_URL must start with https://")
        return value

    @property
    def has_credentials(self) -> bool:
        return bool(self.spotify_username and self.spotify_password)

    @property
    def follower_list_limit(self) -> int:
        """Largest follower list worth downloading (0 means no limit)."""
        limits = [n for n in (self.followers_download_limit, self.follower_threshold) if n > 0]
        return min(limits) if limits else 0


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


__all__ = ["Settings", "get_settings", "PROJECT_ROOT", "ENV_PATH"]
