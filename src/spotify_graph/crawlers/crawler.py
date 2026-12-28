from __future__ import annotations

import queue
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

from spotify_graph.config import Settings, get_settings
from spotify_graph.ids import canonical_profile_id
from spotify_graph.logging import get_logger
from spotify_graph.models.profile import Profile, Relationship, utcnow
from spotify_graph.crawlers.profile_page import FOLLOWER_PAGE_CAP, ProfilePageScraper, RateLimited, SessionExpired
from spotify_graph.storage.repository import GraphRepository
from spotify_graph.storage.run_recorder import RunRecorder

LOGGER = get_logger(__name__)


@dataclass
class FetchResult:
    profile: Profile
    followers: List[Profile] = field(default_factory=list)
    following: List[Profile] = field(default_factory=list)


@dataclass
class CrawlStats:
    visited: int = 0       # profiles opened in the browser during this run
    from_cache: int = 0    # profiles answered from stored data
    failed: int = 0        # profiles that could not be read (retried next run)
    incomplete: int = 0    # profiles whose follower list did not load (retried next run)
    new_profiles: int = 0
    new_edges: int = 0
    rate_limit_pauses: int = 0
    seconds: float = 0.0
    stopped_early: bool = False


class Throttle:
    """Shared brake for all browser sessions.

    Spotify answers "too many requests" when profiles are opened too fast.
    The polite and also the fastest reaction is to pause every session for a
    while and then continue; hammering on only extends the block.
    """

    BASE_PAUSE = 8.0
    MAX_PAUSE = 120.0

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._lock = threading.Lock()
        self._sleep = sleep
        self._resume_at = 0.0
        self._pause = self.BASE_PAUSE
        self.pauses = 0

    def wait(self) -> None:
        while True:
            with self._lock:
                remaining = self._resume_at - time.monotonic()
            if remaining <= 0:
                return
            self._sleep(min(remaining, 1.0))

    def hit(self) -> float:
        """Record a rate-limit answer; returns the pause now in force."""
        with self._lock:
            now = time.monotonic()
            if self._resume_at > now:  # another session already paused everyone
                return self._resume_at - now
            pause = self._pause
            self._resume_at = now + pause
            self._pause = min(self._pause * 2, self.MAX_PAUSE)
            self.pauses += 1
        LOGGER.warning("Spotify is rate limiting. Pausing all sessions for %.0f seconds.", pause)
        return pause

    def ok(self) -> None:
        with self._lock:
            if self._resume_at <= time.monotonic():
                self._pause = max(self.BASE_PAUSE, self._pause * 0.9)


class ScraperPool:
    """Hands out browser sessions, opening at most ``size`` of them lazily."""

    def __init__(self, factory: Callable[[], ProfilePageScraper], size: int) -> None:
        self._factory = factory
        self._size = max(1, size)
        self._idle: "queue.Queue[ProfilePageScraper]" = queue.Queue()
        self._all: List[ProfilePageScraper] = []
        self._created = 0
        self._lock = threading.Lock()

    @property
    def size(self) -> int:
        return self._size

    def acquire(self) -> ProfilePageScraper:
        try:
            return self._idle.get_nowait()
        except queue.Empty:
            pass
        with self._lock:
            create = self._created < self._size
            if create:
                self._created += 1
        if not create:
            return self._idle.get()
        try:
            scraper = self._factory()
        except BaseException:
            with self._lock:
                self._created -= 1
            raise
        with self._lock:
            self._all.append(scraper)
        return scraper

    def release(self, scraper: ProfilePageScraper) -> None:
        self._idle.put(scraper)

    def close(self) -> None:
        for scraper in self._all:
            driver = getattr(scraper, "driver", None)
            if driver is not None:
                try:
                    driver.quit()
                except Exception:  # noqa: BLE001
                    pass
        self._all.clear()
        self._created = 0


