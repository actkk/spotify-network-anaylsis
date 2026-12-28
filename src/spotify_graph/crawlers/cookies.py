from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Iterable, List

from selenium.webdriver.remote.webdriver import WebDriver

from spotify_graph.logging import get_logger

LOGGER = get_logger(__name__)

SAFE_COOKIE_KEYS = {"domain", "expiry", "httpOnly", "name", "path", "secure", "value", "sameSite"}
ALLOWED_DOMAIN_SUFFIX = "spotify.com"


def _is_spotify_cookie(cookie: dict) -> bool:
    domain = str(cookie.get("domain") or "").lstrip(".").lower()
    return domain == ALLOWED_DOMAIN_SUFFIX or domain.endswith("." + ALLOWED_DOMAIN_SUFFIX)


def _sanitize_cookie(cookie: dict) -> dict:
    sanitized = {key: cookie[key] for key in SAFE_COOKIE_KEYS if key in cookie}
    if sanitized.get("expiry") is not None:
        try:
            sanitized["expiry"] = int(sanitized["expiry"])
        except (ValueError, TypeError):
            sanitized.pop("expiry", None)
    return sanitized


def save_cookies(driver: WebDriver, path: Path, *, domains: Iterable[str]) -> None:
    """Save Spotify session cookies to a file only the owner can read.

    The file works like a password for the account. Keep it private.
    """
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)

    collected: dict[tuple, dict] = {}
    for domain in domains:
        try:
            driver.get(domain)
            time.sleep(1)
            for cookie in driver.get_cookies():
                if _is_spotify_cookie(cookie):
                    clean = _sanitize_cookie(cookie)
                    collected[(clean.get("domain"), clean.get("path"), clean.get("name"))] = clean
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("Failed to collect cookies for %s: %s", domain, exc)

    all_cookies: List[dict] = list(collected.values())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fp:
        json.dump(all_cookies, fp, indent=1)
    os.chmod(path, 0o600)
    LOGGER.info("Saved %d cookies to %s (owner-only file)", len(all_cookies), path)


def load_cookies(driver: WebDriver, path: Path, *, base_domain: str) -> bool:
    cookie_path = path.expanduser()
    if not cookie_path.exists():
        LOGGER.info("Cookie file %s not found", cookie_path)
        return False

    try:
        mode = cookie_path.stat().st_mode & 0o777
        if mode & 0o077:
            LOGGER.warning("%s is readable by other users; tightening it to owner-only", cookie_path)
            cookie_path.chmod(0o600)
    except OSError:
        pass

    try:
        with cookie_path.open("r", encoding="utf-8") as fp:
            cookies = json.load(fp)
    except (json.JSONDecodeError, OSError) as exc:
        LOGGER.error("Could not read cookie file %s: %s", cookie_path, exc)
        return False

    try:
        driver.get(base_domain)
    except Exception as exc:  # noqa: BLE001
        LOGGER.error("Failed to open %s before loading cookies: %s", base_domain, exc)
        return False

    applied = 0
    for cookie in cookies if isinstance(cookies, list) else []:
        if not isinstance(cookie, dict) or not _is_spotify_cookie(cookie):
            continue
        try:
            driver.add_cookie(_sanitize_cookie(cookie))
            applied += 1
        except Exception:  # noqa: BLE001 - cookies for the other Spotify host are rejected here
            continue

    LOGGER.debug("Loaded %d cookies", applied)
    return applied > 0


__all__ = ["save_cookies", "load_cookies"]
