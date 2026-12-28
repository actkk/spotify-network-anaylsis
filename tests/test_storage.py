import json

import pytest

from spotify_graph.models import Profile, Relationship
from spotify_graph.storage.json_store import JsonGraphStore, StoreError
from spotify_graph.storage.repository import GraphRepository


def test_follower_card_never_wipes_known_values(repo):
    repo.upsert_profile(Profile(id="x", display_name="X", followers=80, following=9, is_private=True,
                                followers_fetch_attempted=True))
    repo.upsert_profile(Profile(id="x", display_name="X new", avatar_url="https://i.scdn.co/image/1"), partial=True)

    stored = repo.profiles["x"]
    assert (stored.followers, stored.following, stored.is_private) == (80, 9, True)
    assert stored.followers_fetch_attempted
    assert stored.display_name == "X new"
    assert stored.avatar_url == "https://i.scdn.co/image/1"


def test_full_visit_keeps_picture_from_card(repo):
    repo.upsert_profile(Profile(id="x", avatar_url="https://i.scdn.co/image/1"), partial=True)
    repo.upsert_profile(Profile(id="x", display_name="X", followers=5))
    assert repo.profiles["x"].avatar_url == "https://i.scdn.co/image/1"
    assert repo.profiles["x"].followers == 5


def test_edges_are_stored_once(repo):
    assert repo.add_edge(Relationship(source_id="a", target_id="b"))
    assert not repo.add_edge(Relationship(source_id="a", target_id="b"))
    assert not repo.add_edge(Relationship(source_id="a", target_id="a"))
    assert len(repo.edges) == 1
    assert repo.get_follower_ids("b") == ["a"]


def test_round_trip_and_no_growth_on_resave(store):
    repo = GraphRepository(store=store)
    repo.upsert_profile(Profile(id="a", display_name="A"))
    repo.upsert_profile(Profile(id="b", display_name="B"))
    repo.add_edge(Relationship(source_id="a", target_id="b"))
    repo.persist()
    for _ in range(3):
        again = GraphRepository(store=JsonGraphStore(base_path=store.base_path))
        again.add_edge(Relationship(source_id="a", target_id="b"))
        again.persist()
    assert len(json.loads(store.edges_path.read_text())) == 1
    assert set(json.loads(store.profiles_path.read_text())) == {"a", "b"}


def test_old_duplicates_are_merged_on_load(store):
    store.master_path.mkdir(parents=True)
    store.profiles_path.write_text(json.dumps({
        "abc": {"id": "abc", "display_name": "Abc", "followers": 12, "followers_fetch_attempted": True},
        "abc?si=123": {"id": "abc?si=123", "display_name": None},
        "%21x": {"id": "%21x"},
    }))
    store.edges_path.write_text(json.dumps([
        {"source_id": "b", "target_id": "abc", "relation_type": "follower"},
        {"source_id": "b", "target_id": "abc?si=123", "relation_type": "follower"},
        {"source_id": "b", "target_id": "abc", "relation_type": "follower"},
    ]))
    repo = GraphRepository(store=store)
    assert set(repo.profiles) == {"abc", "!x"}
    assert repo.profiles["abc"].followers == 12 and repo.profiles["abc"].display_name == "Abc"
    assert len(repo.edges) == 1


def test_damaged_file_is_reported_and_left_alone(store):
    store.master_path.mkdir(parents=True)
    store.profiles_path.write_text('{"a": {')
    with pytest.raises(StoreError):
        GraphRepository(store=store)
    assert store.profiles_path.read_text() == '{"a": {'


def test_data_files_are_private(store):
    repo = GraphRepository(store=store)
    repo.upsert_profile(Profile(id="a"))
    repo.persist()
    assert store.profiles_path.stat().st_mode & 0o077 == 0
    assert store.base_path.stat().st_mode & 0o077 == 0


def test_non_https_urls_are_dropped():
    p = Profile(id="a", avatar_url="javascript:alert(1)", profile_url="http://example.com/x")
    assert p.avatar_url is None and p.profile_url is None
