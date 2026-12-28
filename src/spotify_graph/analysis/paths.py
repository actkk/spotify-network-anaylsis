"""Routes between two people, friend groups, and who is closest to whom."""
from __future__ import annotations

import math
from collections import deque
from typing import Dict, Iterator, List, Optional, Tuple

import networkx as nx

from spotify_graph.ids import canonical_profile_id


class PersonNotFound(LookupError):
    def __init__(self, query: str, candidates: Optional[List[str]] = None) -> None:
        self.query = query
        self.candidates = candidates or []
        super().__init__(query)


def find_person(graph: nx.DiGraph, query: str) -> str:
    """Resolve a profile link, an id or (part of) a name to one person in the graph."""
    query = query.strip()
    try:
        profile_id = canonical_profile_id(query)
    except ValueError:
        profile_id = None
    if profile_id in graph:
        return profile_id
    wanted = query.casefold()
    exact = [n for n, d in graph.nodes(data=True) if str(d.get("label", "")).casefold() == wanted]
    if len(exact) == 1:
        return exact[0]
    matches = exact or [n for n, d in graph.nodes(data=True) if wanted in str(d.get("label", "")).casefold()]
    if len(matches) == 1:
        return matches[0]
    matches.sort(key=lambda n: -graph.degree(n))
    raise PersonNotFound(query, matches[:10])


def _distances(neighbours, start: str, blocked: Optional[str] = None) -> Dict[str, int]:
    dist = {start: 0}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        if node == blocked:  # routes may end here but not pass through
            continue
        for other in neighbours(node):
            if other not in dist:
                dist[other] = dist[node] + 1
                queue.append(other)
    return dist


def find_routes(
    graph: nx.DiGraph,
    source: str,
    target: str,
    *,
    along_follows: bool = False,
    extra_steps: int = 1,
    limit: int = 10,
) -> List[List[str]]:
    """Routes from ``source`` to ``target``, shortest first.

    A step joins two people when either follows the other; with
    ``along_follows`` every step must be "follows" in the direction of
    travel. Returns the shortest routes, then ones up to ``extra_steps``
    longer, never visiting a person twice, at most ``limit`` in all.

    When the two are directly linked, that one-step route comes first and
    the rest are the ways around through other people: the shortest of
    those, whatever its length, and ones up to ``extra_steps`` longer.
    """
    if source not in graph or target not in graph:
        return []
    if source == target:
        return [[source]]
    if along_follows:
        forward, backward = graph.successors, graph.predecessors
    else:
        def forward(node):
            yield from graph.successors(node)
            yield from graph.predecessors(node)
        backward = forward

    to_target = _distances(backward, target)
    if source not in to_target:
        return []
    shortest = to_target[source]

    def walk(budget: int) -> Iterator[List[str]]:
        """Every simple route of exactly ``budget`` steps, pruned by distance left."""
        path, on_path = [source], {source}
        stack = [iter(sorted(set(forward(source))))]
        while stack:
            for nxt in stack[-1]:
                left = budget - len(path)
                if nxt in on_path or to_target.get(nxt, math.inf) > left:
                    continue
                if nxt == target:
                    if left == 0:
                        yield path + [target]
                    continue
                if left == 0:
                    continue
                path.append(nxt)
                on_path.add(nxt)
                stack.append(iter(sorted(set(forward(nxt)))))
                break
            else:
                stack.pop()
                on_path.discard(path.pop())

    routes: List[List[str]] = []
    if shortest == 1:
        routes.append([source, target])
        if limit <= 1:
            return routes
        to_target = _distances(backward, target, blocked=source)
        around = [to_target[n] + 1 for n in set(forward(source)) if n != target and n in to_target]
        if not around:
            return routes
        shortest = min(around)
    for budget in range(shortest, shortest + extra_steps + 1):
        for route in walk(budget):
            routes.append(route)
            if len(routes) >= limit:
                return routes
    return routes


def step_kind(graph: nx.DiGraph, a: str, b: str) -> str:
    """How two neighbouring people on a route are linked."""
    ab, ba = graph.has_edge(a, b), graph.has_edge(b, a)
    if ab and ba:
        return "mutual"
    return "follows" if ab else "followed by"


def closest_people(graph: nx.DiGraph, person: str, limit: int = 15) -> List[Tuple[str, float, int, bool]]:
    """People with the most in common with ``person``.

    Each shared connection counts for more when that connection knows few
    people (a shared close friend says more than a shared celebrity).
    Returns ``(id, score, shared connections, already linked)``.
    """
    undirected = graph.to_undirected(as_view=True)
    mine = set(undirected[person])
    scores: Dict[str, float] = {}
    shared: Dict[str, int] = {}
    for friend in mine:
        degree = undirected.degree(friend)
        if degree < 2:
            continue
        weight = 1.0 / math.log(degree + 1)
        for other in undirected[friend]:
            if other != person:
                scores[other] = scores.get(other, 0.0) + weight
                shared[other] = shared.get(other, 0) + 1
    ranked = sorted(scores, key=lambda n: (-scores[n], str(n)))[:limit]
    return [(n, scores[n], shared[n], n in mine) for n in ranked]


def friend_groups(graph: nx.DiGraph, min_size: int = 3) -> List[dict]:
    """Groups of people who are linked to each other more than to the rest."""
    if not graph.number_of_edges():
        return []
    undirected = nx.Graph(graph.to_undirected(as_view=True))
    groups = nx.community.louvain_communities(undirected, seed=7)
    result = []
    for members in groups:
        if len(members) < min_size:
            continue
        inside = undirected.subgraph(members)
        ranked = sorted(members, key=lambda n: (-inside.degree(n), str(n)))
        mutual = sum(1 for a, b in inside.edges() if graph.has_edge(a, b) and graph.has_edge(b, a))
        result.append({
            "members": ranked,
            "size": len(members),
            "links_inside": inside.number_of_edges(),
            "mutual_inside": mutual,
        })
    result.sort(key=lambda g: (-g["size"], str(g["members"][0])))
    return result


__all__ = ["PersonNotFound", "closest_people", "find_person", "find_routes", "friend_groups", "step_kind"]
