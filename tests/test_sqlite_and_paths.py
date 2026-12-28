import json
import sqlite3

import networkx as nx
import pytest

from spotify_graph.analysis.paths import PersonNotFound, closest_people, find_person, find_routes, friend_groups, step_kind
from spotify_graph.models.profile import Profile, Relationship
from spotify_graph.storage.json_store import JsonGraphStore, StoreError
from spotify_graph.storage.repository import GraphRepository
from spotify_graph.storage.sqlite_store import SqliteGraphStore


def test_database_round_trip_and_no_duplicates(tmp_path):
    repo = GraphRepository(store=SqliteGraphStore(base_path=tmp_path))
    repo.upsert_profile(Profile(id="a", display_name="Ann", followers=3, avatar_url="https://i.scdn.co/a.jpg", followers_fetched=True))
    repo.upsert_profile(Profile(id="b.c_d", display_name="Bob"))
    for _ in range(2):
        repo.add_edge(Relationship(source_id="a", target_id="b.c_d"))
        repo.persist()

    again = GraphRepository(store=SqliteGraphStore(base_path=tmp_path))
    assert again.profiles["a"].model_dump() == repo.profiles["a"].model_dump()
    assert set(again.profiles) == {"a", "b.c_d"}
    assert [(e.source_id, e.target_id) for e in again.edges] == [("a", "b.c_d")]
    assert (tmp_path / "graph.db").stat().st_mode & 0o077 == 0


def test_only_changes_are_written(tmp_path):
    store = SqliteGraphStore(base_path=tmp_path)
    repo = GraphRepository(store=store)
    repo.upsert_profile(Profile(id="a"))
    repo.persist()
    written = []
    store.save_changes = lambda profiles, edges: written.append((list(profiles), list(edges)))
    repo.upsert_profile(Profile(id="b"))
    repo.add_edge(Relationship(source_id="b", target_id="a"))
    repo.persist()
    assert [p.id for p in written[0][0]] == ["b"]
    assert len(written[0][1]) == 1


def test_old_json_files_are_imported_once_and_kept(tmp_path):
    old = GraphRepository(store=JsonGraphStore(base_path=tmp_path))
    old.upsert_profile(Profile(id="a", display_name="Ann"))
    old.upsert_profile(Profile(id="b", display_name="Bob"))
    old.add_edge(Relationship(source_id="a", target_id="b"))
    old.persist()

    repo = GraphRepository(store=SqliteGraphStore(base_path=tmp_path))
    assert repo.profiles["a"].display_name == "Ann"
    assert len(repo.edges) == 1
    assert (tmp_path / "master" / "profiles.json").exists()

    # Later runs read the database, not the JSON files again.
    (tmp_path / "master" / "profiles.json").write_text(json.dumps([]))
    assert set(GraphRepository(store=SqliteGraphStore(base_path=tmp_path)).profiles) == {"a", "b"}


def test_damaged_database_is_reported(tmp_path):
    (tmp_path / "graph.db").write_bytes(b"this is not a database" * 100)
    with pytest.raises(StoreError):
        SqliteGraphStore(base_path=tmp_path)
    assert (tmp_path / "graph.db").read_bytes().startswith(b"this is not")


def test_snapshot_is_a_readable_copy(tmp_path):
    store = SqliteGraphStore(base_path=tmp_path)
    store.save_changes([Profile(id="a")], [])
    copy = store.archive_snapshot()
    with sqlite3.connect(copy) as db:
        assert db.execute("SELECT id FROM profiles").fetchall() == [("a",)]


@pytest.fixture
def graph():
    g = nx.DiGraph()
    for node, label in [("a", "Ann"), ("b", "Bob"), ("c", "Cem"), ("d", "Deniz"), ("e", "Ece"), ("x", "Ann Marie"), ("z", "Zed")]:
        g.add_node(node, label=label)
    # a -> b <-> c -> e ; a -> d -> e ; x alone with z
    g.add_edges_from([("a", "b"), ("b", "c"), ("c", "b"), ("c", "e"), ("a", "d"), ("d", "e"), ("z", "x")])
    return g


