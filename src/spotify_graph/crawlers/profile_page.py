from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional, Tuple

from selenium.webdriver.remote.webdriver import WebDriver

from spotify_graph.config import Settings, get_settings
from spotify_graph.ids import canonical_profile_id, profile_url
from spotify_graph.logging import get_logger
from spotify_graph.models import Profile

LOGGER = get_logger(__name__)

# Spotify renders at most this many people on a followers page.
FOLLOWER_PAGE_CAP = 1000

# One round trip returns everything needed from a profile page.
OVERVIEW_JS = """
const header = document.querySelector("[data-testid='entity-header']");
const title = document.querySelector("[data-testid='entityTitle']");
const img = document.querySelector("[data-testid='user-image'] img");
const priv = document.querySelector(
  "[data-testid='profile-private-notice'], [data-testid='empty-state-message']");
return {
  title: title ? title.innerText.trim() : null,
  header: header ? header.innerText : null,
  avatar: img ? (img.currentSrc || img.src || null) : null,
  private: !!priv,
  loggedOut: !!document.querySelector("[data-testid='login-button']"),
  rateLimited: performance.getEntriesByType('resource').some((e) => e.responseStatus === 429),
};
"""

# One round trip returns every person card on a followers page.
CARDS_JS = """
const root = document.querySelector('main') || document;
const seen = new Set();
const out = [];
for (const a of root.querySelectorAll("a[href*='/user/']")) {
  const href = a.getAttribute('href') || '';
  if (seen.has(href)) continue;
  seen.add(href);
  const card = a.closest("[data-encore-id='card']") || a.parentElement;
  const img = card ? card.querySelector('img') : null;
  out.push([href, (a.innerText || '').trim(), img ? (img.currentSrc || img.src || null) : null]);
}
return out;
"""

CARD_COUNT_JS = (
    "return (document.querySelector('main') || document)"
    ".querySelectorAll(\"a[href*='/user/']\").length;"
)

SCROLL_JS = """
const links = (document.querySelector('main') || document).querySelectorAll("a[href*='/user/']");
if (links.length) links[links.length - 1].scrollIntoView({block: 'end'});
"""

# Card counts plus the HTTP status of Spotify's own list request, which says
# for certain whether a list is empty, blocked or simply not loaded yet.
LIST_STATE_JS = """
const root = document.querySelector('main') || document;
const suffix = '/' + arguments[0];
let status = null;
for (const e of performance.getEntriesByType('resource')) {
  if (e.responseStatus === 429) { status = 429; break; }
  if (e.name.includes('/user-profile-view/') && e.name.split('?')[0].endsWith(suffix) && e.responseStatus)
    status = e.responseStatus;
}
return {
  people: root.querySelectorAll("a[href*='/user/']").length,
  cards: root.querySelectorAll("[data-encore-id='card']").length,
  status: status,
};
"""

RATE_LIMITED_JS = "return performance.getEntriesByType('resource').some((e) => e.responseStatus === 429);"

LOGGED_OUT_JS = "return !!document.querySelector(\"[data-testid='login-button']\");"

_COUNT_ITEM = re.compile(r"(\d[\d.,\u00a0\u202f ]*)([^\d\n•]+)")
_FOLLOWER_WORDS = ("follower", "takipçi")
_FOLLOWING_WORDS = ("following", "takip edilen")


class ProfileUnavailable(Exception):
    """The profile page did not render (missing profile or a slow network)."""


class RateLimited(ProfileUnavailable):
    """Spotify answered "too many requests" (HTTP 429). Slow down and retry."""


class SessionExpired(Exception):
    """A logged-in crawl found itself logged out."""


@dataclass
class ConnectionsResult:
    """Outcome of reading one followers page.

    ``status`` is ``ok`` (people were read), ``empty`` (the page settled with
    nobody on it) or ``unavailable`` (it never rendered, so retry later).
    """

    status: str
    profiles: List[Profile] = field(default_factory=list)
    truncated: bool = False


def parse_counts(header_text: Optional[str]) -> Tuple[Optional[int], Optional[int]]:
    """Read (followers, following) from a profile header such as
    ``"3 Public Playlists • 2,403 Followers • 1,949 Following"``."""
    followers: Optional[int] = None
    following: Optional[int] = None
    for number, label in _COUNT_ITEM.findall(header_text or ""):
        digits = re.sub(r"\D", "", number)
        if not digits:
            continue
        label = label.strip().lower()
        # "following" must be tested first: both words share a prefix.
        if any(word in label for word in _FOLLOWING_WORDS):
            following = int(digits)
        elif any(word in label for word in _FOLLOWER_WORDS):
            followers = int(digits)
    return followers, following


