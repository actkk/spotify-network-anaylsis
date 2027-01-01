import json

from conftest import FakeScraper

from spotify_graph.crawlers.crawler import ScraperPool, SpotifyGraphCrawler
from spotify_graph.crawlers.profile_page import RateLimited, parse_counts
from spotify_graph.storage.json_store import JsonGraphStore
from spotify_graph.storage.repository import GraphRepository
from spotify_graph.storage.run_recorder import RunRecorder

TRIANGLE = {"a": (2, ["b", "c"]), "b": (2, ["a", "c"]), "c": (1, ["a"])}


def crawl(repo, scraper, settings, root="a", depth=1, **kwargs):
    crawler = SpotifyGraphCrawler(scraper, repository=repo, settings=settings, run_recorder=kwargs.pop("recorder", None))
    return crawler.crawl(root, depth, **kwargs)


def test_each_profile_is_opened_once(repo, settings):
    scraper = FakeScraper(TRIANGLE)
    stats = crawl(repo, scraper, settings)
    assert sorted(scraper.opened) == ["a", "b", "c"]
    assert scraper.overviews == ["a"]          # only the starting profile's own page is opened
    assert scraper.loads == 4                  # 1 profile page + 3 follower lists
    assert stats.visited == 3 and stats.new_profiles == 3 and stats.new_edges == 5
    assert len(repo.edges) == 5
    # Seeing "a" again in other people's lists must not wipe what was read.
    assert repo.profiles["a"].followers == 2
    assert repo.profiles["a"].avatar_url


def test_second_run_opens_nothing_and_adds_nothing(store, settings):
    crawl(GraphRepository(store=store), FakeScraper(TRIANGLE), settings)
    repo = GraphRepository(store=JsonGraphStore(base_path=store.base_path))
    scraper = FakeScraper(TRIANGLE)
    recorder = RunRecorder()
    stats = crawl(repo, scraper, settings, recorder=recorder)
    assert scraper.opened == []
    assert stats.from_cache == 3 and stats.new_edges == 0
    assert len(repo.edges) == 5
    assert len(json.loads(store.edges_path.read_text())) == 5
    assert recorder.profile_ids == {"a", "b", "c"} and len(recorder.edges) == 5


def test_list_that_fails_to_load_is_retried_not_marked_private(store, settings):
    stats = crawl(GraphRepository(store=store), FakeScraper(TRIANGLE, unavailable=["a"]), settings)
    assert stats.incomplete == 1
    repo = GraphRepository(store=JsonGraphStore(base_path=store.base_path))
    assert repo.profiles["a"].is_private is False
    assert repo.profiles["a"].followers_fetch_attempted is False

    scraper = FakeScraper(TRIANGLE)
    crawl(repo, scraper, settings)
    assert "a" in scraper.opened
    assert len(repo.edges) == 5


def test_missing_profile_does_not_stop_the_crawl(repo, settings):
    scraper = FakeScraper(TRIANGLE, missing=["b"])
    stats = crawl(repo, scraper, settings)
    assert stats.failed == 1
    assert repo.profiles["c"].followers_fetched


def test_size_limit_spares_the_starting_profile(repo, settings):
    # The limit in these tests is 5. The root has 6 followers and is read in
    # full; "b" also has 6, so only its links to people already known are kept.
    strangers = [f"s{i}" for i in range(5)]
    graph = {"a": (6, ["b", "c", "d", "e", "f", "g"]), "b": (6, ["c"] + strangers)}
    graph.update({k: (0, []) for k in "cdefg"})
    crawl(repo, FakeScraper(graph), settings, depth=1)
    assert len(repo.get_follower_ids("a")) == 6
    assert repo.get_follower_ids("b") == ["c"]
    assert repo.profiles["b"].followers_oversized
    assert not any(s in repo.profiles for s in strangers)


def test_counts_option_opens_every_profile_page(repo, settings):
    scraper = FakeScraper(TRIANGLE)
    crawl(repo, scraper, settings, with_counts=True)
    assert sorted(scraper.overviews) == ["a", "b", "c"]
    assert repo.profiles["c"].followers == 1


def test_depth_limit(repo, settings):
    chain = {"a": (1, ["b"]), "b": (1, ["c"]), "c": (1, ["d"]), "d": (1, ["e"]), "e": (0, [])}
    scraper = FakeScraper(chain)
    crawl(repo, scraper, settings, depth=1)
    assert sorted(scraper.opened) == ["a", "b"]
    assert set(repo.profiles) == {"a", "b", "c"}


