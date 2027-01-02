"""Exercise SVG integrity and safety independently of the record corpus."""

import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from mechanism_graph import graph_svg

NS = {"s": "http://www.w3.org/2000/svg"}


def svg(graph, instance="one"):
    html = str(graph_svg(graph, instance))
    return ET.fromstring(html[html.index("<svg ") : html.index("</svg>") + 6])


def test_cycles_parallel_edges_isolated_and_unresolved_nodes_are_visible():
    graph = {
        "title": "Mechanism",
        "nodes": [
            {"node_id": "a", "label": "Source"},
            {"node_id": "b", "label": "Target"},
            {"node_id": "alone", "label": "Isolated"},
        ],
        "edges": [
            {"subject": "a", "object": "b", "predicate": "activates"},
            {"subject": "a", "object": "b", "predicate": "binds"},
            {"subject": "b", "object": "a", "predicate": "feedback"},
            {"subject": "b", "object": "b", "predicate": "self"},
            {"subject": "b", "object": "missing", "predicate": "causes"},
        ],
    }
    root = svg(graph)
    nodes = root.findall('.//s:g[@class="graph-node"]', NS)
    edges = root.findall('.//s:g[@class="graph-edge"]', NS)
    assert {n.attrib["data-node-id"] for n in nodes} == {"a", "b", "alone", "missing"}
    assert len(edges) == 5
    assert len({e.find("s:path", NS).attrib["d"] for e in edges}) == 5
    assert all(e.find("s:path", NS).attrib.get("marker-end") for e in edges)
    assert "UNRESOLVED" in "".join(root.itertext())
    assert graph["nodes"][-1]["node_id"] == "alone"  # source remains untouched


def test_labels_evidence_and_ids_are_escaped_and_keyboard_accessible():
    attack = '<script>alert("x")</script> & "quoted"'
    graph = {
        "title": attack,
        "nodes": [{"node_id": attack, "label": attack}],
        "edges": [
            {
                "subject": attack,
                "object": attack,
                "predicate": attack,
                "evidence": [{"reference": "PMID:123"}],
            }
        ],
    }
    root = svg(graph)
    assert root.find(".//s:script", NS) is None
    assert attack in "".join(root.itertext())
    edge = root.find('.//s:g[@class="graph-edge"]', NS)
    predicate = edge.find("s:text", NS)
    assert predicate.get("role") == "group"
    assert predicate.get("tabindex") == "0" and edge.get("tabindex") is None
    assert predicate.get("aria-label") == f"{attack} — {attack} → {attack}; Evidence: PMID:123"
    assert "evidence table" in edge.find("s:title", NS).text
    assert all(g.attrib["tabindex"] == "0" for g in root.findall('.//s:g[@class="graph-node"]', NS))
    assert root.attrib["aria-labelledby"]


def test_multiple_graphs_have_distinct_markers_and_deterministic_output():
    graph = {"nodes": [{"node_id": "a", "label": "A"}], "edges": []}
    one, two = svg(graph, "one"), svg(graph, "two")
    assert one.find(".//s:marker", NS).attrib["id"] != two.find(".//s:marker", NS).attrib["id"]
    assert str(graph_svg(graph, "one")) == str(graph_svg(graph, "one"))
    assert "<svg" not in str(graph_svg({}))


def test_newer_golgi_record_renders_diagram_alongside_evidence(tmp_path, monkeypatch):
    """PR1069's old base missed this graph-bearing page; render current input."""
    import render_pages
    import yaml

    record = render_pages.REPO_ROOT / "data/structures/membrane_organelle/golgi_associated_vesicle.yaml"
    document = yaml.safe_load(record.read_text())
    assert document["causal_graphs"]
    monkeypatch.setattr(render_pages, "load_records", lambda: [(record, document)])
    render_pages._render(tmp_path / "site", text_map_enabled=False)
    page = (tmp_path / "site/structures/membrane_organelle/golgi_associated_vesicle.html").read_text()
    assert page.count('class="mechanism-svg"') == len(document["causal_graphs"])
    assert 'aria-label="Graph evidence:' in page
    assert "<h2>Mechanism graphs</h2>" not in page
    assert "<th>Evidence</th>" in page
    assert document["causal_graphs"][0]["graph_kind"] in page
    assert "GO:0030660" in page


