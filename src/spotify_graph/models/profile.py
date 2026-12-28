from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field, field_validator


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Profile(BaseModel):
    id: str
    display_name: Optional[str] = None
    followers: Optional[int] = None
    following: Optional[int] = None
    profile_url: Optional[str] = None
    avatar_url: Optional[str] = None
    is_private: bool = False
    last_seen_at: datetime = Field(default_factory=utcnow)
    # True once the follower list has been looked at and needs no retry.
    followers_fetch_attempted: bool = False
    # True when the follower list was actually read.
    followers_fetched: bool = False
    # True when the list was skipped or cut short because it is too large.
    followers_oversized: bool = False
    # How many followers were read from the list.
    followers_collected: Optional[int] = None
    # True when the "following" list was read (only possible when signed in).
    following_fetched: bool = False
    # True when this profile was last read by a signed-in session. Closed
    # profiles hide their lists from signed-out visitors, so a signed-out
    # read says little about them.
    read_signed_in: bool = False

    @field_validator("profile_url", "avatar_url", mode="before")
    @classmethod
    def _https_only(cls, value: object) -> Optional[str]:
        """Scraped URLs end up in the HTML viewer, so only keep https ones."""
        if value is None:
            return None
        text = str(value).strip()
        return text if text.lower().startswith("https://") else None


class Relationship(BaseModel):
    """``source_id`` follows ``target_id``."""

    source_id: str
    target_id: str
    relation_type: str = "follower"
    discovered_at: datetime = Field(default_factory=utcnow)

    @property
    def key(self) -> tuple[str, str]:
        return (self.source_id, self.target_id)


__all__ = ["Profile", "Relationship", "utcnow"]
