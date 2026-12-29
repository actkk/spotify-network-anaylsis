"""The whole network held in memory as compact arrays, ready to answer the app.

People are numbered 0..n-1 in one snapshot. Follow links are stored twice in
compressed form (who each person follows, who follows each person) so that a
person's neighbours are a slice, not a search. A new snapshot gets a new
``version``; the app reloads when it sees the version change.
"""
from __future__ import annotations

import heapq
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import igraph
import numpy as np

from spotify_graph.analysis.bots import FOLLOWING_LIMIT, MIN_CHECKED, MIN_CHECKED_WITH_FOLLOWERS
from spotify_graph.server.layout import compute_layout

FLAG_READ = 1  # this person's own lists were read
FLAG_BOT = 2
FLAG_PRIVATE = 4
GRID = 192
MAX_ROUTES = 30


def _csr(sources: np.ndarray, targets: np.ndarray, count: int) -> Tuple[np.ndarray, np.ndarray]:
    order = np.lexsort((targets, sources))
    indices = targets[order].astype(np.int32)
    pointers = np.zeros(count + 1, dtype=np.int64)
    np.cumsum(np.bincount(sources, minlength=count), out=pointers[1:])
    return pointers, indices


@dataclass
class Network:
    version: int
    loaded_at: float
    ids: List[str]
    names: List[str]
    lowered: List[str]
    avatars: List[Optional[str]]
    followers: List[Optional[int]]
    following: List[Optional[int]]
    collected: List[Optional[int]]
    attempted: np.ndarray
    fetched: np.ndarray
    oversized: np.ndarray
    following_read: np.ndarray
    private: np.ndarray
    bot: np.ndarray
    bot_reason: Dict[int, str]
    out_ptr: np.ndarray
    out_idx: np.ndarray
    in_ptr: np.ndarray
    in_idx: np.ndarray
    links: int
    degree: np.ndarray
    graph: igraph.Graph  # undirected, one edge per pair, bots cut loose
    community: np.ndarray
    community_sizes: List[int]
    xy: np.ndarray
    radius: np.ndarray
    cells: Dict[int, np.ndarray] = field(default_factory=dict)
    bounds: Tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    by_degree: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int32))
    index_of: Dict[str, int] = field(default_factory=dict)

    # ---- neighbours -----------------------------------------------------
    def follows(self, person: int) -> np.ndarray:
        return self.out_idx[self.out_ptr[person]:self.out_ptr[person + 1]]

    def followed_by(self, person: int) -> np.ndarray:
        return self.in_idx[self.in_ptr[person]:self.in_ptr[person + 1]]

    def has_link(self, source: int, target: int) -> bool:
        row = self.follows(source)
        spot = int(np.searchsorted(row, target))
        return spot < len(row) and int(row[spot]) == target

    def brief(self, person: int) -> dict:
        return {
            "i": int(person),
            "id": self.ids[person],
            "name": self.names[person],
            "avatar": self.avatars[person],
            "links": int(self.degree[person]),
            "bot": bool(self.bot[person]),
        }

    def binary(self) -> bytes:
        """Positions, dot sizes, community and flags for every person, as raw arrays."""
        flags = (
            (self.attempted | self.following_read).astype(np.uint8) * FLAG_READ
            | self.bot.astype(np.uint8) * FLAG_BOT
            | self.private.astype(np.uint8) * FLAG_PRIVATE
        )
        return b"".join(
            [
                self.xy.astype("<f4").tobytes(),
                self.radius.astype("<f4").tobytes(),
                np.minimum(self.community, 65535).astype("<u2").tobytes(),
                flags.tobytes(),
            ]
        )

    # ---- search ---------------------------------------------------------
    def search(self, text: str, limit: int = 20) -> List[dict]:
        query = text.strip()
        if not query:
            return []
        if "/user/" in query:
            query = query.split("/user/", 1)[1].split("?", 1)[0].strip("/")
        exact = self.index_of.get(query)
        needle = query.lower()
        hits = [i for i, name in enumerate(self.lowered) if needle in name]
        def rank(i: int) -> Tuple[int, int, int]:
            name = self.lowered[i]
            kind = 0 if name == needle else 1 if name.startswith(needle) else 2
            return (int(self.bot[i]), kind, -int(self.degree[i]))
        best = heapq.nsmallest(limit, hits, key=rank)
        if exact is not None:
            best = [exact] + [i for i in best if i != exact]
        return [self.brief(i) for i in best[:limit]]

    # ---- one person -----------------------------------------------------
    def person(self, person: int, cap: int = 250) -> dict:
        out = self.follows(person)
        inn = self.followed_by(person)
        mutual = np.intersect1d(out, inn, assume_unique=True)
        only_out = np.setdiff1d(out, mutual, assume_unique=True)
        only_in = np.setdiff1d(inn, mutual, assume_unique=True)

        def listing(people: np.ndarray) -> dict:
            if len(people) > cap:
                keep = people[np.argsort(-self.degree[people], kind="stable")[:cap]]
            else:
                keep = people[np.argsort(-self.degree[people], kind="stable")]
            return {"total": int(len(people)), "people": [self.brief(int(i)) for i in keep]}

        gaps = []
        followers = self.followers[person]
        if self.private[person]:
            gaps.append("This profile is closed, so its lists could not be read.")
        elif not self.attempted[person]:
            gaps.append("This person's follower list has not been read yet. Only links found from other people's lists are shown.")
        elif self.oversized[person]:
            gaps.append("The follower list is too large to read in full, so only part of it is shown.")
        elif followers is not None and self.collected[person] is not None and self.collected[person] < followers:
            gaps.append(f"Spotify showed {self.collected[person]:,} of {followers:,} followers. Closed accounts are not listed.")
        if not self.following_read[person]:
            gaps.append("Who this person follows is known only where it showed up in other people's follower lists.")

        neighbours = np.union1d(out, inn)
        return {
            **self.brief(person),
            "url": f"https://open.spotify.com/user/{self.ids[person]}",
            "followers": followers,
            "following": self.following[person],
            "private": bool(self.private[person]),
            "botReason": self.bot_reason.get(person, ""),
            "community": int(self.community[person]),
            "communitySize": self.community_sizes[int(self.community[person])],
            "mutual": listing(mutual),
            "followersOnly": listing(only_in),
            "followingOnly": listing(only_out),
            "gaps": gaps,
            "neighbours": [int(i) for i in neighbours[:20000]],
            "mutualIndex": [int(i) for i in mutual[:20000]],
            "circles": self.circles(person, neighbours),
        }

    def circles(self, person: int, neighbours: np.ndarray, most: int = 2500) -> List[dict]:
        """Friend circles: groups among this person's own neighbours who know each other."""
        people = neighbours[~self.bot[neighbours]]
        if len(people) > most:
            people = people[np.argsort(-self.degree[people], kind="stable")[:most]]
        if len(people) < 3:
            return []
        sub = self.graph.induced_subgraph([int(i) for i in people])
        if sub.ecount() == 0:
            return []
        membership = sub.community_multilevel().membership
        groups: Dict[int, List[int]] = {}
        for local, group in enumerate(membership):
            groups.setdefault(group, []).append(local)
        inner = sub.degree()
        found = []
        for members in groups.values():
            members = [m for m in members if inner[m] > 0]
            if len(members) < 3:
                continue
            members.sort(key=lambda m: -inner[m])
            block = sub.induced_subgraph(members)
            possible = len(members) * (len(members) - 1) / 2
            found.append(
                {
                    "size": len(members),
                    "density": round(block.ecount() / possible, 2) if possible else 0,
                    "people": [self.brief(int(people[m])) for m in members[:60]],
                    "index": [int(people[m]) for m in members],
                }
            )
        found.sort(key=lambda g: (-g["size"], -g["density"]))
        return found[:25]

    # ---- routes ---------------------------------------------------------
    def routes(self, start: int, end: int, extra: int = 0, limit: int = MAX_ROUTES) -> dict:
        if start == end:
            return {"steps": 0, "direct": False, "routes": []}
        graph = self.graph
        direct = graph.are_adjacent(start, end) if hasattr(graph, "are_adjacent") else graph.are_connected(start, end)
        if direct:
            # Show the ways round the direct link, which is what is interesting here.
            graph = graph.copy()
            graph.delete_edges([graph.get_eid(start, end)])
        from_start = graph.distances(source=start)[0]
        steps = from_start[end]
        if steps == float("inf"):
            return {"steps": None, "direct": direct, "routes": []}
        steps = int(steps)
        to_end = graph.distances(source=end)[0]
        budget = steps + max(0, min(extra, 2))
        found: List[List[int]] = []
        path = [start]
        on_path = {start}
        adjacency = graph.neighbors

        def walk(node: int) -> None:
            if len(found) >= limit:
                return
            if node == end:
                found.append(list(path))
                return
            used = len(path) - 1
            options = [v for v in adjacency(node) if v not in on_path and used + 1 + to_end[v] <= budget]
            options.sort(key=lambda v: (to_end[v], -int(self.degree[v])))
            for nxt in options[:400]:
                path.append(nxt)
                on_path.add(nxt)
                walk(nxt)
                on_path.discard(nxt)
                path.pop()
                if len(found) >= limit:
                    return

        walk(start)
        found.sort(key=len)
        return {
            "steps": steps,
            "direct": direct,
            "routes": [
                {
                    "people": [self.brief(i) for i in route],
                    "kinds": [self.kind(a, b) for a, b in zip(route, route[1:])],
                }
                for route in found
            ],
        }

    def kind(self, a: int, b: int) -> str:
        forward = self.has_link(a, b)
        back = self.has_link(b, a)
        return "mutual" if forward and back else "follows" if forward else "followed"

    # ---- what is on screen ----------------------------------------------
    def view(self, x0: float, y0: float, x1: float, y1: float, labels: int = 80, edge_nodes: int = 2500) -> dict:
        min_x, min_y, width, height = self.bounds
        col0 = int(np.clip((x0 - min_x) / width * GRID, 0, GRID - 1))
        col1 = int(np.clip((x1 - min_x) / width * GRID, 0, GRID - 1))
        row0 = int(np.clip((y0 - min_y) / height * GRID, 0, GRID - 1))
        row1 = int(np.clip((y1 - min_y) / height * GRID, 0, GRID - 1))
        cell_count = (col1 - col0 + 1) * (row1 - row0 + 1)
        if cell_count > GRID * GRID // 6:
            pool = self.by_degree[:4000]
            inside = pool[
                (self.xy[pool, 0] >= x0) & (self.xy[pool, 0] <= x1) & (self.xy[pool, 1] >= y0) & (self.xy[pool, 1] <= y1)
            ]
            return {"people": [self._label(int(i)) for i in inside[:labels]], "edges": [], "count": None}
        parts = [
            self.cells[row * GRID + col]
            for row in range(row0, row1 + 1)
            for col in range(col0, col1 + 1)
            if row * GRID + col in self.cells
        ]
        if not parts:
            return {"people": [], "edges": [], "count": 0}
        pool = np.concatenate(parts)
        inside = pool[
            (self.xy[pool, 0] >= x0) & (self.xy[pool, 0] <= x1) & (self.xy[pool, 1] >= y0) & (self.xy[pool, 1] <= y1)
        ]
        inside = inside[np.argsort(-self.degree[inside], kind="stable")]
        edges: List[int] = []
        if 0 < len(inside) <= edge_nodes:
            members = np.zeros(len(self.ids), dtype=bool)
            members[inside] = True
            for person in inside:
                row = self.follows(int(person))
                for other in row[members[row]]:
                    edges.append(int(person))
                    edges.append(int(other))
                if len(edges) > 60000:
                    break
        return {"people": [self._label(int(i)) for i in inside[:labels]], "edges": edges, "count": int(len(inside))}

    def _label(self, person: int) -> dict:
        return {"i": person, "name": self.names[person], "avatar": self.avatars[person]}


