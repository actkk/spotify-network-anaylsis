from __future__ import annotations

from typing import Iterator, List, Optional, Tuple

import networkx as nx

from spotify_graph.analysis.graph_builder import build_display_graph
from spotify_graph.logging import get_logger

LOGGER = get_logger(__name__)


def iter_triangles(graph: nx.Graph) -> Iterator[Tuple[str, str, str]]:
    """Yield each triangle once.

    Nodes are ranked by degree and every edge is only followed "upwards",
    which keeps the work small even around very well-connected people.
    """
    rank = {node: i for i, node in enumerate(sorted(graph, key=lambda n: (graph.degree(n), str(n))))}
    higher = {node: {n for n in graph[node] if rank[n] > rank[node]} for node in graph}
    for node in graph:
        for other in higher[node]:
            for third in higher[node] & higher[other]:
                yield (node, other, third)


def find_triangles(
    include_private: bool = True,
    *,
    graph: Optional[nx.DiGraph] = None,
) -> List[Tuple[str, str, str]]:
    """Return triangles (three people all linked to each other) by display name."""
    digraph = graph if graph is not None else build_display_graph(include_private=include_private)
    undirected = digraph.to_undirected(as_view=True)

    results = []
    for trio in iter_triangles(undirected):
        results.append(tuple(sorted(str(digraph.nodes[n].get("label", n)) for n in trio)))

    LOGGER.info("Detected %d triangles", len(results))
    return sorted(results)


__all__ = ["find_triangles", "iter_triangles"]
