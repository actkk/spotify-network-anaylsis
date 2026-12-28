"""Canonical Spotify profile IDs.

Every profile is stored under exactly one key. Anything a person can paste
(share links with ``?si=...``, ``spotify:user:`` URIs, URL-encoded hrefs,
links to ``/followers``) is reduced to the same bare ID here.
"""
from __future__ import annotations

import re
from typing import Optional
from urllib.parse import quote, unquote

_USER_SEGMENT = re.compile(r"(?:^|/)user/([^/?#]+)")
_URI_PREFIX = "spotify:user:"


def canonical_profile_id(value: object) -> Optional[str]:
    """Return the bare profile ID for a URL, URI, href or ID, or None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None

    if text.lower().startswith(_URI_PREFIX):
        raw = text[len(_URI_PREFIX):].split(":", 1)[0]
    else:
        match = _USER_SEGMENT.search(text)
        if match:
            raw = match.group(1)
        elif "://" in text or text.startswith("/"):
            return None  # a URL, but not a user profile
        else:
            raw = re.split(r"[?#]", text, maxsplit=1)[0].strip("/")

    profile_id = unquote(raw).strip()
    return profile_id or None


def profile_url(base_url: str, profile_id: str, suffix: str = "") -> str:
    """Build a safe profile URL; the ID is always percent-encoded."""
    url = f"{base_url.rstrip('/')}/user/{quote(profile_id, safe='')}"
    return f"{url}/{suffix.strip('/')}" if suffix else url


__all__ = ["canonical_profile_id", "profile_url"]
