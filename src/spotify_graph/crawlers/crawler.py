from __future__ import annotations

import queue
from contextlib import contextmanager
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from spotify_graph.config import Settings, get_settings
from spotify_graph.ids import canonical_profile_id, profile_url
from spotify_graph.logging import get_logger
from spotify_graph.models.profile import Profile, Relationship, utcnow
from spotify_graph.crawlers.profile_page import FOLLOWER_PAGE_CAP, ProfilePageScraper, RateLimited, SessionExpired
from spotify_graph.storage.repository import GraphRepository
from spotify_graph.storage.run_recorder import RunRecorder

LOGGER = get_logger(__name__)


_DEAD_BROWSER = (
    "invalid session id", "session deleted", "disconnected", "chrome not reachable",
    "no such window", "target window already closed", "connection refused", "max retries exceeded",
    "remotedisconnected", "tab crashed", "connection aborted", "protocolerror",
)
_NO_NETWORK = (
    "err_internet_disconnected", "err_name_not_resolved", "err_network_changed",
    "err_connection_reset", "err_connection_timed_out", "err_address_unreachable",
    # Just after waking, a new browser cannot even be started for a while.
    "can't find free port", "unable to bind", "unable to obtain driver",
)


def _browser_died(exc: BaseException) -> bool:
    """True when the browser behind a session is gone (as after the computer slept)."""
    if _network_down(exc):
        return False
    text = f"{type(exc).__name__} {exc}".lower()
    return any(mark in text for mark in _DEAD_BROWSER)


