from __future__ import annotations

from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

from spotify_graph.logging import get_logger
from spotify_graph.models.profile import Profile, Relationship
from spotify_graph.storage.sqlite_store import SqliteGraphStore

LOGGER = get_logger(__name__)


class GraphRepository:
    """In-memory graph where every profile and every edge exists once."""

    def __init__(self, store=None) -> None:
        self.store = store or SqliteGraphStore()
        # What changed since the last save, so saving writes only that.
        self._dirty_profiles: set[str] = set()
        self._new_edges: List[Relationship] = []
        self.profiles: Dict[str, Profile] = self.store.load_profiles()
        self._edges: Dict[Tuple[str, str], Relationship] = {}
        self._followers: Dict[str, Dict[str, None]] = {}
        self._following: Dict[str, Dict[str, None]] = {}
        for edge in self.store.load_edges():
            self.add_edge(edge)
        self._new_edges.clear()

        # Data written by older versions has no fetch flags; follower edges
        # pointing at a profile prove its list was read.
        for profile_id in self._followers:
            profile = self.profiles.get(profile_id)
            # Skip profiles whose follower edges came from other people's
            # "following" lists rather than from their own follower list.
            if profile and not profile.followers_fetch_attempted and "followers_fetch_attempted" not in profile.model_fields_set:
                profile.followers_fetch_attempted = True
                profile.followers_fetched = True
                self._dirty_profiles.add(profile_id)
        LOGGER.debug("Loaded %d profiles and %d edges", len(self.profiles), len(self._edges))

    @property
    def edges(self) -> List[Relationship]:
        return list(self._edges.values())

    def find_profile(self, profile_id: str) -> Optional[Profile]:
        return self.profiles.get(profile_id)

    def upsert_profile(self, profile: Profile, *, partial: bool = False) -> bool:
        """Store a profile. Returns True when the person is new.

        ``partial`` marks records read from a follower card, which only know
        the name and picture. They never overwrite counts or flags that a
        full profile visit established.
        """
        self._dirty_profiles.add(profile.id)
        existing = self.profiles.get(profile.id)
        if existing is None:
            self.profiles[profile.id] = profile
            return True

        if partial:
            existing.display_name = profile.display_name or existing.display_name
            existing.avatar_url = profile.avatar_url or existing.avatar_url
            existing.profile_url = existing.profile_url or profile.profile_url
            existing.last_seen_at = profile.last_seen_at
            return False

        profile.display_name = profile.display_name or existing.display_name
        profile.avatar_url = profile.avatar_url or existing.avatar_url
        profile.profile_url = profile.profile_url or existing.profile_url
        if profile.followers is None:
            profile.followers = existing.followers
        if profile.following is None:
            profile.following = existing.following
        if profile.followers_collected is None:
            profile.followers_collected = existing.followers_collected
        profile.followers_fetch_attempted |= existing.followers_fetch_attempted
        profile.followers_fetched |= existing.followers_fetched
        profile.followers_oversized |= existing.followers_oversized
        profile.following_fetched |= existing.following_fetched
        profile.read_signed_in |= existing.read_signed_in
        self.profiles[profile.id] = profile
        return False

    def add_edge(self, edge: Relationship) -> bool:
        """Add ``source follows target`` once. Returns True when it is new."""
        if edge.source_id == edge.target_id or edge.key in self._edges:
            return False
        self._edges[edge.key] = edge
        self._new_edges.append(edge)
        self._followers.setdefault(edge.target_id, {})[edge.source_id] = None
        self._following.setdefault(edge.source_id, {})[edge.target_id] = None
        return True

    def bulk_add_edges(self, edges: Iterable[Relationship]) -> int:
        return sum(1 for edge in edges if self.add_edge(edge))

    def get_follower_ids(self, profile_id: str) -> List[str]:
        return list(self._followers.get(profile_id, ()))

    def get_following_ids(self, profile_id: str) -> List[str]:
        return list(self._following.get(profile_id, ()))

    def get_neighbour_ids(self, profile_id: str) -> List[str]:
        """Everybody linked to a profile in either direction, once each."""
        merged = dict(self._followers.get(profile_id, {}))
        merged.update(self._following.get(profile_id, {}))
        return list(merged)

    def get_followers(self, profile_id: str) -> List[Profile]:
        return [self.profiles[fid] for fid in self.get_follower_ids(profile_id) if fid in self.profiles]

    def persist(self) -> None:
        if hasattr(self.store, "save_changes"):
            changed = [self.profiles[pid] for pid in self._dirty_profiles if pid in self.profiles]
            self.store.save_changes(changed, self._new_edges)
        else:
            self.store.save(self.profiles, self.edges)
        self._dirty_profiles.clear()
        self._new_edges.clear()

    def archive_snapshot(self, timestamp: Optional[datetime] = None) -> None:
        try:
            self.store.archive_snapshot(timestamp)
        except OSError as exc:
            LOGGER.error("Failed to archive snapshot: %s", exc)


__all__ = ["GraphRepository"]
