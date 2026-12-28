"""Spot follow-bots, and find tight friend groups without them.

A follow-bot follows huge numbers of strangers hoping to be followed back,
so it shows up in everybody's follower list and ties unrelated people
together. Left in, it distorts routes ("you both are followed by !") and
groups. Detection is a guess; ``mark-bot`` / ``unmark-bot`` overrule it.
"""
from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Set

import networkx as nx

# A real person rarely follows this many accounts.
FOLLOWING_LIMIT = 5000
# How many of the people someone follows must be checkable before
# "none of them follow back" counts as evidence.
MIN_CHECKED = 5
MIN_CHECKED_WITH_FOLLOWERS = 8


def detect_bots(graph: nx.DiGraph) -> Dict[str, str]:
    """Profiles that look like follow-bots, each with the reason in plain words."""
    found: Dict[str, str] = {}
    for node, attrs in graph.nodes(data=True):
        following = attrs.get("following")
        if isinstance(following, int) and following >= FOLLOWING_LIMIT:
            found[node] = f"follows {following:,} accounts on Spotify"
            continue
        name = str(attrs.get("label") or "").strip()
        if name.startswith("!"):
            found[node] = "name starts with '!', a trick to appear first in follower lists"
            continue
        # People this profile follows whose own following list we have read:
        # for those we know for certain whether they follow back.
        checked = [t for t in graph.successors(node) if graph.nodes[t].get("following_fetched")]
        if len(checked) < MIN_CHECKED or any(graph.has_edge(t, node) for t in checked):
            continue
        if graph.in_degree(node) == 0 or len(checked) >= MIN_CHECKED_WITH_FOLLOWERS:
            found[node] = f"follows {graph.out_degree(node)} people here and none of the {len(checked)} we could check follow back"
    return found


def apply_bot_flags(graph: nx.DiGraph, marks: Optional[Mapping[str, bool]] = None) -> Set[str]:
    """Set ``bot`` / ``bot_reason`` on every node; hand marks overrule the guess."""
    marks = marks or {}
    guessed = detect_bots(graph)
    bots: Set[str] = set()
    for node in graph:
        if node in marks:
            is_bot = bool(marks[node])
            reason = "marked as a bot by you" if is_bot else ""
        else:
            is_bot = node in guessed
            reason = guessed.get(node, "")
        graph.nodes[node]["bot"] = is_bot
        if is_bot:
            graph.nodes[node]["bot_reason"] = reason
            bots.add(node)
        else:
            graph.nodes[node].pop("bot_reason", None)
    return bots


def bots_in(graph: nx.DiGraph) -> Set[str]:
    return {node for node, flag in graph.nodes(data="bot") if flag}


def _prune(graph: nx.Graph, members: Set[str], min_links: int) -> Set[str]:
    """Drop members with fewer than ``min_links`` links inside, until none are left."""
    members = set(members)
    while True:
        weak = {n for n in members if sum(1 for m in graph[n] if m in members) < min_links}
        if not weak:
            return members
        members -= weak


def tight_groups(graph: nx.DiGraph, *, max_size: int = 40, min_size: int = 3, seed: int = 7) -> List[List[str]]:
    """Friend groups: small sets of people densely linked to each other.

    Bots are left out, a mutual follow counts double, and any group larger
    than ``max_size`` is split again for as long as it has structure to
    split along. Everyone in a group has at least two links inside it, so
    somebody who merely follows one popular account belongs to no group.
    Each group is ordered from most to least linked inside it; groups are
    ordered largest first.
    """
    bots = bots_in(graph)
    plain = nx.Graph()
    for a, b in graph.edges():
        if a == b or a in bots or b in bots:
            continue
        if plain.has_edge(a, b):
            plain[a][b]["weight"] = 2
        else:
            plain.add_edge(a, b, weight=1)
    plain = nx.k_core(plain, 2) if plain.number_of_edges() else plain
    if not plain.number_of_edges():
        return []

    def ordered(members) -> nx.Graph:
        """The same sub-network every run: sets have no fixed order, sorted lists do."""
        sub = nx.Graph()
        sub.add_nodes_from(sorted(members, key=str))
        links = [(a, b, data["weight"]) for a in sub for b, data in plain[a].items() if b in sub and str(a) < str(b)]
        sub.add_weighted_edges_from(sorted(links, key=lambda link: (str(link[0]), str(link[1]))))
        return sub

    def split(members, resolution: float) -> List[Set[str]]:
        parts = nx.community.louvain_communities(ordered(members), weight="weight", resolution=resolution, seed=seed)
        return sorted((set(p) for p in parts), key=lambda p: min(map(str, p)))

    finished: List[Set[str]] = []
    queue = split(plain.nodes, 1.0)
    while queue:
        members = _prune(plain, queue.pop(), 2)
        if len(members) < min_size:
            continue
        if len(members) <= max_size:
            finished.append(members)
            continue
        parts = split(members, 1.5)
        if len(parts) < 2 or max(map(len, parts)) == len(members):
            finished.append(members)  # one solid block: nothing to split along
        else:
            queue.extend(parts)

    groups = []
    for members in finished:
        inside = plain.subgraph(members)
        groups.append(sorted(members, key=lambda n: (-inside.degree(n, weight="weight"), str(n))))
    groups.sort(key=lambda g: (-len(g), str(g[0])))
    return groups


__all__ = ["apply_bot_flags", "bots_in", "detect_bots", "tight_groups"]