def _network_down(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(mark in text for mark in _NO_NETWORK)


@dataclass
class FetchResult:
    profile: Profile
    followers: List[Profile] = field(default_factory=list)
    following: List[Profile] = field(default_factory=list)
    # Set for very large lists of people other than the starting profile:
    # only links to people already in the graph are kept, so a popular
    # account does not flood it with strangers.
    followers_known_only: bool = False
    following_known_only: bool = False


@dataclass
class CrawlStats:
    visited: int = 0       # profiles opened in the browser during this run
    from_cache: int = 0    # profiles answered from stored data
    failed: int = 0        # profiles that could not be read (retried next run)
    incomplete: int = 0    # profiles whose follower list did not load (retried next run)
    new_profiles: int = 0
    new_edges: int = 0
    rate_limit_pauses: int = 0
    paused_seconds: float = 0.0
    seconds: float = 0.0
    stopped_early: bool = False
    skipped_bots: int = 0  # bot-like profiles whose lists were not opened


class Throttle:
    """Paces page loads across all browser sessions.

    Spotify answers "too many requests" (HTTP 429) when pages are opened too
    fast. Racing ahead and then sitting out a long block is slower than
    staying just under the limit, so this keeps a steady gap between page
    loads, widens it whenever Spotify pushes back, and narrows it again
    slowly while things go well.
    """

    MIN_INTERVAL = 0.6
    MAX_INTERVAL = 8.0
    FIRST_PAUSE = 15.0
    MAX_PAUSE = 120.0

    def __init__(
        self,
        interval: float = 1.2,
        *,
        sleep: Callable[[float], None] = time.sleep,
        on_pause: Optional[Callable[[float], None]] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._sleep = sleep
        self.on_pause = on_pause          # called with the seconds left while paused
        self.interval = max(interval, 0.0)
        self._floor = min(self.MIN_INTERVAL, self.interval)
        self._next_slot = 0.0
        self._resume_at = 0.0
        self._streak = 0
        self.pauses = 0
        self.paused_seconds = 0.0

    def pace(self) -> None:
        """Block until this session may load its next page."""
        while True:
            with self._lock:
                now = time.monotonic()
                paused = self._resume_at - now
                if paused <= 0:
                    slot = max(now, self._next_slot)
                    self._next_slot = slot + self.interval
                    wait = slot - now
            if paused > 0:
                if self.on_pause:
                    self.on_pause(paused)
                self._sleep(min(paused, 1.0))
                continue
            if wait > 0:
                self._sleep(wait)
            return

    def hit(self) -> float:
        """Record a rate-limit answer; returns the pause now in force."""
        with self._lock:
            now = time.monotonic()
            if self._resume_at > now:  # another session already paused everyone
                return self._resume_at - now
            pause = min(self.FIRST_PAUSE * (2 ** self._streak), self.MAX_PAUSE)
            self._streak += 1
            self._resume_at = now + pause
            self.interval = min(max(self.interval, 0.4) * 1.5, self.MAX_INTERVAL)
            self.pauses += 1
            self.paused_seconds += pause
            interval = self.interval
        LOGGER.warning(
            "Spotify asked to slow down. Waiting %.0f s, then loading a page every %.1f s.", pause, interval
        )
        return pause

    def ok(self) -> None:
        with self._lock:
            self._streak = 0
            self.interval = max(self._floor, self.interval - 0.01)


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

    def discard(self, scraper: ProfilePageScraper) -> None:
        """Throw away a session whose browser has died; the next ``acquire``
        opens a fresh one in its place."""
        driver = getattr(scraper, "driver", None)
        if driver is not None:
            try:
                driver.quit()
            except Exception:  # noqa: BLE001
                pass
        with self._lock:
            if scraper in self._all:
                self._all.remove(scraper)
                self._created -= 1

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

    With ``signed_scrapers`` the crawl is a hybrid. Spotify limits a
    signed-in account far more tightly than anonymous visitors, and other
    people's public lists look the same either way. So the signed-in session
    is used only where it shows more: the starting profile itself (a closed
    profile is visible to its owner alone) and "following" lists, which
    signed-out visitors never see. Everything else is read signed out.
    """

    FOLLOWING_MODES = ("none", "root", "friends", "all")
    RECOVERY_RETRIES = 3
    NETWORK_WAIT_SECONDS = 20
    NETWORK_WAIT_TRIES = 180  # an hour of waiting before a profile is given up

    def __init__(
        self,
        scrapers: "ScraperPool | ProfilePageScraper | Sequence[ProfilePageScraper]",
        *,
        signed_scrapers: "ScraperPool | ProfilePageScraper | Sequence[ProfilePageScraper] | None" = None,
        following: str = "friends",
        repository: Optional[GraphRepository] = None,
        settings: Optional[Settings] = None,
        run_recorder: Optional[RunRecorder] = None,
        skip_bots: bool = True,
    ) -> None:
        self.skip_bots = skip_bots
        self.settings = settings or get_settings()
        self.repository = repository or GraphRepository()
        self.run_recorder = run_recorder
        if following not in self.FOLLOWING_MODES:
            raise ValueError(f"following must be one of {self.FOLLOWING_MODES}")
        self.following = following
        self.throttle = Throttle(self.settings.request_delay_seconds)
        # The signed-in account is limited much harder, so it starts slower.
        delay = self.settings.request_delay_seconds
        self.signed_throttle = Throttle(max(3.0, delay) if delay else 0.0)
        # Called on the main thread as (depth, done, total) after every profile.
        self.on_progress: Optional[Callable[[int, int, int], None]] = None
        self.pool = self._as_pool(scrapers)
        self.signed_pool = self._as_pool(signed_scrapers) if signed_scrapers is not None else None

    @staticmethod
    def _as_pool(scrapers) -> ScraperPool:
        if isinstance(scrapers, ScraperPool):
            return scrapers
        items = list(scrapers) if isinstance(scrapers, (list, tuple)) else [scrapers]
        pending = list(items)
        return ScraperPool(pending.pop, len(items))

    @property
    def signed_in(self) -> bool:
        return self.signed_pool is not None

    def _plan(self, profile_id: str, depth: int, is_root: bool, refresh: bool) -> Tuple[bool, bool]:
        """Decide which of a profile's lists still have to be read."""
        cached = self.repository.find_profile(profile_id)
        wants_following = self.signed_in and (
            self.following == "all"
            or (self.following == "friends" and depth <= 1)
            or (self.following == "root" and is_root)
        )
        if cached is None or refresh:
            return True, wants_following
        # The profile asked for is read even if it was skipped for its size,
        # and read again signed in if it was only ever seen signed out.
        skipped_root = is_root and cached.followers_oversized and not cached.followers_fetched
        owner_view_missing = is_root and self.signed_in and not cached.read_signed_in
        need_followers = not cached.followers_fetch_attempted or skipped_root or owner_view_missing
        need_following = wants_following and not cached.following_fetched
        return need_followers, need_following

    # ------------------------------------------------------------------

    def crawl(
        self,
        root_profile: str,
        max_depth: Optional[int] = None,
        *,
        refresh: bool = False,
        max_profiles: Optional[int] = None,
        with_counts: bool = False,
    ) -> CrawlStats:
        root_id = canonical_profile_id(root_profile)
        if not root_id:
            raise ValueError(f"{root_profile!r} is not a Spotify profile ID or link")
        depth_limit = max_depth or self.settings.crawl_max_depth
        stats = CrawlStats()
        started = time.monotonic()
        LOGGER.info("Starting crawl at %s (depth=%d, workers=%d)", root_id, depth_limit, self.pool.size)
        if self.signed_pool and hasattr(self.signed_throttle, "on_pause") and self.signed_throttle.on_pause is None:
            self.signed_throttle.on_pause = self.throttle.on_pause

        seen = {root_id}
        level = [root_id]
        unsaved = 0
        try:
            with ThreadPoolExecutor(max_workers=self.pool.size, thread_name_prefix="crawl") as executor:
                for depth in range(depth_limit + 1):
                    if not level:
                        break
                    if self.skip_bots and depth > 0:
                        # A bot's lists are thousands of strangers: opening them
                        # wastes time and drags unrelated people in.
                        bots = self._bots()
                        skipped = [pid for pid in level if pid in bots]
                        if skipped:
                            stats.skipped_bots += len(skipped)
                            level = [pid for pid in level if pid not in bots]
                            LOGGER.info("Depth %d: skipping %d bot-like profiles", depth, len(skipped))
                    to_fetch: List[Tuple[str, bool, bool]] = []
                    for profile_id in level:
                        need_followers, need_following = self._plan(profile_id, depth, profile_id == root_id, refresh)
                        if need_followers or need_following:
                            to_fetch.append((profile_id, need_followers, need_following))
                        else:
                            stats.from_cache += 1
                            cached = self.repository.profiles[profile_id]
                            cached.last_seen_at = utcnow()
                            self._record_cached(cached)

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
                        executor.submit(
                            self.fetch_profile, pid,
                            is_root=pid == root_id, need_followers=nf, need_following=ng, with_counts=with_counts,
                        ): (pid, nf)
                        for pid, nf, ng in to_fetch
                    }
                    opened = 0
                    self._progress(depth, 0, len(to_fetch))
                    try:
                        for future in as_completed(futures):
                            profile_id, wanted_followers = futures[future]
                            stats.visited += 1
                            opened += 1
                            self._progress(depth, opened, len(to_fetch))
                            try:
                                result = future.result()
                            except SessionExpired:
                                raise
                            except Exception as exc:  # noqa: BLE001
                                stats.failed += 1
                                LOGGER.warning("Could not read %s: %s", profile_id, exc)
                                continue
                            self._apply(result, stats)
                            if wanted_followers and not result.profile.followers_fetch_attempted:
                                stats.incomplete += 1
                            unsaved += 1
                            if unsaved >= self.settings.save_every:
                                self.repository.persist()
                                unsaved = 0
                    except BaseException:
                        for future in futures:
                            future.cancel()
                        raise

                    if stats.stopped_early:
                        break
                    next_level: List[str] = []
                    for profile_id in level:
                        for neighbour_id in self.repository.get_neighbour_ids(profile_id):
                            if neighbour_id not in seen:
                                seen.add(neighbour_id)
                                next_level.append(neighbour_id)
                    level = next_level
        finally:
            # Progress survives Ctrl+C, a crash or an expired session.
            self.repository.persist()
            stats.rate_limit_pauses = self.throttle.pauses + self.signed_throttle.pauses
            stats.paused_seconds = self.throttle.paused_seconds + self.signed_throttle.paused_seconds
            stats.seconds = time.monotonic() - started
        return stats

    # ------------------------------------------------------------------
    # Worker side: touches only its own browser, never shared state.
    # ------------------------------------------------------------------

    RATE_LIMIT_RETRIES = 5

    def _bots(self) -> set:
        """Profiles that look like bots given everything stored so far."""
        import networkx as nx

        from spotify_graph.analysis.bots import apply_bot_flags

        graph = nx.DiGraph()
        for profile in self.repository.profiles.values():
            graph.add_node(
                profile.id, label=profile.display_name or profile.id,
                following=profile.following, following_fetched=profile.following_fetched,
            )
        graph.add_edges_from((e.source_id, e.target_id) for e in self.repository.edges)
        store = self.repository.store
        marks = store.load_bot_marks() if hasattr(store, "load_bot_marks") else {}
        return apply_bot_flags(graph, marks)

    def _progress(self, depth: int, done: int, total: int) -> None:
        if self.on_progress:
            self.on_progress(depth, done, total)

    @contextmanager
    def _session(self, signed: bool) -> Iterator[Tuple[ProfilePageScraper, Throttle]]:
        """Borrow a browser session together with the brake that paces it."""
        pool, throttle = (self.signed_pool, self.signed_throttle) if signed else (self.pool, self.throttle)
        scraper = pool.acquire()
        try:
            if hasattr(scraper, "before_load"):
                scraper.before_load = throttle.pace
            yield scraper, throttle
        except Exception as exc:
            if _browser_died(exc):
                # Never hand a dead browser to the next profile.
                pool.discard(scraper)
                scraper = None
            raise
        finally:
            if scraper is not None:
                pool.release(scraper)

    def _call(self, throttle: Throttle, func: Callable, *args, **kwargs):
        """Run one page read; when Spotify says "slow down", wait and repeat
        only that page rather than the whole profile."""
        for attempt in range(self.RATE_LIMIT_RETRIES + 1):
            try:
                value = func(*args, **kwargs)
            except RateLimited:
                throttle.hit()
                if attempt == self.RATE_LIMIT_RETRIES:
                    raise
                continue
            throttle.ok()
            return value
        raise AssertionError("unreachable")

    def fetch_profile(self, profile_id: str, **kwargs) -> FetchResult:
        """Read one person, and get over the two things that happen when the
        computer sleeps and wakes: the browsers are gone, and for a moment
        there is no network. Both are retried instead of losing the profile."""
        deaths = waits = 0
        while True:
            try:
                return self._fetch_profile(profile_id, **kwargs)
            except (RateLimited, SessionExpired):
                raise
            except Exception as exc:  # noqa: BLE001
                if _network_down(exc) and waits < self.NETWORK_WAIT_TRIES:
                    waits += 1
                    if waits == 1:
                        LOGGER.warning(
                            "No network or no browser yet; trying %s again every %d s",
                            profile_id, self.NETWORK_WAIT_SECONDS,
                        )
                    time.sleep(self.NETWORK_WAIT_SECONDS)
                elif _browser_died(exc) and deaths < self.RECOVERY_RETRIES:
                    deaths += 1
                    LOGGER.warning("A browser session died; opening a new one and reading %s again", profile_id)
                else:
                    raise

    def _fetch_profile(
        self,
        profile_id: str,
        *,
        is_root: bool = False,
        need_followers: bool = True,
        need_following: bool = False,
        with_counts: bool = False,
    ) -> FetchResult:
        """Read the lists of one person that are still missing.

        Only the starting profile's own page is opened by default. Everybody
        else is already known by name and picture from the list they were
        found in, so going straight to their lists saves a page per person.
        """
        profile = Profile(id=profile_id, profile_url=profile_url(self.settings.spotify_base_url, profile_id))
        result = FetchResult(profile)
        limit = self.settings.follower_list_limit
        # Only the owner sees a closed profile, so the starting profile is
        # read signed in. Everybody else's public lists are read signed out.
        owner_view = is_root and self.signed_in

        if need_followers:
            with self._session(owner_view) as (scraper, throttle):
                if is_root or with_counts:
                    profile = result.profile = self._call(throttle, scraper.fetch_profile_overview, profile_id)
                profile.read_signed_in = owner_view
                if profile.is_private:
                    profile.followers_fetch_attempted = True
                elif profile.followers == 0:
                    profile.followers_fetch_attempted = profile.followers_fetched = True
                    profile.followers_collected = 0
                elif not is_root and limit and profile.followers is not None and profile.followers >= limit:
                    # A known-huge list of somebody else is not even opened.
                    profile.followers_fetch_attempted = profile.followers_oversized = True
                else:
                    listing = self._call(
                        throttle, scraper.fetch_connections, profile_id, "followers",
                        expected_count=profile.followers,
                    )
                    if listing.status == "unavailable":
                        # Leave the flags unset so the next run tries again.
                        LOGGER.warning("Follower list for %s did not load; it will be retried next run", profile_id)
                    else:
                        profile.followers_fetch_attempted = profile.followers_fetched = True
                        profile.followers_collected = len(listing.profiles)
                        profile.followers_oversized = listing.truncated
                        result.followers = listing.profiles
                        if not is_root and limit and len(listing.profiles) >= limit:
                            profile.followers_oversized = True
                            result.followers_known_only = True

        if need_following and self.signed_in and not profile.is_private:
            if profile.following == 0 or (
                not is_root and profile.following is not None and profile.following >= FOLLOWER_PAGE_CAP
            ):
                profile.following_fetched = True
            else:
                with self._session(True) as (scraper, throttle):
                    listing = self._call(throttle, scraper.fetch_connections, profile_id, "following")
                if listing.status != "unavailable":
                    profile.following_fetched = True
                    result.following = listing.profiles
                    result.following_known_only = bool(not is_root and limit and len(listing.profiles) >= limit)

        profile.last_seen_at = utcnow()
        return result

    # ------------------------------------------------------------------
    # Main-thread side: the only place stored data changes.
    # ------------------------------------------------------------------

    def _apply(self, result: FetchResult, stats: CrawlStats) -> List[str]:
        profile = result.profile
        if self.repository.upsert_profile(profile):
            stats.new_profiles += 1
        self._record_profile(profile)

        known = self.repository.profiles
        neighbour_ids: List[str] = []
        for follower in result.followers:
            if follower.id == profile.id or (result.followers_known_only and follower.id not in known):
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
            if followed.id == profile.id or (result.following_known_only and followed.id not in known):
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