def _https(value: Optional[str]) -> Optional[str]:
    return value if isinstance(value, str) and value.startswith("https://") else None


def _find_bots(net_args: dict, marks: Dict[str, bool]) -> Tuple[np.ndarray, Dict[int, str]]:
    ids, names, following = net_args["ids"], net_args["names"], net_args["following"]
    out_ptr, out_idx, in_ptr, in_idx = net_args["out_ptr"], net_args["out_idx"], net_args["in_ptr"], net_args["in_idx"]
    following_read = net_args["following_read"]
    count = len(ids)
    bot = np.zeros(count, dtype=bool)
    reason: Dict[int, str] = {}
    out_degree = np.diff(out_ptr)
    for person in range(count):
        many = following[person]
        if isinstance(many, int) and many >= FOLLOWING_LIMIT:
            bot[person] = True
            reason[person] = f"follows {many:,} accounts on Spotify"
        elif names[person].lstrip().startswith("!"):
            bot[person] = True
            reason[person] = "name starts with '!', a trick to appear first in follower lists"
    for person in np.flatnonzero((out_degree >= MIN_CHECKED) & ~bot):
        person = int(person)
        row = out_idx[out_ptr[person]:out_ptr[person + 1]]
        checked = row[following_read[row]]
        if len(checked) < MIN_CHECKED:
            continue
        fans = in_idx[in_ptr[person]:in_ptr[person + 1]]
        if len(fans) and np.isin(checked, fans, assume_unique=True).any():
            continue
        if len(fans) == 0 or len(checked) >= MIN_CHECKED_WITH_FOLLOWERS:
            bot[person] = True
            reason[person] = f"follows {len(row)} people here and none of the {len(checked)} we could check follow back"
    index_of = net_args["index_of"]
    for profile_id, verdict in marks.items():
        person = index_of.get(profile_id)
        if person is None:
            continue
        bot[person] = bool(verdict)
        if verdict:
            reason[person] = "marked as a bot by you"
        else:
            reason.pop(person, None)
    return bot, reason


