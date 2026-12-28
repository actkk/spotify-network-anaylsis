from __future__ import annotations

import logging
from typing import Dict, Iterable, List, Optional, Tuple

import pytest

from spotify_graph.config import Settings
from spotify_graph.crawlers.profile_page import ConnectionsResult, ProfileUnavailable
from spotify_graph.models import Profile
from spotify_graph.storage.json_store import JsonGraphStore
from spotify_graph.storage.repository import GraphRepository

logging.disable(logging.CRITICAL)


class FakeScraper:
    """Stands in for the browser. ``graph`` maps id -> (follower count, follower ids)."""

    def __init__(
        self,
        graph: Dict[str, Tuple[Optional[int], List[str]]],
        *,
        unavailable: Iterable[str] = (),
        missing: Iterable[str] = (),
        following: Optional[Dict[str, List[str]]] = None,
        signed_in: bool = False,
        hidden: Iterable[str] = (),
    ) -> None:
        self.following = following or {}
        self.require_login = signed_in
        self.hidden = set(hidden)  # closed profiles: lists visible only when signed in
        self.graph = graph
        self.unavailable = set(unavailable)
        self.missing = set(missing)
        self.overviews: List[str] = []
        self.lists: List[str] = []
        self.before_load = None
        self.loads = 0

    @property
    def opened(self) -> List[str]:
        """Profiles this browser touched, each named once."""
        return list(dict.fromkeys(self.overviews + self.lists))

    def _load(self) -> None:
        self.loads += 1
        if self.before_load:
            self.before_load()

    def fetch_profile_overview(self, profile_id: str) -> Profile:
        self._load()
        self.overviews.append(profile_id)
        if profile_id in self.missing:
            raise ProfileUnavailable(profile_id)
        count = self.graph.get(profile_id, (0, []))[0]
        if profile_id in self.hidden and not self.require_login:
            count = None
        return Profile(id=profile_id, display_name=profile_id.title(), followers=count, following=3,
                       avatar_url=f"https://i.scdn.co/image/{profile_id}")

    def fetch_connections(self, profile_id: str, relation: str = "followers", *, expected_count=None):
        self._load()
        if relation == "followers":
            if profile_id in self.missing:
                raise ProfileUnavailable(profile_id)
            self.lists.append(profile_id)
        if profile_id in self.unavailable:
            return ConnectionsResult(status="unavailable")
        if profile_id in self.hidden and not self.require_login:
            return ConnectionsResult(status="empty")
        ids = self.following.get(profile_id, []) if relation == "following" else self.graph[profile_id][1]
        people = [Profile(id=f, display_name=f.title()) for f in ids]
        return ConnectionsResult(status="ok" if people else "empty", profiles=people)


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, request_delay_seconds=0, crawl_workers=1, save_every=1, followers_download_limit=5)


@pytest.fixture
def store(tmp_path) -> JsonGraphStore:
    return JsonGraphStore(base_path=tmp_path / "data")


@pytest.fixture
def repo(store) -> GraphRepository:
    return GraphRepository(store=store)