@pytest.mark.parametrize("case", ["self", "reverse", "same_column"])
def test_viewbox_contains_parallel_relationship_geometry(case):
    """PR1069/#3075: parallel paths and labels must remain within the viewport."""
    nodes = [{"node_id": node, "label": node.upper()} for node in "abc"]
    if case == "self":
        edges = [{"subject": "a", "object": "a", "predicate": f"self {i}"} for i in range(3)]
    elif case == "reverse":
        edges = [{"subject": "a", "object": "b", "predicate": "forward"}]
        edges += [{"subject": "b", "object": "a", "predicate": f"reverse {i}"} for i in range(12)]
    else:
        edges = [{"subject": "a", "object": node, "predicate": f"branch {node}"} for node in "bc"]
        edges += [{"subject": "b", "object": "c", "predicate": f"parallel {i}"} for i in range(12)]
    root = svg({"nodes": nodes, "edges": edges})
    left, top, width, height = map(float, root.attrib["viewBox"].split())
    right, bottom = left + width, top + height
    rendered_edges = root.findall('.//s:g[@class="graph-edge"]', NS)
    assert len(rendered_edges) == len(edges)
    for rendered in rendered_edges:
        coordinates = [
            float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", rendered.find("s:path", NS).attrib["d"])
        ]
        assert all(left <= x <= right for x in coordinates[::2])
        assert all(top <= y <= bottom for y in coordinates[1::2])
        label = rendered.find("s:text", NS)
        assert left <= float(label.attrib["x"]) <= right
        assert top <= float(label.attrib["y"]) - 16
        assert float(label.attrib["y"]) + 6 <= bottom
    assert [edge.find("s:text", NS).text for edge in rendered_edges] == [edge["predicate"] for edge in edges]


def boxes_overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def label_boxes(root):
    for edge in root.findall('.//s:g[@class="graph-edge"]', NS):
        label = edge.find("s:text", NS)
        for line in [label, *label.findall("s:tspan", NS)]:
            if not line.text:
                continue
            x, y = float(line.attrib["x"]), float(line.attrib["y"])
            width = 7 * len(line.text)
            if label.get("text-anchor") == "middle":
                x -= width / 2
            yield (x, y - 12, x + width, y + 3)


@pytest.mark.parametrize(
    "slug",
    [
        "appendage/bacterial_type_flagellum_basal_body_c_ring",
        "membrane_organelle/exoneme",
        "appendage/cilium",
    ],
)
def test_real_predicate_labels_clear_other_labels_and_nodes(slug):
    import yaml

    record = Path(__file__).resolve().parents[1] / "data/structures" / (slug + ".yaml")
    for graph in yaml.safe_load(record.read_bytes())["causal_graphs"]:
        root = svg(graph)
        labels = list(label_boxes(root))
        for i, label in enumerate(labels):
            assert not any(boxes_overlap(label, other) for other in labels[i + 1 :])
        for rect in root.findall('.//s:g[@class="graph-node"]/s:rect', NS):
            x, y, w, h = (float(rect.get(k)) for k in ("x", "y", "width", "height"))
            assert not any(boxes_overlap(label, (x, y, x + w, y + h)) for label in labels)


def test_opposite_edges_do_not_retrace_each_other():
    edges = [("start", "a"), ("start", "b"), ("a", "b"), ("b", "a")]
    graph = {
        "nodes": [{"node_id": n} for n in ("start", "a", "b")],
        "edges": [{"subject": a, "object": b, "predicate": "links"} for a, b in edges],
    }
    root = svg(graph)
    paths = [g.find("s:path", NS).get("d") for g in root.findall('.//s:g[@class="graph-edge"]', NS)]

    def points(path):
        coords = list(map(float, re.findall(r"-?\d+(?:\.\d+)?", path)))
        return list(zip(coords[::2], coords[1::2], strict=True))

    assert points(paths[-2]) != points(paths[-1])[::-1]


def test_focusable_children_belong_to_a_named_group():
    root = svg({"nodes": [{"node_id": "only"}]})
    assert root.get("role") == "group"
    ids = {el.get("id") for el in root}
    assert set(root.get("aria-labelledby").split()) <= ids


def test_null_evidence_and_scope_neutral_diagram():
    graph = {
        "nodes": [{"node_id": "a"}],
        "scope_status": "NONMECHANISTIC",
        "edges": [{"subject": "a", "object": "a", "predicate": "links", "evidence": None}],
    }
    html = str(graph_svg(graph))
    assert 'aria-label="Scrollable mechanism graph"' not in html
    assert svg(graph).find("s:title", NS).text == "Relationship graph"


def test_skip_edge_clears_intermediate_box():
    graph = {
        "nodes": [{"node_id": key} for key in "abc"],
        "edges": [
            {"subject": a, "object": b, "predicate": p}
            for a, b, p in [("a", "b", "one"), ("b", "c", "two"), ("a", "c", "skip")]
        ],
    }
    root = svg(graph)
    mid = root.find('.//s:g[@data-node-id="b"]/s:rect', NS)
    x, y, w, h = (float(mid.get(k)) for k in ("x", "y", "width", "height"))
    assert not boxes_overlap(list(label_boxes(root))[-1], (x, y, x + w, y + h))


def test_crowded_saga_routing_fits_phone_at_reading_size():
    import yaml

    source = Path(__file__).resolve().parents[1] / "data/structures/other/saga_complex.yaml"
    (graph,) = yaml.safe_load(source.read_bytes())["causal_graphs"]
    root = svg(graph)
    # 320px viewport, minus the page gutters and scroll-region border.
    assert float(root.get("width")) <= 280
    assert len(root.findall('.//s:g[@class="graph-edge"]', NS)) == len(graph["edges"])
