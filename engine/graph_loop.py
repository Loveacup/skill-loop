#!/usr/bin/env python3
"""Machine-readable Causal Failure Graph + Loop topology helper for skill-loop."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

VALID_EDGE_TYPES = frozenset(
    {
        "depends_on",
        "guards",
        "invalidates_on_change",
        "feeds_back_to",
        "caused_by",
        "prevented_by",
        "verified_by",
        "supersedes_prose",
    }
)


def load_graph(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save_graph(path: Path, graph: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(graph, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".graph-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def validate_graph(graph: dict) -> list[str]:
    errors: list[str] = []
    nodes = graph.get("nodes")
    edges = graph.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        return ["graph must contain list fields 'nodes' and 'edges'"]

    node_ids: set[str] = set()
    for n in nodes:
        nid = n.get("id")
        if not isinstance(nid, str) or not nid:
            errors.append(f"node missing valid id: {n!r}")
            continue
        if nid in node_ids:
            errors.append(f"duplicate node id: {nid}")
        node_ids.add(nid)

    depends_adj: dict[str, list[str]] = {nid: [] for nid in node_ids}
    for idx, e in enumerate(edges):
        src = e.get("from")
        dst = e.get("to")
        etype = e.get("type")
        if src not in node_ids:
            errors.append(f"edge[{idx}] unknown 'from' node: {src!r}")
        if dst not in node_ids:
            errors.append(f"edge[{idx}] unknown 'to' node: {dst!r}")
        if etype not in VALID_EDGE_TYPES:
            errors.append(f"edge[{idx}] invalid type: {etype!r}")
        if etype == "depends_on" and src in node_ids and dst in node_ids:
            depends_adj[src].append(dst)

    # 3-color DFS cycle check on depends_on subgraph ONLY.
    # feeds_back_to (including meta self-loops) is explicitly allowed.
    color: dict[str, int] = {nid: 0 for nid in node_ids}

    def dfs(u: str, stack: list[str]) -> None:
        color[u] = 1
        stack.append(u)
        for v in depends_adj.get(u, []):
            if color[v] == 1:
                cycle_start = stack.index(v)
                cycle = " -> ".join(stack[cycle_start:] + [v])
                errors.append(f"depends_on cycle detected: {cycle}")
            elif color[v] == 0:
                dfs(v, stack)
        stack.pop()
        color[u] = 2

    for nid in sorted(node_ids):
        if color[nid] == 0:
            dfs(nid, [])

    return errors


def impact_set(graph: dict, changed_node_id: str) -> list[str]:
    """Return sorted coupled nodes needing targeted regression checks when changed_node_id edits."""
    node_ids = {n["id"] for n in graph.get("nodes", [])}
    if changed_node_id not in node_ids:
        raise KeyError(f"unknown node id: {changed_node_id}")

    adj: dict[str, set[str]] = {nid: set() for nid in node_ids}
    for e in graph.get("edges", []):
        src, dst, etype = e["from"], e["to"], e["type"]
        if etype == "depends_on":
            adj[dst].add(src)
        elif etype in ("invalidates_on_change", "guards", "prevented_by", "verified_by"):
            adj[src].add(dst)

    visited: set[str] = set()
    queue = list(adj.get(changed_node_id, set()))
    while queue:
        cur = queue.pop()
        if cur == changed_node_id or cur in visited:
            continue
        visited.add(cur)
        for nxt in adj.get(cur, set()):
            if nxt != changed_node_id and nxt not in visited:
                queue.append(nxt)
    return sorted(visited)


def causal_coverage(graph: dict) -> dict:
    """Audit whether every root_cause / failure_mode node is covered by a code guard and test."""
    nodes = graph.get("nodes", [])
    edges = graph.get("edges", [])
    root_causes = {n["id"] for n in nodes if n.get("kind") in ("root_cause", "failure_mode")}
    prevented: set[str] = set()
    verified: set[str] = set()
    superseded_prose: set[str] = set()

    for e in edges:
        src, dst, etype = e.get("from"), e.get("to"), e.get("type")
        if etype in ("prevented_by", "guards"):
            if dst in root_causes:
                prevented.add(dst)
            if src in root_causes:
                prevented.add(src)
        elif etype == "verified_by":
            if dst in root_causes:
                verified.add(dst)
            if src in root_causes:
                verified.add(src)
        elif etype == "supersedes_prose" and dst:
            superseded_prose.add(dst)

    uncovered = sorted(root_causes - prevented)
    unverified = sorted(root_causes - verified)
    return {
        "total_root_causes": len(root_causes),
        "prevented_count": len(prevented),
        "verified_count": len(verified),
        "uncovered_root_causes": uncovered,
        "unverified_root_causes": unverified,
        "superseded_prose_nodes": sorted(superseded_prose),
    }


def convergence_targets(graph: dict, completed_node_id: str) -> dict:
    """Derive upward convergence, downward back-prop, and regression targets from graph edges."""
    nodes_by_id = {n["id"]: n for n in graph.get("nodes", [])}
    if completed_node_id not in nodes_by_id:
        raise KeyError(f"unknown node id: {completed_node_id}")

    upward: set[str] = set()
    downward_backprop: set[str] = set()
    for e in graph.get("edges", []):
        if e["from"] == completed_node_id and e["type"] == "feeds_back_to":
            dst = e["to"]
            dst_kind = nodes_by_id[dst].get("kind")
            if dst_kind in ("meta", "guard"):
                upward.add(dst)
            else:
                downward_backprop.add(dst)

    regression = set(impact_set(graph, completed_node_id))
    return {
        "upward": sorted(upward),
        "downward_backprop": sorted(downward_backprop),
        "regression_checks": sorted(regression),
    }


def update_node_metrics(graph_path: Path, node_id: str, updates: dict) -> dict:
    graph = load_graph(graph_path)
    target = None
    for n in graph.get("nodes", []):
        if n.get("id") == node_id:
            target = n
            break
    if target is None:
        raise KeyError(f"unknown node id: {node_id}")

    for k, v in updates.items():
        if k == "metrics" and isinstance(v, dict):
            existing = target.get("metrics")
            merged = dict(existing) if isinstance(existing, dict) else {}
            merged.update(v)
            target["metrics"] = merged
        else:
            target[k] = v

    errors = validate_graph(graph)
    if errors:
        raise ValueError(f"invalid graph after update: {errors}")
    save_graph(graph_path, graph)
    return target


def _safe_mermaid_id(node_id: str) -> str:
    return node_id.replace(":", "_").replace("-", "_")


def render_mermaid(graph: dict) -> str:
    lines = ["flowchart LR"]
    for n in graph.get("nodes", []):
        mid = _safe_mermaid_id(n["id"])
        label = str(n.get("label", n["id"])).replace('"', "'")
        lines.append(f'    {mid}["{label}"]')
    for e in graph.get("edges", []):
        src = _safe_mermaid_id(e["from"])
        dst = _safe_mermaid_id(e["to"])
        etype = e["type"]
        if etype == "feeds_back_to":
            lines.append(f"    {src} -.->|{etype}| {dst}")
        else:
            lines.append(f"    {src} -->|{etype}| {dst}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_val = sub.add_parser("validate", help="Validate graph JSON")
    p_val.add_argument("path")
    p_cov = sub.add_parser("coverage", help="Show causal root-cause guard/test coverage")
    p_cov.add_argument("path")
    p_imp = sub.add_parser("impact", help="Compute impact set for a changed node")
    p_imp.add_argument("path")
    p_imp.add_argument("node_id")
    args = parser.parse_args(argv)

    graph = load_graph(Path(args.path))
    if args.cmd == "validate":
        errs = validate_graph(graph)
        if errs:
            for e in errs:
                print(f"ERROR: {e}", file=sys.stderr)
            return 2
        print(f"OK: {len(graph.get('nodes', []))} nodes, {len(graph.get('edges', []))} edges")
        return 0
    if args.cmd == "coverage":
        print(json.dumps(causal_coverage(graph), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "impact":
        print(json.dumps(impact_set(graph, args.node_id), ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
