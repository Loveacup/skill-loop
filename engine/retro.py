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

ENFORCER_TYPES = frozenset({"architecture", "type", "lint_ci", "test", "prose_only"})
PROSE_ONLY_UPGRADE_THRESHOLD = 2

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
    if status is None or str(status).strip().lower() not in GREEN_TERMINAL_STATES:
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


def _history_entry_is_failure(entry: Any) -> bool:
    if isinstance(entry, bool):
        return entry
    if isinstance(entry, dict):
        for key in ("failed", "failure", "is_failure"):
            if key in entry:
                return bool(entry.get(key))
        status = str(entry.get("status") or entry.get("outcome") or entry.get("result") or "").strip().lower()
        if status in GREEN_TERMINAL_STATES:
            return False
        return True
    return True


def _count_failure_history(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return max(0, int(value))
    if isinstance(value, dict):
        for key in ("failures", "failure_count", "incident_count", "occurrences", "count"):
            if key in value:
                return _count_failure_history(value.get(key))
        return sum(1 for item in value.values() if _history_entry_is_failure(item))
    if isinstance(value, (list, tuple, set, frozenset)):
        return sum(1 for item in value if _history_entry_is_failure(item))
    return 0


def _external_history_count(failure_history: Any, rule_id: str, index: int) -> int | None:
    if failure_history is None:
        return None
    if isinstance(failure_history, dict):
        for key in (rule_id, str(index)):
            if key in failure_history:
                return _count_failure_history(failure_history[key])
        return None
    if isinstance(failure_history, (list, tuple)):
        matched = False
        count = 0
        seen_event_ids: set[str] = set()
        for event in failure_history:
            if isinstance(event, dict):
                ids = {
                    str(event.get(k))
                    for k in ("rule_id", "rule", "name", "id", "root_cause")
                    if event.get(k) is not None
                }
                if rule_id in ids:
                    matched = True
                    # Stable event ID deduplication prevents replaying the same
                    # trace record from inflating the failure count.
                    stable = None
                    for id_key in ("event_id", "trace_id", "record_id", "id"):
                        val = event.get(id_key)
                        if val is not None and str(val).strip():
                            stable = f"{id_key}:{val}"
                            break
                    if stable is not None:
                        if stable in seen_event_ids:
                            continue
                        seen_event_ids.add(stable)
                    if _history_entry_is_failure(event):
                        count += 1
            elif str(event) == rule_id:
                matched = True
                count += 1
        return count if matched else None
    return None


def _rule_identifier(rule: dict[str, Any], index: int) -> str:
    for key in ("id", "rule_id", "name", "rule", "root_cause"):
        val = rule.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return f"rule_{index}"


def _rule_enforcer(rule: dict[str, Any]) -> str:
    for key in ("enforcer", "enforcer_type", "enforcement", "kind", "layer"):
        if key in rule and rule.get(key) is not None:
            val = str(rule.get(key)).strip().lower().replace("-", "_")
            if val:
                return val
    return ""


NEGATIVE_ELIMINATION_STATES = frozenset(
    {
        "false",
        "no",
        "none",
        "not_eliminated",
        "architecture_not_eliminated",
        "uneliminated",
        "pending",
        "partial",
    }
)
POSITIVE_ELIMINATION_STATES = frozenset(
    {
        "true",
        "yes",
        "architecture_eliminated",
        "root_cause_eliminated",
        "root_cause_eliminated_by_architecture",
        "eliminated_by_architecture",
        "architecture_elimination",
        "eliminated",
    }
)
_ELIMINATION_BOOL_KEYS = (
    "architecture_eliminated",
    "root_cause_eliminated",
    "root_cause_eliminated_by_architecture",
    "eliminated_by_architecture",
    "eliminated",
)
_ELIMINATION_STATUS_KEYS = (
    "eliminated_by",
    "elimination",
    "elimination_layer",
    "status",
    "root_cause_status",
    "architecture_status",
    "architecture_elimination_status",
)


def _elimination_state_is_negative(value: Any) -> bool:
    if isinstance(value, bool):
        return value is False
    if value is None:
        return False
    val = str(value).strip().lower()
    if val in NEGATIVE_ELIMINATION_STATES:
        return True
    return (
        "not_eliminated" in val
        or "uneliminated" in val
        or val.startswith("not_")
        or "pending" in val
        or "partial" in val
    )


def _is_architecture_eliminated(rule: dict[str, Any]) -> bool:
    if not isinstance(rule, dict):
        return False
    # Negative elimination declarations always veto positive prose/substrings.
    for key in _ELIMINATION_BOOL_KEYS:
        if key in rule and _elimination_state_is_negative(rule.get(key)):
            return False
    for key in _ELIMINATION_STATUS_KEYS + (
        "category",
        "root_cause_category",
        "elimination_state",
        "eliminated_status",
    ):
        if key in rule and _elimination_state_is_negative(rule.get(key)):
            return False
    remediation = rule.get("remediation")
    if isinstance(remediation, dict):
        for key in ("layer", "status", "elimination", "eliminated"):
            if key in remediation and _elimination_state_is_negative(remediation.get(key)):
                return False

    for key in _ELIMINATION_BOOL_KEYS:
        val = rule.get(key)
        if val is True:
            return True
        if isinstance(val, str) and val.strip().lower() in POSITIVE_ELIMINATION_STATES:
            return True
    for key in _ELIMINATION_STATUS_KEYS:
        val = str(rule.get(key) or "").strip().lower()
        if val in POSITIVE_ELIMINATION_STATES:
            return True
        if "architect" in val and ("eliminat" in val or "root_cause" in val or val == "architecture"):
            return True
    category = str(rule.get("category") or rule.get("root_cause_category") or "").strip().lower()
    if category in {"architecture", "architectural", "architecture_elimination", "architecture_eliminated"}:
        return True
    if isinstance(remediation, dict):
        layer = str(remediation.get("layer") or "").strip().lower()
        if layer in {"architecture", "architectural"}:
            return True
    return False


def _inline_failure_count(rule: dict[str, Any]) -> int:
    for key in (
        "failure_count",
        "failures",
        "incident_count",
        "occurrences",
        "count",
        "failure_history",
        "history",
    ):
        if key in rule:
            return _count_failure_history(rule.get(key))
    return 0


def audit_rule_enforcers(
    rules: Any,
    failure_history: Any = None,
    *,
    min_prose_failures: int = PROSE_ONLY_UPGRADE_THRESHOLD,
) -> dict[str, Any]:
    """Audit rule enforcers against failure history.

    Enforcer classes: architecture, type, lint_ci, test, prose_only.
    - prose_only with failure_count >= 2 -> UPGRADE_REQUIRED.
    - Root cause eliminated by architecture -> RETIRE_CANDIDATE.
    - Code-backed enforcers -> ENFORCED; prose_only below threshold -> OBSERVE.
    """
    threshold = (
        min_prose_failures
        if type(min_prose_failures) is int and min_prose_failures >= 1
        else PROSE_ONLY_UPGRADE_THRESHOLD
    )
    raw_rules: list[Any]
    if isinstance(rules, dict):
        raw_rules = []
        for key, value in rules.items():
            if isinstance(value, dict):
                entry = dict(value)
                entry.setdefault("id", str(key))
                raw_rules.append(entry)
            else:
                raw_rules.append({"id": str(key), "enforcer": value})
    elif isinstance(rules, (list, tuple)):
        raw_rules = list(rules)
    elif isinstance(rules, str):
        raw_rules = [{"id": rules, "enforcer": rules}]
    else:
        raw_rules = []

    # Deduplicate rules by stable rule ID while accumulating their inline
    # failure counts (external history is counted once per stable ID).
    merged_rules: list[dict[str, Any]] = []
    inline_totals: dict[str, int] = {}
    seen_indices: dict[str, int] = {}
    for index, raw_rule in enumerate(raw_rules):
        if isinstance(raw_rule, str):
            rule: dict[str, Any] = {"id": raw_rule, "enforcer": raw_rule}
        elif isinstance(raw_rule, dict):
            rule = dict(raw_rule)
        else:
            continue
        rid = _rule_identifier(rule, index)
        inline_totals[rid] = inline_totals.get(rid, 0) + _inline_failure_count(rule)
        if rid in seen_indices:
            existing = merged_rules[seen_indices[rid]]
            if not _rule_enforcer(existing) and _rule_enforcer(rule):
                existing["enforcer"] = _rule_enforcer(rule)
            # Preserve negative elimination priority across duplicates.
            if not _is_architecture_eliminated(rule):
                existing["architecture_eliminated"] = False
            continue
        rule["_stable_index"] = len(merged_rules)
        seen_indices[rid] = len(merged_rules)
        merged_rules.append(rule)

    output: list[dict[str, Any]] = []
    for rule in merged_rules:
        index = int(rule.pop("_stable_index", 0))
        rid = _rule_identifier(rule, index)
        enforcer = _rule_enforcer(rule)
        external_count = _external_history_count(failure_history, rid, index)
        failure_count = (
            external_count
            if external_count is not None
            else inline_totals.get(rid, _inline_failure_count(rule))
        )
        if _is_architecture_eliminated(rule):
            verdict = "RETIRE_CANDIDATE"
            reason = "root cause eliminated by architecture; retire the rule/guard"
        elif enforcer == "prose_only" and failure_count >= threshold:
            verdict = "UPGRADE_REQUIRED"
            reason = (
                f"prose_only enforcer recurred {failure_count} time(s) (>= {threshold}); "
                "upgrade to architecture/type/lint_ci/test enforcement"
            )
        elif enforcer == "prose_only":
            verdict = "OBSERVE"
            reason = f"prose_only enforcer has {failure_count} failure(s) (< {threshold}); observe"
        elif enforcer in ENFORCER_TYPES:
            verdict = "ENFORCED"
            reason = f"{enforcer} enforcer with {failure_count} failure(s)"
        else:
            verdict = "INVALID_ENFORCER"
            reason = (
                f"unknown enforcer {enforcer!r}; expected one of {sorted(ENFORCER_TYPES)}"
            )
        output.append(
            {
                "id": rid,
                "enforcer": enforcer,
                "failure_count": failure_count,
                "verdict": verdict,
                "reason": reason,
            }
        )

    upgrade_required = [item["id"] for item in output if item["verdict"] == "UPGRADE_REQUIRED"]
    retire_candidates = [item["id"] for item in output if item["verdict"] == "RETIRE_CANDIDATE"]
    enforced = [item["id"] for item in output if item["verdict"] == "ENFORCED"]
    invalid = [item["id"] for item in output if item["verdict"] == "INVALID_ENFORCER"]
    verdict_counts: dict[str, int] = {}
    for item in output:
        verdict_counts[item["verdict"]] = verdict_counts.get(item["verdict"], 0) + 1
    return {
        "total_rules": len(output),
        "upgrade_required": upgrade_required,
        "retire_candidates": retire_candidates,
        "enforced": enforced,
        "invalid": invalid,
        "verdict_counts": verdict_counts,
        "action_required": bool(upgrade_required or retire_candidates or invalid),
        "results": output,
    }


def extract_rule_enforcer_inputs(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Derive rule enforcer audit inputs from traces that carry rule/enforcer metadata."""
    buckets: dict[str, dict[str, Any]] = {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        enforcer = _rule_enforcer(rec)
        if enforcer not in ENFORCER_TYPES:
            continue
        rid = ""
        for key in ("rule_id", "rule", "name", "id", "root_cause"):
            val = rec.get(key)
            if val is not None and str(val).strip():
                rid = str(val).strip()
                break
        if not rid:
            continue
        bucket = buckets.get(rid)
        if bucket is None:
            bucket = {
                "id": rid,
                "enforcer": enforcer,
                "failure_count": 0,
            }
            buckets[rid] = bucket
        if not _record_is_all_green(rec):
            repeats = rec.get("repeats")
            try:
                weight = max(1, int(repeats)) if repeats is not None else 1
            except (TypeError, ValueError):
                weight = 1
            bucket["failure_count"] += weight
        decl_keys = (
            _ELIMINATION_BOOL_KEYS
            + _ELIMINATION_STATUS_KEYS
            + ("category", "root_cause_category", "remediation")
        )
        if any(k in rec for k in decl_keys):
            if _is_architecture_eliminated(rec):
                if not bucket.get("_negative_elim"):
                    bucket["architecture_eliminated"] = True
            elif any(k in rec for k in _ELIMINATION_BOOL_KEYS + _ELIMINATION_STATUS_KEYS):
                bucket["_negative_elim"] = True
                bucket["architecture_eliminated"] = False
    out: list[dict[str, Any]] = []
    for key in sorted(buckets):
        bucket = buckets[key]
        bucket.pop("_negative_elim", None)
        out.append(bucket)
    return out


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
    parser.add_argument(
        "--rules",
        help="Path to JSON rules list/dict for rule-enforcer auditing",
    )
    parser.add_argument(
        "--audit-enforcers",
        action="store_true",
        help="Audit architecture/type/lint_ci/test/prose_only enforcers against failure history",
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
    audit_result = None
    auto_rules = extract_rule_enforcer_inputs(records)
    if args.rules:
        rules_data = json.loads(Path(args.rules).read_text(encoding="utf-8"))
        audit_result = audit_rule_enforcers(rules_data, failure_history=records)
    elif args.audit_enforcers or auto_rules:
        audit_result = audit_rule_enforcers(auto_rules, failure_history=records)
    payload: dict[str, Any] = {
        "total_records": len(records),
        "cluster_count": len(clusters),
        "clusters": clusters,
    }
    if audit_result is not None:
        payload["rule_enforcer_audit"] = audit_result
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
        if audit_result is not None:
            print(
                "  rule enforcers: "
                f"upgrade_required={len(audit_result['upgrade_required'])}, "
                f"retire_candidates={len(audit_result['retire_candidates'])}, "
                f"enforced={len(audit_result['enforced'])}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
