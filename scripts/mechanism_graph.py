"""Build a keyboard-accessible SVG from the record's directed relationships."""

from __future__ import annotations

import json
import textwrap
from collections import defaultdict
from hashlib import sha256
from html import escape

from markupsafe import Markup


def _lines(text, width):
    return textwrap.wrap(str(text), width) or [""]


def graph_svg(graph: dict, instance: str = "graph") -> Markup:
    """Stack nodes in record order. Give every edge two ports and its own return lane."""
    nodes = {str(n["node_id"]): n for n in graph.get("nodes") or []}
    edges = graph.get("edges") or []
    if not nodes and not edges:
        return Markup('<p class="graph-empty">No graph nodes or edges recorded.</p>')

    # Ports occupy separate rows even for parallel arrows, returns and self-loops.
    outgoing = defaultdict(list)
    incoming = defaultdict(list)
    predicates = []
    for i, edge in enumerate(edges):
        predicates.append(_lines(edge.get("predicate") or "related to", 14))
        for end in ("subject", "object"):
            key = str(edge[end])
            nodes.setdefault(key, {"label": key, "node_type": "UNRESOLVED", "unresolved": True})
        outgoing[str(edge["subject"])].append(i)
        incoming[str(edge["object"])].append(i)

    uid = (
        "graph-"
        + sha256((str(instance) + json.dumps(graph, sort_keys=True, default=str)).encode()).hexdigest()[:16]
    )
    title = graph.get("title") or graph.get("graph_id") or "Relationship graph"
    # Put each predicate below its source box. The short stems are left of
    # the labels; the return lanes are right of both labels and boxes.
    box_x = 10
    box_w = max(140, 20 + 4 * max(map(len, outgoing.values()), default=0))
    box_end = box_x + box_w
    lane_start = box_end + 10
    departures = {}
    arrivals = {}
    node_groups = []
    y = 10
    for key, node in nodes.items():
        label = str(node.get("label") or key)
        kind = str(node.get("node_type") or "NODE")
        kinds, labels = _lines(kind, 18), _lines(label, 15)
        box_text_height = 16 + 13 * len(kinds) + 17 * len(labels)
        height = max(box_text_height, 12 + 10 * len(incoming[key]))
        for j, i in enumerate(incoming[key]):
            arrivals[i] = y + 10 + j * 10
        detail = f"{label} ({kind}); {key}"
        if node.get("grounding"):
            detail += "; " + str(node["grounding"])
        dash = ' stroke-dasharray="5 3"' if node.get("unresolved") else ""
        group = [
            f'<g class="graph-node" tabindex="0" role="group" aria-label="{escape(detail)}" '
            f'data-node-id="{escape(key)}"><title>{escape(detail)}</title>',
            f'<rect x="{box_x}" y="{y}" width="{box_w}" height="{height}" rx="6"{dash}/>',
        ]
        baseline = y + 15 + (height - box_text_height) // 2
        for line in kinds:
            group.append(f'<text class="node-type" x="{box_x + 8}" y="{baseline}">{escape(line)}</text>')
            baseline += 13
        for line in labels:
            group.append(f'<text x="{box_x + 8}" y="{baseline + 2}">{escape(line)}</text>')
            baseline += 17
        node_groups.extend([*group, "</g>"])
        bottom = y + height
        y = bottom
        count = len(outgoing[key])
        label_x = box_x + 15 + 4 * count
        for j, i in enumerate(outgoing[key]):
            lines = predicates[i]
            y += 16 * len(lines) + 8
            stem_x = box_x + 8 + 4 * (count - j - 1)
            departures[i] = (stem_x, bottom, y, label_x)
            lane_start = max(lane_start, label_x + 8 * max(map(len, lines)) + 10)
        y += 14

    width = lane_start + 5 * (len(edges) - 1) + 10 if edges else box_end + 10
    out = [
        '<figure class="mechanism-diagram">',
        "<figcaption>Arrows point from subject to object. "
        "Focus a predicate to highlight its arrow. "
        "References are in the evidence table below.</figcaption>",
        f'<input type="checkbox" id="{uid}-fit"><label for="{uid}-fit">Show full diagram</label>',
        '<div tabindex="0" role="region" aria-label="Scrollable relationship graph">',
        f'<svg xmlns="http://www.w3.org/2000/svg" class="mechanism-svg" role="group" '
        f'aria-labelledby="{uid}-title {uid}-desc" width="{width}" height="{y}" viewBox="0 0 {width} {y}">',
        f'<title id="{uid}-title">{escape(str(title))}</title>',
        f'<desc id="{uid}-desc">{len(nodes)} nodes and {len(edges)} directed relationships. '
        "The following table also lists relationships and evidence.</desc>",
        f'<defs><marker id="{uid}-arrow" markerWidth="9" markerHeight="8" refX="9" refY="4" '
        'orient="auto" markerUnits="userSpaceOnUse"><path d="M0,0 L9,4 L0,8 Z"/></marker></defs>',
        *node_groups,
    ]
    for i, edge in enumerate(edges):
        a, b = str(edge["subject"]), str(edge["object"])
        sx, sy, row, label_x = departures[i]
        end = arrivals[i]
        lane = lane_start + 5 * i
        path = f"M{sx},{sy} L{sx},{row} L{lane},{row} L{lane},{end} L{box_end},{end}"
        predicate = str(edge.get("predicate") or "related to")
        detail = f"{nodes[a].get('label') or a} — {predicate} → {nodes[b].get('label') or b}"
        refs = [
            str(e["reference"])
            for e in edge.get("evidence") or []
            if isinstance(e, dict) and e.get("reference")
        ]
        # Publication links live in the evidence table. Name them for assistive
        # technology without printing unclickable citations in a hover tooltip.
        accessible = detail
        if refs:
            accessible += "; Evidence: " + "; ".join(refs)
            detail += "; see the evidence table for references."
        lines = predicates[i]
        ly = row - 5 - 16 * (len(lines) - 1)
        out.extend(
            [
                '<g class="graph-edge" role="none" '
                f'data-subject="{escape(a)}" data-object="{escape(b)}"><title>{escape(detail)}</title>',
                f'<path d="{path}" marker-end="url(#{uid}-arrow)"/>',
                f'<text x="{label_x}" y="{ly}" tabindex="0" role="group" '
                f'aria-label="{escape(accessible)}">{escape(lines[0])}',
            ]
        )
        for j, line in enumerate(lines[1:], 1):
            out.append(f'<tspan x="{label_x}" y="{ly + 16 * j}">{escape(line)}</tspan>')
        out.append("</text></g>")
    return Markup("".join([*out, "</svg></div></figure>"]))