class SpotifyGraphCrawler:
    """Breadth-first crawl of follower lists.

    Each depth level is fetched by several browser sessions in parallel.
    Results are merged on the calling thread only, so stored data is never
    touched concurrently, and every profile is opened at most once per run.
    """

    def __init__(
        self,
        scrapers: "ScraperPool | ProfilePageScraper | Sequence[ProfilePageScraper]",
        *,
        repository: Optional[GraphRepository] = None,
        settings: Optional[Settings] = None,
        run_recorder: Optional[RunRecorder] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.repository = repository or GraphRepository()
        self.run_recorder = run_recorder
        self.throttle = Throttle()
        self.signed_in = False
        if isinstance(scrapers, ScraperPool):
            self.pool = scrapers
        else:
            items = list(scrapers) if isinstance(scrapers, (list, tuple)) else [scrapers]
            pending = list(items)
            self.pool = ScraperPool(pending.pop, len(items))

    # ------------------------------------------------------------------

    def crawl(
        self,
        root_profile: str,
        max_depth: Optional[int] = None,
        *,
        refresh: bool = False,
        max_profiles: Optional[int] = None,
    ) -> CrawlStats:
        root_id = canonical_profile_id(root_profile)
        if not root_id:
            raise ValueError(f"{root_profile!r} is not a Spotify profile ID or link")
        depth_limit = max_depth or self.settings.crawl_max_depth
        stats = CrawlStats()
        started = time.monotonic()
        LOGGER.info("Starting crawl at %s (depth=%d, workers=%d)", root_id, depth_limit, self.pool.size)

        seen = {root_id}
        level = [root_id]
        unsaved = 0
        try:
            with ThreadPoolExecutor(max_workers=self.pool.size, thread_name_prefix="crawl") as executor:
                for depth in range(depth_limit + 1):
                    if not level:
                        break
                    neighbours: Dict[str, List[str]] = {}
                    to_fetch: List[str] = []
                    for profile_id in level:
                        cached = self.repository.find_profile(profile_id)
                        # A profile skipped earlier for its size is still read
                        # when it is the one explicitly asked for.
                        skipped_root = bool(
                            cached and profile_id == root_id
                            and cached.followers_oversized and not cached.followers_fetched
                        )
                        # Closed profiles show their lists only to signed-in
                        # visitors, so a signed-out read is repeated once.
                        needs_signed_in_read = bool(cached and self.signed_in and not cached.read_signed_in)
                        if (
                            cached and cached.followers_fetch_attempted
                            and not refresh and not skipped_root and not needs_signed_in_read
                        ):
                            stats.from_cache += 1
                            cached.last_seen_at = utcnow()
                            self._record_cached(cached)
                            neighbours[profile_id] = self.repository.get_neighbour_ids(profile_id)
                        else:
                            to_fetch.append(profile_id)

                    if max_profiles is not None:
                        room = max(0, max_profiles - stats.visited)
                        if len(to_fetch) > room:
                            to_fetch = to_fetch[:room]
                            stats.stopped_early = True

                    LOGGER.info(
                        "Depth %d: %d profiles (%d to open, %d already stored)",
                        depth, len(level), len(to_fetch), len(level) - len(to_fetch),
                    )
                    futures = {
                        executor.submit(self._fetch_with_pool, pid, pid == root_id): pid
                        for pid in to_fetch
                    }
                    opened = 0
                    try:
                        for future in as_completed(futures):
                            profile_id = futures[future]
                            stats.visited += 1
                            opened += 1
                            try:
                                result = future.result()
                            except SessionExpired:
                                raise
                            except Exception as exc:  # noqa: BLE001
                                stats.failed += 1
                                LOGGER.warning("Could not read %s: %s", profile_id, exc)
                                continue
                            neighbours[profile_id] = self._apply(result, stats)
                            if not result.profile.followers_fetch_attempted:
                                stats.incomplete += 1
                            unsaved += 1
                            if unsaved >= self.settings.save_every:
                                self.repository.persist()
                                unsaved = 0
                            if opened % 25 == 0:
                                LOGGER.info("  %d/%d opened at this depth", opened, len(to_fetch))
                    except BaseException:
                        for future in futures:
                            future.cancel()
                        raise

                    if stats.stopped_early:
                        break
                    next_level: List[str] = []
                    for profile_id in level:
                        for neighbour_id in neighbours.get(profile_id, ()):
                            if neighbour_id not in seen:
                                seen.add(neighbour_id)
                                next_level.append(neighbour_id)
                    level = next_level
        finally:
            # Progress survives Ctrl+C, a crash or an expired session.
            self.repository.persist()
            stats.rate_limit_pauses = self.throttle.pauses
            stats.seconds = time.monotonic() - started
        return stats

    # ------------------------------------------------------------------
    # Worker side: touches only its own browser, never shared state.
    # ------------------------------------------------------------------

    RATE_LIMIT_RETRIES = 4

    def _fetch_with_pool(self, profile_id: str, is_root: bool) -> FetchResult:
        scraper = self.pool.acquire()
        try:
            for attempt in range(self.RATE_LIMIT_RETRIES + 1):
                self.throttle.wait()
                delay = self.settings.request_delay_seconds
                if delay:
                    time.sleep(delay * random.uniform(0.5, 1.5))
                try:
                    result = self.fetch_profile(scraper, profile_id, is_root=is_root)
                except RateLimited:
                    self.throttle.hit()
                    if attempt == self.RATE_LIMIT_RETRIES:
                        raise
                    continue
                self.throttle.ok()
                return result
            raise AssertionError("unreachable")
        finally:
            self.pool.release(scraper)

    def fetch_profile(self, scraper: ProfilePageScraper, profile_id: str, *, is_root: bool = False) -> FetchResult:
        """Open one profile and, when allowed, its follower list."""
        signed_in = bool(getattr(scraper, "require_login", False))
        profile = scraper.fetch_profile_overview(profile_id)
        profile.last_seen_at = utcnow()
        profile.read_signed_in = signed_in

        if profile.is_private:
            profile.followers_fetch_attempted = True
            return FetchResult(profile)

        following = self._fetch_following(scraper, profile, is_root) if signed_in else []

        if profile.followers == 0:
            profile.followers_fetch_attempted = True
            profile.followers_fetched = True
            profile.followers_collected = 0
            return FetchResult(profile, following=following)

        # The profile asked for is always read; others respect the size limit.
        limit = self.settings.follower_list_limit
        if not is_root and limit and profile.followers is not None and profile.followers >= limit:
            profile.followers_fetch_attempted = True
            profile.followers_oversized = True
            return FetchResult(profile, following=following)

        result = scraper.fetch_connections(profile_id, "followers", expected_count=profile.followers)
        if result.status == "unavailable":
            # Leave the flags unset so the next run tries this profile again.
            LOGGER.warning("Follower list for %s did not load; it will be retried next run", profile_id)
            return FetchResult(profile, following=following)

        profile.followers_fetch_attempted = True
        profile.followers_fetched = True
        profile.followers_collected = len(result.profiles)
        profile.followers_oversized = result.truncated
        return FetchResult(profile, result.profiles, following)

    def _fetch_following(self, scraper: ProfilePageScraper, profile: Profile, is_root: bool) -> List[Profile]:
        """Read who a profile follows. Spotify only shows this when signed in."""
        if profile.following == 0:
            profile.following_fetched = True
            return []
        # The count includes artists, so the cut-off is the page size itself.
        if not is_root and profile.following is not None and profile.following >= FOLLOWER_PAGE_CAP:
            return []
        result = scraper.fetch_connections(profile.id, "following")
        profile.following_fetched = True
        return result.profiles

    # ------------------------------------------------------------------
    # Main-thread side: the only place stored data changes.
    # ------------------------------------------------------------------

    def _apply(self, result: FetchResult, stats: CrawlStats) -> List[str]:
        profile = result.profile
        if self.repository.upsert_profile(profile):
            stats.new_profiles += 1
        self._record_profile(profile)

        neighbour_ids: List[str] = []
        for follower in result.followers:
            if follower.id == profile.id:
                continue
            if self.repository.upsert_profile(follower, partial=True):
                stats.new_profiles += 1
            self._record_profile(follower)
            edge = Relationship(source_id=follower.id, target_id=profile.id)
            if self.repository.add_edge(edge):
                stats.new_edges += 1
            self._record_edge(edge)
            neighbour_ids.append(follower.id)

        for followed in result.following:
            if followed.id == profile.id:
                continue
            if self.repository.upsert_profile(followed, partial=True):
                stats.new_profiles += 1
            self._record_profile(followed)
            edge = Relationship(source_id=profile.id, target_id=followed.id)
            if self.repository.add_edge(edge):
                stats.new_edges += 1
            self._record_edge(edge)
            if followed.id not in neighbour_ids:
                neighbour_ids.append(followed.id)
        return neighbour_ids

    def _record_cached(self, profile: Profile) -> None:
        if not self.run_recorder:
            return
        self.run_recorder.record_profile(profile)
        for follower_id in self.repository.get_follower_ids(profile.id):
            follower = self.repository.find_profile(follower_id)
            if follower:
                self.run_recorder.record_profile(follower)
            self.run_recorder.record_edge(Relationship(source_id=follower_id, target_id=profile.id))
        for followed_id in self.repository.get_following_ids(profile.id):
            followed = self.repository.find_profile(followed_id)
            if followed:
                self.run_recorder.record_profile(followed)
            self.run_recorder.record_edge(Relationship(source_id=profile.id, target_id=followed_id))

    def _record_profile(self, profile: Profile) -> None:
        if self.run_recorder:
            self.run_recorder.record_profile(profile)

    def _record_edge(self, edge: Relationship) -> None:
        if self.run_recorder:
            self.run_recorder.record_edge(edge)


__all__ = ["SpotifyGraphCrawler", "ScraperPool", "Throttle", "CrawlStats", "FetchResult"]
