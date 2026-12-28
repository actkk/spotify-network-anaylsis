"""Network measures used by the ``stats`` command and the HTML viewer.

Everything here is plain Python on top of NetworkX, so no NumPy or SciPy is
needed.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List

import networkx as nx

from spotify_graph.analysis.bots import bots_in, tight_groups
from spotify_graph.analysis.loops import iter_triangles


def pagerank(graph: nx.DiGraph, damping: float = 0.85, iterations: int = 60, tol: float = 1e-9) -> Dict[str, float]:
    """PageRank by power iteration. Being followed by well-followed people scores high."""
    n = graph.number_of_nodes()
    if n == 0:
        return {}
    rank = dict.fromkeys(graph, 1.0 / n)
    out_degree = dict(graph.out_degree())
    dangling = [node for node, degree in out_degree.items() if degree == 0]
    for _ in range(iterations):
        base = (1.0 - damping) / n + damping * sum(rank[node] for node in dangling) / n
        new = dict.fromkeys(graph, base)
        for node, degree in out_degree.items():
            if degree:
                share = damping * rank[node] / degree
                for target in graph.successors(node):
                    new[target] += share
        change = sum(abs(new[node] - rank[node]) for node in graph)
        rank = new
        if change < tol * n:
            break
    return rank


def compute_metrics(graph: nx.DiGraph) -> Dict[str, Any]:
    """Per-person and whole-network measures for a follow graph."""
    undirected = graph.to_undirected(as_view=True)
    ranks = pagerank(graph)

    triangle_counts: Counter = Counter()
    triangle_total = 0
    for trio in iter_triangles(undirected):
        triangle_total += 1
        triangle_counts.update(trio)

    communities: Dict[str, int] = {}
    # Friend groups, numbered from largest to smallest. Bots, loners and
    # people who only follow one popular account belong to no group.
    for index, group in enumerate(tight_groups(graph)):
        for node in group:
            communities[node] = index

    mutual_pairs = 0
    people: Dict[str, Dict[str, Any]] = {}
    for node in graph:
        followers = set(graph.predecessors(node))
        following = set(graph.successors(node))
        mutual = followers & following
        mutual_pairs += len(mutual)
        people[node] = {
            "followers_in_graph": len(followers),
            "following_in_graph": len(following),
            "mutual": len(mutual),
            "triangles": triangle_counts.get(node, 0),
            "pagerank": ranks.get(node, 0.0),
            "community": communities.get(node, -1),
        }

    n = graph.number_of_nodes()
    components = [len(c) for c in nx.connected_components(undirected)] if n else []
    summary = {
        "people": n,
        "follows": graph.number_of_edges(),
        "mutual_pairs": mutual_pairs // 2,
        "triangles": triangle_total,
        "communities": len(set(communities.values())),
        "bots": len(bots_in(graph)),
        "components": len(components),
        "largest_component": max(components, default=0),
        "density": (graph.number_of_edges() / (n * (n - 1))) if n > 1 else 0.0,
    }
    return {"summary": summary, "people": people}


def top_people(graph: nx.DiGraph, metrics: Dict[str, Any], key: str, limit: int = 10) -> List[tuple]:
    people = metrics["people"]
    bots = bots_in(graph)
    ranked = sorted((node for node in people if node not in bots), key=lambda node: (-people[node][key], str(graph.nodes[node].get("label", node))))
    return [(graph.nodes[node].get("label", node), people[node][key]) for node in ranked[:limit]]


__all__ = ["compute_metrics", "pagerank", "top_people"]
