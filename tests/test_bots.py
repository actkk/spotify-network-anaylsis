import networkx as nx

from spotify_graph.analysis.bots import apply_bot_flags, detect_bots, tight_groups
from spotify_graph.analysis.graph_builder import build_display_graph
from spotify_graph.analysis.metrics import compute_metrics
from spotify_graph.analysis.paths import closest_people, find_routes, friend_groups
from spotify_graph.models.profile import Profile, Relationship
from spotify_graph.storage.repository import GraphRepository
from spotify_graph.storage.sqlite_store import SqliteGraphStore


def network():
    """Two friend circles, a celebrity with fans, and a bot that follows everybody."""
    g = nx.DiGraph()
    circles = ("abcd", "wxyz")
    for circle in circles:
        for s in circle:
            g.add_node(s, label=s.upper(), following_fetched=True)
            for t in circle:
                if s != t:
                    g.add_edge(s, t)
    g.add_node("star", label="Star")
    for fan in ("f1", "f2", "f3", "f4", "a", "w"):
        g.add_edge(fan, "star")
    g.add_node("bot", label="Totally Real")
    for target in "abcdwxyz":
        g.add_edge("bot", target)
    return g


def test_bot_is_detected_and_people_are_not():
    g = network()
    found = detect_bots(g)
    assert set(found) == {"bot"}
    assert "none of the 8" in found["bot"]


def test_following_count_and_name_rules():
    g = nx.DiGraph()
    g.add_node("m", label="Music", following=107158)
    g.add_node("e", label="! follow me")
    g.add_node("ok", label="Deniz", following=420)
    assert set(detect_bots(g)) == {"m", "e"}


def test_hand_marks_overrule_the_guess():
    g = network()
    assert apply_bot_flags(g, {"bot": False, "star": True}) == {"star"}
    assert g.nodes["star"]["bot_reason"] == "marked as a bot by you"
    assert g.nodes["bot"]["bot"] is False


def test_groups_are_the_circles_without_bot_or_fans():
    g = network()
    apply_bot_flags(g)
    groups = tight_groups(g)
    assert sorted(sorted(x) for x in groups) == [list("abcd"), list("wxyz")]
    people = compute_metrics(g)["people"]
    assert people["bot"]["community"] == -1 and people["f1"]["community"] == -1 and people["star"]["community"] == -1
    assert people["a"]["community"] != people["w"]["community"]
    assert compute_metrics(g)["summary"]["bots"] == 1
    assert [x["size"] for x in friend_groups(g)] == [4, 4]


def test_big_groups_are_split_into_smaller_ones():
    g = nx.DiGraph()
    cliques = [[f"c{k}_{i}" for i in range(6)] for k in range(8)]
    for clique in cliques:
        for s in clique:
            for t in clique:
                if s != t:
                    g.add_edge(s, t)
    for a, b in zip(cliques, cliques[1:]):  # one weak link chains them together
        g.add_edge(a[0], b[0])
    groups = tight_groups(g, max_size=10)
    assert sorted(map(sorted, groups)) == sorted(map(sorted, cliques))


def test_routes_and_closeness_ignore_bots():
    g = network()
    g.remove_edge("a", "star")  # now only the bot joins the two circles
    apply_bot_flags(g)
    assert find_routes(g, "b", "x") == []
    assert find_routes(g, "b", "x", through_bots=True, extra_steps=0) == [["b", "bot", "x"]]
    assert find_routes(g, "bot", "x", extra_steps=0)[0] == ["bot", "x"]  # a bot may still be an end
    assert "x" not in {r[0] for r in closest_people(g, "b")}
    assert "bot" not in {r[0] for r in closest_people(g, "b")}


def test_marks_are_saved_and_used_when_building_the_graph(tmp_path):
    store = SqliteGraphStore(base_path=tmp_path)
    repo = GraphRepository(store=store)
    for pid in ("a", "b"):
        repo.upsert_profile(Profile(id=pid))
    repo.add_edge(Relationship(source_id="a", target_id="b"))
    repo.persist()
    store.set_bot_mark("b", True)
    assert build_display_graph(store=SqliteGraphStore(base_path=tmp_path)).nodes["b"]["bot"] is True
    store.set_bot_mark("b", False)
    assert store.load_bot_marks() == {"b": False}
    store.set_bot_mark("b", None)
    assert store.load_bot_marks() == {}
    assert build_display_graph(store=store).nodes["b"]["bot"] is False


def test_crawl_does_not_open_bot_profiles(tmp_path, settings):
    from conftest import FakeScraper
    from spotify_graph.crawlers.crawler import SpotifyGraphCrawler

    world = {
        "a": (3, ["b", "! spam", "marked"]), "b": (1, ["a"]),
        "! spam": (1, ["stranger"]), "marked": (1, ["other"]), "stranger": (0, []), "other": (0, []),
    }
    store = SqliteGraphStore(base_path=tmp_path)
    store.set_bot_mark("marked", True)
    scraper = FakeScraper(world)
    stats = SpotifyGraphCrawler(scraper, repository=GraphRepository(store=store), settings=settings).crawl("a", 2)
    assert sorted(scraper.opened) == ["a", "b"]
    assert stats.skipped_bots == 2
    assert "stranger" not in GraphRepository(store=SqliteGraphStore(base_path=tmp_path)).profiles

    everything = FakeScraper(world)
    SpotifyGraphCrawler(everything, repository=GraphRepository(store=SqliteGraphStore(base_path=tmp_path / "x")),
                        settings=settings, skip_bots=False).crawl("a", 2)
    assert "! spam" in everything.opened
