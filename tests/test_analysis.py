import json
import re

import networkx as nx

from spotify_graph.analysis.loops import find_triangles
from spotify_graph.analysis.metrics import compute_metrics, pagerank
from spotify_graph.analysis.viewer import build_payload, render_html


def sample_graph() -> nx.DiGraph:
    g = nx.DiGraph()
    for node in "abcde":
        g.add_node(node, label=node.upper(), avatar_url=f"https://i.scdn.co/image/{node}")
    g.add_edges_from([("b", "a"), ("a", "b"), ("c", "a"), ("c", "b"), ("d", "a")])
    return g


def test_triangles_are_found_once():
    assert find_triangles(graph=sample_graph()) == [("A", "B", "C")]


def test_metrics():
    g = sample_graph()
    m = compute_metrics(g)
    assert m["summary"]["people"] == 5 and m["summary"]["follows"] == 5
    assert m["summary"]["mutual_pairs"] == 1 and m["summary"]["triangles"] == 1
    assert m["people"]["a"]["followers_in_graph"] == 3 and m["people"]["a"]["mutual"] == 1
    assert m["people"]["e"]["community"] == -1
    ranks = pagerank(g)
    assert abs(sum(ranks.values()) - 1) < 1e-6
    assert max(ranks, key=ranks.get) in {"a", "b"}


def test_viewer_merges_mutual_follows_and_keeps_pictures():
    payload = build_payload(sample_graph())
    assert len(payload["nodes"]) == 5
    assert sorted(e[2] for e in payload["edges"]) == [0, 0, 0, 1]
    assert all(n["avatar"].startswith("https://") for n in payload["nodes"])


def test_viewer_cannot_be_broken_by_hostile_names():
    g = nx.DiGraph()
    evil = '</script><script>alert(1)</script><img src=x onerror=alert(2)>'
    g.add_node("x", label=evil, avatar_url="javascript:alert(3)")
    g.add_node(evil, label="ok")
    g.add_edge("x", evil)
    html = render_html(build_payload(g), title="<b>t</b>")

    assert html.count("</script>") == 6                 # only the template's own tags
    assert "alert(1)" in html and "<script>alert(1)" not in html
    assert "javascript:alert(3)" not in html
    assert "<b>t</b>" not in html
    data = re.search(r'<script type="application/json" id="graph-data">(.*?)</script>', html, re.S).group(1)
    nodes = json.loads(data)["nodes"]
    assert nodes[0]["name"] == evil and nodes[0]["avatar"] is None
    assert nodes[1]["url"].startswith("https://open.spotify.com/user/%3C")