def test_max_profiles_stops_and_resumes(store, settings):
    star = {"a": (4, ["b", "c", "d", "e"]), "b": (0, []), "c": (0, []), "d": (0, []), "e": (0, [])}
    first = FakeScraper(star)
    stats = crawl(GraphRepository(store=store), first, settings, max_profiles=3)
    assert stats.stopped_early and len(first.opened) == 3
    second = FakeScraper(star)
    crawl(GraphRepository(store=JsonGraphStore(base_path=store.base_path)), second, settings)
    assert sorted(first.opened + second.opened) == ["a", "b", "c", "d", "e"]


def test_parallel_workers_give_the_same_graph(repo, settings):
    wide = {"root": (30, [f"p{i}" for i in range(30)])}
    wide.update({f"p{i}": (2, [f"p{(i + 1) % 30}", "root"]) for i in range(30)})
    scrapers = [FakeScraper(wide) for _ in range(4)]
    crawler = SpotifyGraphCrawler(scrapers, repository=repo, settings=settings)
    crawler.crawl("root", 1)
    opened = [pid for s in scrapers for pid in s.opened]
    assert len(opened) == len(set(opened)) == 31
    assert len(repo.edges) == 30 + 60


def test_pool_opens_browsers_lazily():
    made = []
    pool = ScraperPool(lambda: made.append(1) or object(), 3)
    first = pool.acquire()
    pool.release(first)
    assert pool.acquire() is first and len(made) == 1


def test_dead_browser_is_replaced_and_the_profile_read_again(repo, settings):
    """After the computer sleeps the browsers are gone; nothing may be lost."""
    class Dying(FakeScraper):
        def fetch_connections(self, profile_id, relation="followers", *, expected_count=None):
            if self.dead:
                raise RuntimeError("Message: invalid session id")
            return super().fetch_connections(profile_id, relation, expected_count=expected_count)

    made = []

    def factory():
        scraper = Dying(TRIANGLE)
        scraper.dead = not made  # only the first browser is dead
        made.append(scraper)
        return scraper

    crawler = SpotifyGraphCrawler(ScraperPool(factory, 1), repository=repo, settings=settings)
    stats = crawler.crawl("a", 1)
    assert len(made) == 2 and stats.failed == 0
    assert sorted(made[1].opened) == sorted(TRIANGLE)


def test_no_network_waits_and_reads_again(repo, settings, monkeypatch):
    class Offline(FakeScraper):
        misses = 2

        def fetch_connections(self, profile_id, relation="followers", *, expected_count=None):
            if self.misses:
                self.misses -= 1
                raise RuntimeError("unknown error: net::ERR_INTERNET_DISCONNECTED")
            return super().fetch_connections(profile_id, relation, expected_count=expected_count)

    monkeypatch.setattr(SpotifyGraphCrawler, "NETWORK_WAIT_SECONDS", 0)
    scraper = Offline(TRIANGLE)
    stats = crawl(repo, scraper, settings)
    assert stats.failed == 0 and scraper.misses == 0


def test_waits_when_a_new_browser_cannot_start(repo, settings, monkeypatch):
    class NoPort(FakeScraper):
        misses = 6  # more than the dead-browser retries: this must wait, not give up

        def fetch_connections(self, profile_id, relation="followers", *, expected_count=None):
            if self.misses:
                self.misses -= 1
                raise RuntimeError("Can't find free port (Unable to bind to IPv4 or IPv6)")
            return super().fetch_connections(profile_id, relation, expected_count=expected_count)

    monkeypatch.setattr(SpotifyGraphCrawler, "NETWORK_WAIT_SECONDS", 0)
    scraper = NoPort(TRIANGLE)
    stats = crawl(repo, scraper, settings)
    assert stats.failed == 0 and scraper.misses == 0


def test_share_link_root(repo, settings):
    scraper = FakeScraper(TRIANGLE)
    crawl(repo, scraper, settings, root="https://open.spotify.com/user/a?si=abc")
    assert "a" in repo.profiles and "a?si=abc" not in repo.profiles


def test_parse_counts():
    assert parse_counts("Profile\nSpotify\n1,519 Public Playlists\n•\n12,147,059 Followers\n•\n327 Following") == (12147059, 327)
    assert parse_counts("Profile\n06067028\n6 Public Playlists\n•\n21,046 Followers\n•\n5 Following") == (21046, 5)
    assert parse_counts("Profile\nSomeone\n48 Public Playlists") == (None, None)
    assert parse_counts("Profil\nBiri\n1.234 Takipçi\n•\n56 Takip Edilen") == (1234, 56)
    assert parse_counts(None) == (None, None)


