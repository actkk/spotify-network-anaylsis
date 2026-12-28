from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Set, Tuple

from spotify_graph.models.profile import Profile, Relationship


@dataclass
class RunRecorder:
    """Remembers which profiles and edges one crawl touched."""

    profile_ids: Set[str] = field(default_factory=set)
    _edges: Dict[Tuple[str, str], Relationship] = field(default_factory=dict)

    @property
    def edges(self) -> List[Relationship]:
        return list(self._edges.values())

    def record_profile(self, profile: Profile) -> None:
        self.profile_ids.add(profile.id)

    def record_edge(self, edge: Relationship) -> None:
        self._edges.setdefault(edge.key, edge)


__all__ = ["RunRecorder"]