class ProfilePageScraper:
    """Reads profile pages and follower lists with one script call each."""

    def __init__(
        self,
        driver: WebDriver,
        *,
        settings: Optional[Settings] = None,
        require_login: bool = False,
    ) -> None:
        self.driver = driver
        self.settings = settings or get_settings()
        self.require_login = require_login
        # Called before every page load; the crawler uses it to pace requests.
        self.before_load: Optional[Callable[[], None]] = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def fetch_profile_overview(self, profile_id: str) -> Profile:
        """Load a profile page and extract its name, picture and counts."""
        url = profile_url(self.settings.spotify_base_url, profile_id)
        self._load(url)
        data = self._poll(
            OVERVIEW_JS,
            lambda d: bool(d and (d.get("title") or d.get("rateLimited"))),
            self.settings.page_timeout_seconds,
        )
        self._check_session(data)
        if not data or not data.get("title"):
            if data and data.get("rateLimited"):
                raise RateLimited(f"Spotify rate limit hit while opening {profile_id!r}")
            raise ProfileUnavailable(f"profile page for {profile_id!r} did not load")

        followers, following = parse_counts(data.get("header"))
        return Profile(
            id=profile_id,
            display_name=data["title"],
            followers=followers,
            following=following,
            profile_url=url,
            avatar_url=data.get("avatar"),
            is_private=bool(data.get("private")),
        )

    def fetch_connections(
        self,
        profile_id: str,
        relation: str = "followers",
        *,
        expected_count: Optional[int] = None,
    ) -> ConnectionsResult:
        """Read the people listed on a profile's followers page."""
        if relation not in {"followers", "following"}:
            raise ValueError("relation must be either 'followers' or 'following'")

        self._load(profile_url(self.settings.spotify_base_url, profile_id, relation))
        target = min(expected_count, FOLLOWER_PAGE_CAP) if expected_count else None
        count = self._wait_for_list(relation, target)

        if self.require_login and self.driver.execute_script(LOGGED_OUT_JS):
            raise SessionExpired("Spotify session expired during the crawl")
        if count is None:
            return ConnectionsResult(status="unavailable")
        if count == 0:
            return ConnectionsResult(status="empty")

        # Spotify normally renders the whole list at once. Scroll only when
        # the page shows fewer people than the profile header promised.
        rounds = 0
        while relation == "followers" and target and count < target and rounds < self.settings.max_scroll_iterations:
            self.driver.execute_script(SCROLL_JS)
            grown = self._wait_for_growth(count, max(1.5, self.settings.scroll_pause_seconds * 4))
            if grown == count:
                break
            count = grown
            rounds += 1

        people = self._read_cards(profile_id)
        truncated = bool(expected_count and expected_count > len(people) and len(people) >= FOLLOWER_PAGE_CAP)
        LOGGER.debug("Read %d %s for %s", len(people), relation, profile_id)
        return ConnectionsResult(status="ok", profiles=people, truncated=truncated)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _load(self, url: str) -> None:
        if self.before_load:
            self.before_load()
        self.driver.get(url)

    def _poll(self, script: str, done: Callable[[Any], bool], timeout: float) -> Any:
        deadline = time.monotonic() + timeout
        while True:
            value = self.driver.execute_script(script)
            if done(value) or time.monotonic() >= deadline:
                return value
            time.sleep(0.1)

    def _wait_for_list(self, relation: str, target: Optional[int]) -> Optional[int]:
        """Wait for a list page to settle.

        Returns the number of people shown, 0 for a list that is really
        empty or hidden, and None when the page never loaded.
        """
        started = time.monotonic()
        deadline = started + self.settings.page_timeout_seconds
        previous = -1
        answered_at: Optional[float] = None
        while True:
            state = self.driver.execute_script(LIST_STATE_JS, relation) or {}
            people = int(state.get("people") or 0)
            status = state.get("status")
            now = time.monotonic()

            if people and (people == previous or (target and people >= target)):
                return people
            if not people:
                if status == 429:
                    raise RateLimited(f"Spotify rate limit hit while reading a {relation} list")
                if status:
                    # Spotify answered and still nobody is shown: an empty or
                    # hidden list (or one that holds only artists).
                    answered_at = answered_at or now
                    if now - answered_at >= 1.0:
                        return 0
                elif not target and now - started >= min(5.0, self.settings.page_timeout_seconds):
                    return 0
            if now >= deadline:
                return people or None
            previous = people
            time.sleep(0.15)

    def _wait_for_growth(self, count: int, timeout: float) -> int:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            current = int(self.driver.execute_script(CARD_COUNT_JS) or 0)
            if current > count:
                return current
            time.sleep(0.15)
        return count

    def _read_cards(self, owner_id: str) -> List[Profile]:
        people: List[Profile] = []
        seen: set[str] = {owner_id}
        for href, name, avatar in self.driver.execute_script(CARDS_JS) or []:
            pid = canonical_profile_id(href)
            if not pid or pid in seen:
                continue
            seen.add(pid)
            people.append(
                Profile(
                    id=pid,
                    display_name=name or pid,
                    profile_url=profile_url(self.settings.spotify_base_url, pid),
                    avatar_url=avatar,
                )
            )
        return people

    def _check_session(self, data: Any) -> None:
        if self.require_login and data and data.get("loggedOut"):
            raise SessionExpired("Spotify session expired during the crawl")


__all__ = [
    "ProfilePageScraper",
    "ConnectionsResult",
    "ProfileUnavailable",
    "SessionExpired",
    "RateLimited",
    "parse_counts",
    "FOLLOWER_PAGE_CAP",
]
