"""Self-contained interactive HTML view of the follow graph."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import networkx as nx

from spotify_graph.analysis.metrics import compute_metrics
from spotify_graph.ids import profile_url

TEMPLATE_PATH = Path(__file__).with_name("viewer_template.html")
DATA_PLACEHOLDER = "__GRAPH_DATA__"
TITLE_PLACEHOLDER = "__TITLE__"


def _https(value: Any) -> Optional[str]:
    text = str(value).strip() if value else ""
    return text if text.lower().startswith("https://") else None


def build_payload(
    graph: nx.DiGraph,
    *,
    base_url: str = "https://open.spotify.com",
    metrics: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    metrics = metrics or compute_metrics(graph)
    people = metrics["people"]

    by_rank = sorted(graph, key=lambda node: -people[node]["pagerank"])
    rank_position = {node: position + 1 for position, node in enumerate(by_rank)}

    index = {node: i for i, node in enumerate(graph)}
    nodes = []
    for node, i in index.items():
        attrs = graph.nodes[node]
        stats = people[node]
        nodes.append(
            {
                "id": str(node),
                "name": str(attrs.get("label") or node),
                "avatar": _https(attrs.get("avatar_url")),
                "url": profile_url(base_url, str(node)),
                "followers": attrs.get("followers"),
                "following": attrs.get("following"),
                "private": bool(attrs.get("is_private")),
                "listRead": bool(attrs.get("followers_fetched")),
                "tooLarge": bool(attrs.get("followers_oversized")),
                "followingRead": bool(attrs.get("following_fetched")),
                "in": stats["followers_in_graph"],
                "out": stats["following_in_graph"],
                "mutual": stats["mutual"],
                "triangles": stats["triangles"],
                "rank": rank_position[node],
                "group": stats["community"],
                "bot": bool(attrs.get("bot")),
                "botWhy": str(attrs.get("bot_reason") or ""),
            }
        )

    # A mutual follow is sent once and drawn as a single two-way link.
    edges = []
    for source, target in graph.edges():
        if graph.has_edge(target, source):
            if index[source] < index[target]:
                edges.append([index[source], index[target], 1])
        else:
            edges.append([index[source], index[target], 0])

    return {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "summary": metrics["summary"],
        "nodes": nodes,
        "edges": edges,
    }


def _json_for_html(payload: Any) -> str:
    """JSON that cannot break out of a <script> element.

    Names and IDs come from other people's profiles, so they are treated as
    hostile: every character that could close the tag is escaped.
    """
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return (
        text.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def render_html(payload: Dict[str, Any], *, title: str = "Spotify follow network") -> str:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    safe_title = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return template.replace(TITLE_PLACEHOLDER, safe_title).replace(DATA_PLACEHOLDER, _json_for_html(payload))


def write_viewer(graph: nx.DiGraph, path: Path, *, base_url: str = "https://open.spotify.com", title: str = "Spotify follow network") -> Dict[str, Any]:
    payload = build_payload(graph, base_url=base_url)
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html(payload, title=title), encoding="utf-8")
    return payload


__all__ = ["build_payload", "render_html", "write_viewer"]
