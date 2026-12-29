import numpy as np
import pytest

pytest.importorskip("igraph")
pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from spotify_graph.models.profile import Profile, Relationship
from spotify_graph.server.app import create_app
from spotify_graph.server.model import load_network
from spotify_graph.storage.repository import GraphRepository
from spotify_graph.storage.sqlite_store import SqliteGraphStore


@pytest.fixture()
def database(tmp_path):
    repo = GraphRepository(store=SqliteGraphStore(base_path=tmp_path))
    people = {
        "ann": "Ann", "bob": "Bob", "cem": "Cem", "dee": "Dee", "eve": "Eve", "far": "Far away",
        "spam": "!first", "<x>": "<script>alert(1)</script>",
    }
    for pid, name in people.items():
        repo.upsert_profile(
            Profile(id=pid, display_name=name, followers=2, following=2, followers_fetch_attempted=pid in {"ann", "bob"},
                    followers_fetched=pid in {"ann", "bob"}, following_fetched=pid == "ann",
                    avatar_url="javascript:alert(1)" if pid == "<x>" else "https://i.scdn.co/image/x")
        )
    links = [
        ("ann", "bob"), ("bob", "ann"), ("ann", "cem"), ("cem", "ann"), ("bob", "cem"), ("cem", "bob"),
        ("cem", "dee"), ("dee", "eve"), ("eve", "far"), ("ann", "eve"), ("<x>", "ann"),
        ("spam", "ann"), ("spam", "far"),
    ]
    for source, target in links:
        repo.add_edge(Relationship(source_id=source, target_id=target))
    repo.persist()
    return tmp_path / "graph.db"


def test_snapshot_has_everybody_placed_and_bots_cut_loose(database):
    net = load_network(database)
    assert len(net.ids) == 8 and net.links == 13
    assert np.isfinite(net.xy).all() and len(net.radius) == 8
    spam = net.index_of["spam"]
    assert net.bot[spam] and "!" in net.bot_reason[spam]
    assert net.degree[spam] == 0  # its links are kept for display but not for routes or groups
    assert len(net.binary()) == 8 * (8 + 4 + 2 + 1)


def test_search_person_and_lists(database):
    net = load_network(database)
    assert net.search("an")[0]["name"] == "Ann"
    assert net.search("https://open.spotify.com/user/bob?si=abc")[0]["id"] == "bob"
    ann = net.person(net.index_of["ann"])
    assert {p["id"] for p in ann["mutual"]["people"]} == {"bob", "cem"}
    assert {p["id"] for p in ann["followingOnly"]["people"]} == {"eve"}
    assert {p["id"] for p in ann["followersOnly"]["people"]} == {"spam", "<x>"}
    assert ann["gaps"] == []
    assert any("not been read" in gap for gap in net.person(net.index_of["dee"])["gaps"])
    assert net.person(net.index_of["<x>"])["avatar"] is None  # only https pictures are passed on


def test_routes_shortest_around_a_direct_link_and_never_through_bots(database):
    net = load_network(database)
    index = net.index_of
    found = net.routes(index["ann"], index["far"])
    assert found["steps"] == 2 and not found["direct"]
    assert [p["id"] for p in found["routes"][0]["people"]] == ["ann", "eve", "far"]  # not the shortcut through the bot
    assert found["routes"][0]["kinds"] == ["follows", "follows"]
    direct = net.routes(index["ann"], index["bob"])
    assert direct["direct"] and direct["steps"] == 2
    assert [p["id"] for p in direct["routes"][0]["people"]] == ["ann", "cem", "bob"]
    longer = net.routes(index["ann"], index["dee"], extra=1)
    assert {len(r["people"]) - 1 for r in longer["routes"]} == {2, 3}


def test_api_serves_this_computer_only_data_and_rejects_stale_versions(database, tmp_path):
    client = TestClient(create_app(database, None))
    meta = client.get("/api/meta").json()
    assert meta["people"] == 8 and meta["bots"] == 1 and meta["version"] == 1
    assert client.get("/api/search", params={"v": 1, "q": "bob"}).json()["people"][0]["id"] == "bob"
    assert client.get("/api/search", params={"v": 2, "q": "bob"}).status_code == 409
    assert client.get("/api/person/999", params={"v": 1}).status_code == 404
    box = client.get("/api/view", params={"v": 1, "x0": -1e6, "y0": -1e6, "x1": 1e6, "y1": 1e6})
    assert box.status_code == 200 and len(box.json()["people"]) > 0
    response = client.get("/api/nodes.bin", params={"v": 1})
    assert len(response.content) == 8 * 15
    assert "default-src 'none'" in response.headers["content-security-policy"]
