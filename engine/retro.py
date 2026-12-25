#!/usr/bin/env python3
"""Root-cause clustering from real production rework, rollback, and incident traces (JSONL).

Turns raw rework/rollback logs into ranked shared root causes and code-first remediation
targets instead of piling up reactive prose rules.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

SEVERITY_WEIGHTS: dict[str, float] = {
    "critical": 4.0,
    "high": 3.0,
    "medium": 2.0,
    "low": 1.0,
}

DEFAULT_MECHANISM_BY_CATEGORY: dict[str, str] = {
    "live_runtime_drift": "post_cutover_live_probe",
    "filesystem_contract": "pre_swap_same_volume_guard",
    "routing_or_cli_flag": "static_lint_with_remediation",
    "schema_or_type": "typed_validator_and_unit_test",
    "permission_or_isolation": "sandbox_or_acl_enforcement",
    "duplicate_state": "single_source_of_truth_and_gc",
}


def load_traces(path: Path, *, strict: bool = False) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            if strict:
                raise ValueError(f"trace line {lineno}: invalid JSON ({exc})") from exc
            print(f"warning: skipping malformed trace line {lineno}: {exc}", file=sys.stderr)
            continue
        if not isinstance(obj, dict):
            if strict:
                raise ValueError(f"trace line {lineno} must be a JSON object")
            print(f"warning: skipping non-object trace line {lineno}", file=sys.stderr)
            continue
        records.append(obj)
    return records


def recommend_remediation(cluster: dict[str, Any]) -> dict[str, str]:
    """Enforce code-first remediation; prose is permitted only if explicitly non-mechanizable."""
    if cluster.get("non_mechanizable"):
        return {
            "layer": "concise_entrypoint_prose",
            "action": "Keep a single concise judgment rule in the owning entrypoint (zero duplicates).",
        }
    category = str(cluster.get("category") or "").strip().lower()
    mechanism = DEFAULT_MECHANISM_BY_CATEGORY.get(category, "deterministic_lint_or_test")
    hint = str(cluster.get("candidate_guard") or "").strip()
    return {
        "layer": "executable_code",
        "mechanism": mechanism,
        "action": hint or f"Implement '{mechanism}' with remediation-injecting failure output and regression tests.",
    }


def cluster_root_causes(
    records: list[dict[str, Any]],
    *,
    min_occurrences: int = 1,
) -> list[dict[str, Any]]:
    """Group production traces by (root_cause, scope) and rank by frequency and severity."""
    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    for rec in records:
        rc = str(rec.get("root_cause") or "unclassified").strip()
        scope = str(rec.get("scope") or "INV").strip().upper()
        if scope not in ("INV", "DOM"):
            scope = "INV"
        sev = str(rec.get("severity") or "medium").strip().lower()
        weight = SEVERITY_WEIGHTS.get(sev, 2.0) * max(1, int(rec.get("repeats") or 1))
        key = (rc, scope)
        b = buckets.setdefault(
            key,
            {
                "root_cause": rc,
                "scope": scope,
                "category": str(rec.get("category") or "").strip().lower(),
                "occurrences": 0,
                "impact_score": 0.0,
                "surfaces": set(),
                "event_types": set(),
                "sample_ids": [],
                "candidate_guard": "",
                "non_mechanizable": bool(rec.get("non_mechanizable", False)),
            },
        )
        b["occurrences"] += max(1, int(rec.get("repeats") or 1))
        b["impact_score"] += weight
        if rec.get("surface"):
            b["surfaces"].add(str(rec["surface"]))
        if rec.get("event_type"):
            b["event_types"].add(str(rec["event_type"]))
        if rec.get("id") and len(b["sample_ids"]) < 5:
            b["sample_ids"].append(str(rec["id"]))
        if rec.get("candidate_guard") and not b["candidate_guard"]:
            b["candidate_guard"] = str(rec["candidate_guard"])
        if not rec.get("non_mechanizable", False):
            b["non_mechanizable"] = False

    ranked: list[dict[str, Any]] = []
    for b in buckets.values():
        if b["occurrences"] < min_occurrences:
            continue
        item = {
            "root_cause": b["root_cause"],
            "scope": b["scope"],
            "category": b["category"] or "general",
            "occurrences": b["occurrences"],
            "impact_score": round(b["impact_score"], 2),
            "surfaces": sorted(b["surfaces"]),
            "event_types": sorted(b["event_types"]),
            "sample_ids": b["sample_ids"],
            "candidate_guard": b["candidate_guard"],
            "non_mechanizable": b["non_mechanizable"],
        }
        item["remediation"] = recommend_remediation(item)
        ranked.append(item)

    ranked.sort(key=lambda x: (-x["impact_score"], -x["occurrences"], x["root_cause"]))
    return ranked


def to_causal_graph_patch(clusters: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert top root-cause clusters into causal graph nodes and edges for graph_loop."""
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    seen_nodes: set[str] = set()

    def _add_node(nid: str, label: str, kind: str, **extra: Any) -> None:
        if nid not in seen_nodes:
            seen_nodes.add(nid)
            node = {"id": nid, "label": label, "kind": kind}
            node.update(extra)
            nodes.append(node)

    for idx, cl in enumerate(clusters, 1):
        rc_slug = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in cl["root_cause"]).strip("_") or f"rc_{idx}"
        rc_id = f"rc:{rc_slug}"
        guard_id = f"guard:{rc_slug}"
        _add_node(rc_id, cl["root_cause"], "root_cause", scope=cl["scope"], occurrences=cl["occurrences"])
        _add_node(guard_id, cl["remediation"]["action"], "guard", layer=cl["remediation"]["layer"])
        edges.append({"from": guard_id, "to": rc_id, "type": "prevented_by", "reason": "Code-first guard preventing root cause."})
        for surf in cl["surfaces"]:
            s_id = f"surface:{surf}"
            _add_node(s_id, surf, "surface")
            edges.append({"from": s_id, "to": rc_id, "type": "caused_by", "reason": "Observed failure surface."})

    return {"nodes": nodes, "edges": edges}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Path to JSONL failure/rework traces")
    parser.add_argument("--min-occurrences", type=int, default=1)
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--emit-graph-patch", action="store_true", help="Include causal graph nodes/edges patch")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    records = load_traces(Path(args.input))
    clusters = cluster_root_causes(records, min_occurrences=args.min_occurrences)[: args.top]
    payload: dict[str, Any] = {
        "total_records": len(records),
        "cluster_count": len(clusters),
        "clusters": clusters,
    }
    if args.emit_graph_patch:
        payload["graph_patch"] = to_causal_graph_patch(clusters)

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"skill-loop retro: {len(records)} traces -> {len(clusters)} ranked root causes")
        for i, cl in enumerate(clusters, 1):
            print(f"  {i}. [{cl['scope']}] {cl['root_cause']} (n={cl['occurrences']}, impact={cl['impact_score']})")
            print(f"     surfaces: {', '.join(cl['surfaces']) or '-'}")
            print(f"     fix ({cl['remediation']['layer']}): {cl['remediation']['action']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