def database_size(path: Path) -> Tuple[int, int]:
    """People and links currently in the database (cheap; used to notice new data)."""
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)) as db:
        people = db.execute("SELECT count(*) FROM profiles").fetchone()[0]
        links = db.execute("SELECT count(*) FROM edges").fetchone()[0]
    return int(people), int(links)


def load_network(path: Path, version: int = 1) -> Network:
    """Read one consistent snapshot of the database and prepare it for the app."""
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)) as db:
        db.execute("BEGIN")  # one read transaction: profiles and links from the same moment
        rows = db.execute(
            "SELECT id, display_name, followers, following, avatar_url, is_private, followers_fetch_attempted, "
            "followers_fetched, followers_oversized, followers_collected, following_fetched FROM profiles"
        ).fetchall()
        ids = [row[0] for row in rows]
        index_of = {profile_id: i for i, profile_id in enumerate(ids)}
        sources: List[int] = []
        targets: List[int] = []
        lookup = index_of.get
        for source, target in db.execute("SELECT source_id, target_id FROM edges"):
            a = lookup(source)
            b = lookup(target)
            if a is not None and b is not None and a != b:
                sources.append(a)
                targets.append(b)
        marks = {pid: bool(flag) for pid, flag in db.execute("SELECT profile_id, is_bot FROM bot_marks")}
        db.execute("ROLLBACK")

    count = len(ids)
    src = np.asarray(sources, dtype=np.int32)
    dst = np.asarray(targets, dtype=np.int32)
    out_ptr, out_idx = _csr(src, dst, count)
    in_ptr, in_idx = _csr(dst, src, count)
    names = [(row[1] or row[0]) for row in rows]
    args = {
        "ids": ids,
        "names": names,
        "following": [row[3] for row in rows],
        "out_ptr": out_ptr,
        "out_idx": out_idx,
        "in_ptr": in_ptr,
        "in_idx": in_idx,
        "following_read": np.array([bool(row[10]) for row in rows], dtype=bool),
        "index_of": index_of,
    }
    bot, bot_reason = _find_bots(args, marks)

    # Undirected, one edge per pair, and nothing through bots: they tie strangers together.
    keep = ~(bot[src] | bot[dst])
    low = np.minimum(src[keep], dst[keep]).astype(np.int64)
    high = np.maximum(src[keep], dst[keep]).astype(np.int64)
    pairs = np.unique(low * count + high)
    edge_list = np.stack([pairs // count, pairs % count], axis=1)
    graph = igraph.Graph(n=count, edges=edge_list.tolist(), directed=False)
    degree = np.asarray(graph.degree(), dtype=np.int32)

    levels = graph.community_multilevel(return_levels=True) if graph.ecount() else []
    if levels:
        fine = np.asarray(levels[0].membership, dtype=np.int64)
        top_raw = np.asarray(levels[-1].membership, dtype=np.int64)
    else:
        fine = np.arange(count, dtype=np.int64)
        top_raw = np.zeros(count, dtype=np.int64)
    # People with no links at all (bots, mostly) go together in one last community.
    lonely = degree == 0
    if lonely.any():
        top_raw[lonely] = top_raw.max() + 1 if count else 0
        fine[lonely] = fine.max() + 1
    # Number communities by size, biggest first, so colours and names are stable-ish.
    sizes = np.bincount(top_raw)
    order = np.argsort(-sizes, kind="stable")
    if lonely.any():
        last = int(top_raw[np.flatnonzero(lonely)[0]])
        order = np.concatenate([order[order != last], [last]])
    renumber = np.empty(len(sizes), dtype=np.int64)
    renumber[order] = np.arange(len(sizes))
    community = renumber[top_raw]
    _, fine = np.unique(fine, return_inverse=True)
    top_of_fine = np.zeros(int(fine.max()) + 1 if count else 0, dtype=np.int64)
    top_of_fine[fine] = community

    a = community[edge_list[:, 0]] if len(edge_list) else np.zeros(0, dtype=np.int64)
    b = community[edge_list[:, 1]] if len(edge_list) else np.zeros(0, dtype=np.int64)
    cross = a != b
    tops = len(sizes)
    keys, weights = np.unique(np.minimum(a[cross], b[cross]) * tops + np.maximum(a[cross], b[cross]), return_counts=True)
    top_links = [(int(k // tops), int(k % tops), float(w)) for k, w in zip(keys, weights)]
    xy, radius = compute_layout(degree, fine, top_of_fine, top_links)

    network = Network(
        version=version,
        loaded_at=time.time(),
        ids=ids,
        names=names,
        lowered=[name.lower() for name in names],
        avatars=[_https(row[4]) for row in rows],
        followers=[row[2] for row in rows],
        following=args["following"],
        collected=[row[9] for row in rows],
        attempted=np.array([bool(row[6]) for row in rows], dtype=bool),
        fetched=np.array([bool(row[7]) for row in rows], dtype=bool),
        oversized=np.array([bool(row[8]) for row in rows], dtype=bool),
        following_read=args["following_read"],
        private=np.array([bool(row[5]) for row in rows], dtype=bool),
        bot=bot,
        bot_reason=bot_reason,
        out_ptr=out_ptr,
        out_idx=out_idx,
        in_ptr=in_ptr,
        in_idx=in_idx,
        links=int(len(src)),
        degree=degree,
        graph=graph,
        community=community,
        community_sizes=[int(s) for s in np.bincount(community, minlength=tops)],
        xy=xy,
        radius=radius,
        index_of=index_of,
    )
    _index_space(network)
    return network


def _index_space(network: Network) -> None:
    xy = network.xy
    if not len(xy):
        return
    min_x, min_y = float(xy[:, 0].min()), float(xy[:, 1].min())
    width = max(float(xy[:, 0].max()) - min_x, 1e-6)
    height = max(float(xy[:, 1].max()) - min_y, 1e-6)
    network.bounds = (min_x, min_y, width, height)
    col = np.clip(((xy[:, 0] - min_x) / width * GRID).astype(np.int64), 0, GRID - 1)
    row = np.clip(((xy[:, 1] - min_y) / height * GRID).astype(np.int64), 0, GRID - 1)
    cell = row * GRID + col
    order = np.argsort(cell, kind="stable")
    sorted_cell = cell[order]
    starts = np.flatnonzero(np.r_[True, sorted_cell[1:] != sorted_cell[:-1]])
    ends = np.r_[starts[1:], len(order)]
    network.cells = {int(sorted_cell[s]): order[s:e].astype(np.int32) for s, e in zip(starts, ends)}
    network.by_degree = np.argsort(-network.degree, kind="stable").astype(np.int32)