def test_rate_limit_waits_then_repeats_only_that_page(repo, settings):
    class Limited(FakeScraper):
        hits = 0

        def fetch_connections(self, profile_id, relation="followers", *, expected_count=None):
            if profile_id == "b" and self.hits < 2:
                self.hits += 1
                self._load()                       # the real browser paces before every load
                raise RateLimited(profile_id)
            return super().fetch_connections(profile_id, relation, expected_count=expected_count)

    scraper = Limited(TRIANGLE)
    crawler = SpotifyGraphCrawler(scraper, repository=repo, settings=settings)
    crawler.throttle.FIRST_PAUSE = 0.01
    seen = []
    crawler.throttle.on_pause = seen.append
    stats = crawler.crawl("a", 1)
    assert stats.failed == 0 and stats.rate_limit_pauses == 2
    assert scraper.lists.count("b") == 1 and len(repo.edges) == 5
    assert crawler.throttle.interval > 0       # the pace was widened after the pushback
    assert seen                                # the wait was reported for the progress display


def test_throttle_spaces_page_loads_and_adapts():
    from spotify_graph.crawlers.crawler import Throttle

    slept = []
    throttle = Throttle(1.0, sleep=slept.append)
    for _ in range(3):
        throttle.pace()
    assert len(slept) == 2 and 0.9 < slept[0] <= 1.0 and 1.9 < slept[1] <= 2.0
    throttle.hit()
    assert throttle.interval == 1.5 and throttle.pauses == 1
    for _ in range(10):
        throttle.ok()
    assert 1.39 < throttle.interval < 1.41


def test_progress_is_reported(repo, settings):
    crawler = SpotifyGraphCrawler(FakeScraper(TRIANGLE), repository=repo, settings=settings)
    events = []
    crawler.on_progress = lambda depth, done, total: events.append((depth, done, total))
    crawler.crawl("a", 1)
    assert events[0] == (0, 0, 1) and (1, 2, 2) in events


GRAPH = {"me": (2, ["x", "y"]), "x": (1, ["y"]), "y": (0, []), "z": (0, []), "w": (0, [])}
FOLLOWING = {"me": ["x", "z"], "x": ["w"], "z": ["w"]}


def hybrid(repo, settings, following="friends"):
    anon = FakeScraper(GRAPH, hidden=["me"])
    signed = FakeScraper(GRAPH, hidden=["me"], signed_in=True, following=FOLLOWING)
    crawler = SpotifyGraphCrawler(anon, signed_scrapers=signed, following=following, repository=repo, settings=settings)
    return crawler, anon, signed


def test_closed_profile_is_empty_signed_out_and_reread_signed_in(store, settings):
    stats = crawl(GraphRepository(store=store), FakeScraper(GRAPH, hidden=["me"]), settings, root="me")
    assert stats.new_edges == 0

    repo = GraphRepository(store=JsonGraphStore(base_path=store.base_path))
    crawler, anon, signed = hybrid(repo, settings)
    crawler.crawl("me", 1)
    assert {e.key for e in repo.edges} == {
        ("x", "me"), ("y", "me"), ("me", "x"), ("me", "z"),   # the owner's view of the closed profile
        ("y", "x"),                                           # a friend's public follower list
        ("x", "w"), ("z", "w"),                               # friends' following lists
    }
    assert repo.profiles["me"].read_signed_in and repo.profiles["me"].following_fetched

    # A second signed-in run has nothing left to open.
    crawler, anon, signed = hybrid(GraphRepository(store=JsonGraphStore(base_path=store.base_path)), settings)
    crawler.crawl("me", 1)
    assert anon.loads == 0 and signed.loads == 0


def test_login_is_used_only_where_it_shows_more(repo, settings):
    crawler, anon, signed = hybrid(repo, settings)
    crawler.crawl("me", 2)
    # Signed in: the starting profile (page, followers, following) and the
    # following lists of the people directly linked to it.
    assert signed.overviews == ["me"] and signed.lists == ["me"]
    assert signed.loads == 3 + 3
    # Signed out: everybody else's follower list, including friends of friends.
    assert sorted(anon.lists) == ["w", "x", "y", "z"] and anon.overviews == []
    assert repo.profiles["x"].read_signed_in is False


def test_following_modes(repo, settings):
    crawler, anon, signed = hybrid(repo, settings, following="root")
    crawler.crawl("me", 1)
    assert signed.loads == 3 and ("x", "w") not in {e.key for e in repo.edges}

    crawler, anon, signed = hybrid(repo, settings, following="all")
    crawler.crawl("me", 2)
    assert anon.loads == 1                    # only "w", a friend of a friend found through the new lists
    assert signed.loads == 4                  # following lists of x, y, z and w; nothing is read twice
    assert ("x", "w") in {e.key for e in repo.edges}


def test_being_followed_by_someone_does_not_mark_a_list_as_read(store, settings):
    crawler, anon, signed = hybrid(GraphRepository(store=store), settings, following="root")
    crawler.crawl("me", 1, max_profiles=1)
    repo = GraphRepository(store=JsonGraphStore(base_path=store.base_path))
    assert "z" in repo.profiles and repo.profiles["z"].followers_fetch_attempted is False
