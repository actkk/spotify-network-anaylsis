from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Tuple

import networkx as nx

from spotify_graph.analysis.bots import apply_bot_flags
from spotify_graph.logging import get_logger
from spotify_graph.models import Profile, Relationship
from spotify_graph.storage.sqlite_store import SqliteGraphStore

LOGGER = get_logger(__name__)


def load_state(store=None) -> Tuple[Dict[str, Profile], List[Relationship]]:
    repo_store = store or SqliteGraphStore()
    profiles = repo_store.load_profiles()
    edges = repo_store.load_edges()
    LOGGER.info("Loaded %d profiles and %d edges", len(profiles), len(edges))
    return profiles, edges


def build_display_graph(
    *,
    store=None,
    include_private: bool = True,
) -> nx.DiGraph:
    """Directed graph where an edge ``a -> b`` means ``a`` follows ``b``."""
    store = store or SqliteGraphStore()
    profiles, edges = load_state(store)
    graph = nx.DiGraph()

    for profile in profiles.values():
        if not include_private and profile.is_private:
            continue
        data = {k: v for k, v in profile.model_dump(mode="json").items() if v is not None}
        data["label"] = profile.display_name or profile.id
        graph.add_node(profile.id, **data)

    for edge in edges:
        if edge.source_id in graph and edge.target_id in graph:
            graph.add_edge(edge.source_id, edge.target_id)

    marks = store.load_bot_marks() if hasattr(store, "load_bot_marks") else {}
    apply_bot_flags(graph, marks)
    LOGGER.info("Graph contains %d people and %d follow links", graph.number_of_nodes(), graph.number_of_edges())
    return graph


def export_graphml(graph: nx.DiGraph, path: Path) -> None:
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    nx.write_graphml(graph, path)
    LOGGER.info("Graph written to %s", path)


__all__ = ["build_display_graph", "export_graphml", "load_state"]
