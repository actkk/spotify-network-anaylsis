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
    assert sorted(scraper.overviews) == ["a", "b", "c"]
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
    assert scraper.overviews == []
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
    assert "a" in scraper.overviews
    assert len(repo.edges) == 5


def test_missing_profile_does_not_stop_the_crawl(repo, settings):
    scraper = FakeScraper(TRIANGLE, missing=["b"])
    stats = crawl(repo, scraper, settings)
    assert stats.failed == 1
    assert repo.profiles["c"].followers_fetched


def test_size_limit_spares_the_starting_profile(repo, settings):
    graph = {"a": (300, ["b"]), "b": (400, ["c"]), "c": (0, [])}
    scraper = FakeScraper(graph)
    crawl(repo, scraper, settings, depth=2)
    assert scraper.lists == ["a"]              # the root is read, the big follower is not
    assert repo.profiles["b"].followers_oversized
    assert "c" not in repo.profiles


def test_depth_limit(repo, settings):
    chain = {"a": (1, ["b"]), "b": (1, ["c"]), "c": (1, ["d"]), "d": (1, ["e"]), "e": (0, [])}
    scraper = FakeScraper(chain)
    crawl(repo, scraper, settings, depth=1)
    assert sorted(scraper.overviews) == ["a", "b"]
    assert set(repo.profiles) == {"a", "b", "c"}


def test_max_profiles_stops_and_resumes(store, settings):
    star = {"a": (4, ["b", "c", "d", "e"]), "b": (0, []), "c": (0, []), "d": (0, []), "e": (0, [])}
    first = FakeScraper(star)
    stats = crawl(GraphRepository(store=store), first, settings, max_profiles=3)
    assert stats.stopped_early and len(first.overviews) == 3
    second = FakeScraper(star)
    crawl(GraphRepository(store=JsonGraphStore(base_path=store.base_path)), second, settings)
    assert sorted(first.overviews + second.overviews) == ["a", "b", "c", "d", "e"]


def test_parallel_workers_give_the_same_graph(repo, settings):
    wide = {"root": (30, [f"p{i}" for i in range(30)])}
    wide.update({f"p{i}": (2, [f"p{(i + 1) % 30}", "root"]) for i in range(30)})
    scrapers = [FakeScraper(wide) for _ in range(4)]
    crawler = SpotifyGraphCrawler(scrapers, repository=repo, settings=settings)
    crawler.crawl("root", 1)
    opened = [pid for s in scrapers for pid in s.overviews]
    assert len(opened) == len(set(opened)) == 31
    assert len(repo.edges) == 30 + 60


def test_pool_opens_browsers_lazily():
    made = []
    pool = ScraperPool(lambda: made.append(1) or object(), 3)
    first = pool.acquire()
    pool.release(first)
    assert pool.acquire() is first and len(made) == 1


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


def test_rate_limit_pauses_then_retries_the_same_profile(repo, settings, monkeypatch):
    class Limited(FakeScraper):
        hits = 0

        def fetch_profile_overview(self, profile_id):
            if profile_id == "b" and self.hits < 2:
                self.hits += 1
                raise RateLimited(profile_id)
            return super().fetch_profile_overview(profile_id)

    scraper = Limited(TRIANGLE)
    crawler = SpotifyGraphCrawler(scraper, repository=repo, settings=settings)
    slept = []
    crawler.throttle._sleep = slept.append
    monkeypatch.setattr(crawler.throttle, "BASE_PAUSE", 0.02)
    crawler.throttle._pause = 0.02
    stats = crawler.crawl("a", 1)
    assert stats.failed == 0 and stats.rate_limit_pauses == 2
    assert scraper.overviews.count("b") == 1 and len(repo.edges) == 5


def test_closed_profile_is_empty_signed_out_and_reread_signed_in(store, settings):
    graph = {"me": (2, ["x", "y"]), "x": (0, []), "y": (0, []), "z": (0, [])}
    stats = crawl(GraphRepository(store=store), FakeScraper(graph, hidden=["me"]), settings, root="me")
    assert stats.new_edges == 0

    repo = GraphRepository(store=JsonGraphStore(base_path=store.base_path))
    scraper = FakeScraper(graph, hidden=["me"], signed_in=True, following={"me": ["x", "z"]})
    crawler = SpotifyGraphCrawler(scraper, repository=repo, settings=settings)
    crawler.signed_in = True
    crawler.crawl("me", 1)
    assert set(repo.profiles) == {"me", "x", "y", "z"}
    assert {e.key for e in repo.edges} == {("x", "me"), ("y", "me"), ("me", "x"), ("me", "z")}
    assert repo.profiles["me"].read_signed_in and repo.profiles["me"].following_fetched
    assert sorted(scraper.overviews) == ["me", "x", "y", "z"]   # following-only people are visited too

    # A third, signed-in run has nothing left to open.
    again = FakeScraper(graph, hidden=["me"], signed_in=True, following={"me": ["x", "z"]})
    crawler = SpotifyGraphCrawler(again, repository=GraphRepository(store=JsonGraphStore(base_path=store.base_path)), settings=settings)
    crawler.signed_in = True
    crawler.crawl("me", 1)
    assert again.overviews == []


def test_being_followed_by_someone_does_not_mark_a_list_as_read(store, settings):
    graph = {"me": (0, []), "z": (3, ["q"]), "q": (0, [])}
    scraper = FakeScraper(graph, signed_in=True, following={"me": ["z"]})
    crawler = SpotifyGraphCrawler(scraper, repository=GraphRepository(store=store), settings=settings)
    crawler.signed_in = True
    crawler.crawl("me", 1, max_profiles=1)
    repo = GraphRepository(store=JsonGraphStore(base_path=store.base_path))
    assert repo.profiles["z"].followers_fetch_attempted is False
