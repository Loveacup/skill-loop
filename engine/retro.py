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

HIGH_REVISION_THRESHOLD = 5
GREEN_TERMINAL_STATES = frozenset(
    {"ok", "done", "success", "succeeded", "supported", "pass", "passed", "green", "complete", "completed"}
)
FAILURE_TRACE_KEYS = (
    "failed",
    "failed_or_retried",
    "retries",
    "retry_count",
    "recoveries",
    "degraded",
    "fallback_count",
    "error_count",
)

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
    """Group production traces by (layer, root_cause/plugin) with per-bucket dedupe.

    Bucketing by layer plus root_cause (falling back to plugin) keeps unrelated
    classes apart so later pairing/aggregation stays linear instead of quadratic.
    """
    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    for rec in records:
        plugin = str(rec.get("plugin") or "").strip()
        rc = str(rec.get("root_cause") or plugin or "unclassified").strip()
        scope = str(rec.get("scope") or "INV").strip().upper()
        if scope not in ("INV", "DOM"):
            scope = "INV"
        layer = str(rec.get("layer") or scope or "INV").strip()
        key = (layer, rc)
        b = buckets.get(key)
        if b is None:
            b = {
                "root_cause": rc,
                "layer": layer,
                "plugin": plugin,
                "scope": scope,
                "category": str(rec.get("category") or "").strip().lower(),
                "occurrences": 0,
                "impact_score": 0.0,
                "surfaces": set(),
                "event_types": set(),
                "sample_ids": [],
                "candidate_guard": "",
                "non_mechanizable": bool(rec.get("non_mechanizable", False)),
                "_seen_ids": set(),
            }
            buckets[key] = b
        rid = str(rec.get("id") or "").strip()
        if rid and rid in b["_seen_ids"]:
            continue
        if rid:
            b["_seen_ids"].add(rid)
        sev = str(rec.get("severity") or "medium").strip().lower()
        weight = SEVERITY_WEIGHTS.get(sev, 2.0) * max(1, int(rec.get("repeats") or 1))
        b["occurrences"] += max(1, int(rec.get("repeats") or 1))
        b["impact_score"] += weight
        if not b["plugin"] and plugin:
            b["plugin"] = plugin
        if rec.get("surface"):
            b["surfaces"].add(str(rec["surface"]))
        if rec.get("event_type"):
            b["event_types"].add(str(rec["event_type"]))
        if rid and len(b["sample_ids"]) < 5 and rid not in b["sample_ids"]:
            b["sample_ids"].append(rid)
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
            "layer": b["layer"],
            "plugin": b["plugin"],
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


def _record_is_all_green(rec: dict[str, Any]) -> bool:
    status = rec.get("status", rec.get("state", rec.get("result", rec.get("outcome"))))
    if status is not None and str(status).strip().lower() not in GREEN_TERMINAL_STATES:
        return False
    for key in FAILURE_TRACE_KEYS:
        val = rec.get(key)
        if isinstance(val, bool):
            if val:
                return False
        elif isinstance(val, (int, float)):
            if val > 0:
                return False
        elif isinstance(val, (list, dict, tuple, set)) and len(val) > 0:
            return False
    return True


def check_source_completeness(
    records: list[dict[str, Any]],
    *,
    high_revision_threshold: int = HIGH_REVISION_THRESHOLD,
) -> dict[str, Any]:
    """Warn when source traces lack attempt/round fields or look too green at high revision."""
    missing_attempt: set[str] = set()
    missing_round: set[str] = set()
    suspects: list[dict[str, Any]] = []
    for idx, rec in enumerate(records, 1):
        rid = str(rec.get("id") or rec.get("run_id") or f"record#{idx}")
        if rec.get("attempt") is None:
            missing_attempt.add(rid)
        if rec.get("round") is None:
            missing_round.add(rid)
        rev_raw = rec.get("revision")
        if isinstance(rev_raw, bool):
            continue
        try:
            rev = int(rev_raw) if rev_raw is not None else None
        except (TypeError, ValueError):
            rev = None
        if rev is not None and rev >= high_revision_threshold and _record_is_all_green(rec):
            suspects.append({"id": rid, "revision": rev})

    warnings: list[str] = []
    missing_ids = sorted(missing_attempt | missing_round)
    if missing_ids:
        warnings.append(
            f"missing attempt/round metadata in {len(missing_ids)} record(s): suspected incomplete trace "
            f"(samples: {', '.join(missing_ids[:5])})"
        )
    if suspects:
        sample = ", ".join(f"{s['id']}(rev={s['revision']})" for s in suspects[:5])
        warnings.append(
            f"high revision with all-green terminal state in {len(suspects)} record(s): "
            f"suspected final-state overwrite ({sample})"
        )
    return {
        "total_records": len(records),
        "missing_attempt_count": len(missing_attempt),
        "missing_round_count": len(missing_round),
        "high_revision_green_suspects": suspects,
        "warnings": warnings,
    }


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
    parser.add_argument(
        "--check-source-completeness",
        action="store_true",
        help="Warn on missing attempt/round metadata or all-green high-revision traces",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    records = load_traces(Path(args.input))
    completeness = None
    if args.check_source_completeness:
        completeness = check_source_completeness(records)
        for warning in completeness["warnings"]:
            print(f"warning: {warning}", file=sys.stderr)
    clusters = cluster_root_causes(records, min_occurrences=args.min_occurrences)[: args.top]
    payload: dict[str, Any] = {
        "total_records": len(records),
        "cluster_count": len(clusters),
        "clusters": clusters,
    }
    if completeness is not None:
        payload["source_completeness"] = completeness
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
