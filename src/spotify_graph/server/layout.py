"""Place every person on a plane, fast enough to redo while a crawl runs.

Force-directed layouts take minutes at half a million people. Instead the
picture is built from the groups the network already has:

* each small group of people becomes a disc, best-connected person in the middle;
* the discs of one large community are packed together into a bigger disc;
* the large communities are arranged so that strongly linked ones sit close.

Everything is array arithmetic, so half a million people take about a second.
"""
from __future__ import annotations

import math
from typing import Sequence, Tuple

import numpy as np

GOLDEN_ANGLE = math.pi * (3.0 - math.sqrt(5.0))


def node_radius(degree: np.ndarray) -> np.ndarray:
    """Dot size in world units; one person with one link takes about one unit of room."""
    return (0.32 * (1.0 + np.log2(1.0 + degree)) ** 0.85).astype(np.float32)


def _spiral(group: np.ndarray, area: np.ndarray, order_key: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Lay items out on a sunflower spiral inside their group, biggest first.

    Returns each item's offset from its group's centre and each group's radius.
    """
    count = len(group)
    order = np.lexsort((-order_key, group))
    sorted_group = group[order]
    sorted_area = area[order]
    starts = np.flatnonzero(np.r_[True, sorted_group[1:] != sorted_group[:-1]])
    rank = np.arange(count) - np.repeat(starts, np.diff(np.r_[starts, count]))
    running = np.cumsum(sorted_area)
    before = running - sorted_area
    base = np.repeat(before[starts], np.diff(np.r_[starts, count]))
    # Radius at which the area used so far (plus half of this item) is enclosed.
    distance = np.sqrt((before - base + sorted_area * 0.5) / math.pi)
    distance[rank == 0] = 0.0
    angle = rank * GOLDEN_ANGLE
    dx = np.empty(count)
    dy = np.empty(count)
    dx[order] = distance * np.cos(angle)
    dy[order] = distance * np.sin(angle)
    reach = np.empty(count)
    reach[order] = distance + np.sqrt(sorted_area / math.pi)
    groups = int(group.max()) + 1 if count else 0
    radius = np.zeros(groups)
    np.maximum.at(radius, group, reach)
    return dx, dy, radius


def _separate(centres: np.ndarray, radii: np.ndarray, rounds: int = 400, gap: float = 1.0) -> np.ndarray:
    """Push overlapping discs apart while gently pulling everything together."""
    centres = centres.copy()
    count = len(centres)
    if count < 2:
        return centres
    reach = radii[:, None] + radii[None, :] + gap
    weight = radii ** 2 + 1e-9
    share = weight[None, :] / (weight[:, None] + weight[None, :])  # small discs move more
    for step in range(rounds):
        delta = centres[:, None, :] - centres[None, :, :]
        dist = np.sqrt((delta ** 2).sum(axis=2))
        np.fill_diagonal(dist, 1.0)
        overlap = reach - dist
        np.fill_diagonal(overlap, 0.0)
        overlap = np.clip(overlap, 0.0, None)
        if step > rounds * 0.6 and not overlap.any():
            break
        push = (delta / np.maximum(dist, 1e-9)[:, :, None]) * (overlap * share)[:, :, None]
        centres += push.sum(axis=1) * 0.5
        if step < rounds * 0.6:
            centres *= 0.992  # gravity, so the picture stays compact
    return centres


def compute_layout(
    degree: np.ndarray,
    fine: np.ndarray,
    top_of_fine: np.ndarray,
    top_links: Sequence[Tuple[int, int, float]],
    seed: int = 7,
) -> Tuple[np.ndarray, np.ndarray]:
    """Positions (n, 2 float32) and dot radii for everybody.

    ``fine`` is each person's small group, ``top_of_fine`` the large community
    of each small group, ``top_links`` the weighted links between communities.
    """
    radius = node_radius(degree)
    room = (2.3 * radius.astype(np.float64)) ** 2
    dx, dy, fine_radius = _spiral(fine, room, degree.astype(np.float64))

    fine_area = math.pi * (fine_radius + 0.8) ** 2 * 1.25
    fdx, fdy, top_radius = _spiral(top_of_fine, fine_area, fine_area)

    tops = len(top_radius)
    rng = np.random.default_rng(seed)
    centres = rng.normal(size=(tops, 2))
    if tops > 1:
        try:
            import igraph

            graph = igraph.Graph(n=tops, edges=[(a, b) for a, b, _ in top_links], directed=False)
            weights = [math.log1p(w) for _, _, w in top_links]
            start = centres.tolist()
            coords = graph.layout_fruchterman_reingold(weights=weights or None, seed=start, niter=300)
            centres = np.array(coords.coords, dtype=np.float64)
        except Exception:  # noqa: BLE001 - a plain random start still gives a tidy picture
            pass
        centres -= centres.mean(axis=0)
        spread = np.abs(centres).max() or 1.0
        target = math.sqrt((top_radius ** 2).sum()) * 1.6
        centres *= target / spread
        centres = _separate(centres, top_radius, gap=max(2.0, float(top_radius.max()) * 0.03))

    top_of_node = top_of_fine[fine]
    x = centres[top_of_node, 0] + fdx[fine] + dx
    y = centres[top_of_node, 1] + fdy[fine] + dy
    return np.stack([x, y], axis=1).astype(np.float32), radius