def test_shortest_routes_then_longer_ones(graph):
    routes = find_routes(graph, "a", "e", extra_steps=0)
    assert routes == [["a", "d", "e"]]
    routes = find_routes(graph, "a", "e", extra_steps=1)
    assert routes == [["a", "d", "e"], ["a", "b", "c", "e"]]
    assert all(len(set(r)) == len(r) for r in routes)


def test_direction_matters_only_when_asked(graph):
    assert find_routes(graph, "e", "a", extra_steps=0) == [["e", "d", "a"]]
    assert find_routes(graph, "e", "a", along_follows=True) == []
    assert find_routes(graph, "a", "x") == []
    assert step_kind(graph, "b", "c") == "mutual"
    assert step_kind(graph, "e", "d") == "followed by"


def test_route_limit(graph):
    assert len(find_routes(graph, "a", "e", extra_steps=2, limit=1)) == 1


def test_find_person_by_link_id_and_name(graph):
    assert find_person(graph, "https://open.spotify.com/user/b?si=abc") == "b"
    assert find_person(graph, "deniz") == "d"
    assert find_person(graph, "ann") == "a"  # exact name wins over "Ann Marie"
    with pytest.raises(PersonNotFound) as info:
        find_person(graph, "an")
    assert set(info.value.candidates) == {"a", "x"}
    with pytest.raises(PersonNotFound) as info:
        find_person(graph, "nobody")
    assert info.value.candidates == []


def test_closest_people_ranks_by_shared_connections(graph):
    ranked = closest_people(graph, "a")
    assert {r[0] for r in ranked} == {"c", "e"}
    by_id = {r[0]: r for r in ranked}
    assert by_id["e"][2] == 1 and by_id["e"][3] is False


def test_friend_groups_split_two_cliques():
    g = nx.DiGraph()
    for group in ("abcd", "wxyz"):
        for s in group:
            for t in group:
                if s != t:
                    g.add_edge(s, t)
    g.add_edge("a", "w")
    found = friend_groups(g)
    assert sorted(sorted(x["members"]) for x in found) == [list("abcd"), list("wxyz")]
    assert found[0]["links_inside"] == 6 and found[0]["mutual_inside"] == 6


def test_directly_linked_people_also_get_the_ways_around(graph):
    graph.add_edge("a", "e")
    routes = find_routes(graph, "a", "e", extra_steps=1)
    assert routes == [["a", "e"], ["a", "d", "e"], ["a", "b", "c", "e"]]
    # The way around is found even when it is much longer than the direct link.
    chain = nx.DiGraph([("p", "q"), ("p", "r"), ("r", "s"), ("s", "t"), ("t", "q")])
    assert find_routes(chain, "p", "q", extra_steps=0) == [["p", "q"], ["p", "r", "s", "t", "q"]]
    assert find_routes(nx.DiGraph([("p", "q")]), "p", "q") == [["p", "q"]]


def test_crawl_from_a_second_profile_adds_to_the_same_network(tmp_path, settings):
    from conftest import FakeScraper
    from spotify_graph.crawlers.crawler import SpotifyGraphCrawler

    world = {
        "a": (2, ["b", "c"]), "b": (1, ["a"]), "c": (0, []),
        "p": (2, ["q", "b"]), "q": (1, ["p"]),   # "b" is known from the first crawl
    }

    def crawl(root):
        repo = GraphRepository(store=SqliteGraphStore(base_path=tmp_path))
        scraper = FakeScraper(world)
        stats = SpotifyGraphCrawler(scraper, repository=repo, settings=settings).crawl(root, 1)
        return scraper, stats

    crawl("a")
    first = GraphRepository(store=SqliteGraphStore(base_path=tmp_path))
    first_edges = {e.key for e in first.edges}
    assert set(first.profiles) == {"a", "b", "c"}

    scraper, stats = crawl("p")
    both = GraphRepository(store=SqliteGraphStore(base_path=tmp_path))
    assert set(both.profiles) == {"a", "b", "c", "p", "q"}       # nothing lost, new people added
    assert first_edges < {e.key for e in both.edges}             # every old link is still there
    assert ("b", "p") in {e.key for e in both.edges}             # and the two crawls are joined
    assert both.profiles["a"].followers == 2                     # what was read before is kept
    assert "b" not in scraper.opened                             # known people are not read again
    assert sorted(scraper.opened) == ["p", "q"]
