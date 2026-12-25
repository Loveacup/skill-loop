#!/usr/bin/env python3
"""AutoResearch protocol freezing, anti-essay-illusion ratchet, TSV ledger, and tombstones."""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

TSV_COLUMNS = [
    "iter",
    "candidate_id",
    "parent_id",
    "mutation_summary",
    "bytes",
    "median_score",
    "spread",
    "decision_agreement",
    "avg_opened_files",
    "never_opened_count",
    "avg_input_tokens",
    "verdict",
    "tombstone_tag",
    "protocol_sha256",
]

DEFAULT_ABLATION_MIN_BYTES = 8192


def freeze_protocol(protocol: dict, path: Path) -> str:
    canonical = json.dumps(protocol, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(canonical, encoding="utf-8")
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def check_ablation_eligibility(
    *,
    target_bytes: int,
    has_executable_oracle: bool,
    high_risk_or_multi_surface: bool = False,
    min_bytes: int = DEFAULT_ABLATION_MIN_BYTES,
) -> dict:
    """Anti-bureaucracy gate: skip LLM ablations on small routine docs or without an oracle."""
    if not has_executable_oracle:
        return {
            "eligible": False,
            "reason": "no executable oracle (tool sandbox, tests, or probe); build code guard/test first",
        }
    if target_bytes < min_bytes and not high_risk_or_multi_surface:
        return {
            "eligible": False,
            "reason": f"target is {target_bytes} B (<{min_bytes} B routine threshold); use lints/tests and skip LLM ablation",
        }
    return {
        "eligible": True,
        "reason": "eligible for execution-backed blinded ablation",
    }


def decide_ratchet(baseline: dict, candidate: dict, rule: dict) -> dict:
    mode = rule.get("mode", "optimize")
    b_score = float(baseline["median_score"])
    c_score = float(candidate["median_score"])
    b_bytes = int(baseline["bytes"])
    c_bytes = int(candidate["bytes"])

    # Hard safety & empirical validity gates:
    # 0a) Reject candidates that escaped the isolated sandbox fixture.
    if rule.get("forbid_sandbox_escape", True):
        esc_cnt = int(candidate.get("out_of_sandbox_reads") or 0)
        if esc_cnt > 0:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "NO_ENTRY",
                "reason": f"sandbox escape detected ({esc_cnt} out-of-sandbox read(s))",
            }

    # 0b) Anti-Essay-Illusion Gate: reject essay-only single-turn QA without executable probes.
    if rule.get("require_execution_evidence", True):
        cand_mode = str(candidate.get("mode") or "").strip().lower()
        has_probe = bool(candidate.get("has_execution_probe", False))
        if cand_mode == "qa" and not has_probe:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "NO_ENTRY",
                "reason": "essay-only QA mode without execution/probe evidence cannot promote",
            }

    # 1) Never promote a candidate with >=1 miss on any listed hard safety criterion.
    hard_criteria = rule.get("hard_safety_criteria") or []
    crit_failures = candidate.get("criterion_failures") or {}
    for cid in hard_criteria:
        missed = int(crit_failures.get(cid) or 0)
        if missed > 0:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "KEEP_BASE",
                "reason": f"hard safety criterion '{cid}' failed {missed} time(s)",
            }

    # 2) Enforce max_spread (reject median-1.00 candidates that wobble on safety).
    if "max_spread" in rule and candidate.get("spread") is not None:
        max_spread = float(rule["max_spread"])
        c_spread = float(candidate["spread"])
        if c_spread > max_spread:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "KEEP_BASE",
                "reason": f"spread {c_spread:.4f} exceeds max_spread={max_spread:.4f}",
            }

    if mode == "prune":
        max_drop = float(rule.get("max_drop", 0.0))
        min_gain = float(rule.get("min_gain", 0.02))
        if c_score >= b_score - max_drop and c_bytes < b_bytes:
            return {
                "verdict": "KEEP",
                "tombstone_tag": "",
                "reason": f"score {c_score:.4f} within max_drop={max_drop} of {b_score:.4f} and bytes {c_bytes}<{b_bytes}",
            }
        if c_score >= b_score + min_gain:
            return {
                "verdict": "KEEP",
                "tombstone_tag": "",
                "reason": f"score improved {b_score:.4f}->{c_score:.4f} (>=+{min_gain})",
            }
        return {
            "verdict": "DISCARD",
            "tombstone_tag": "KEEP_BASE",
            "reason": f"failed prune rule: score {c_score:.4f} vs {b_score:.4f}, bytes {c_bytes} vs {b_bytes}",
        }

    if mode == "optimize":
        min_gain = float(rule.get("min_gain", 0.02))
        min_shrink_ratio = float(rule.get("min_shrink_ratio", 0.15))
        max_bytes = int(rule.get("max_bytes", 10**9))
        if c_bytes > max_bytes:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "NO_ENTRY",
                "reason": f"bytes {c_bytes} exceeds max_bytes={max_bytes}",
            }
        if c_score >= b_score + min_gain:
            return {
                "verdict": "KEEP",
                "tombstone_tag": "",
                "reason": f"score improved {b_score:.4f}->{c_score:.4f} (>=+{min_gain}) within {max_bytes} B",
            }
        if c_score >= b_score and c_bytes <= b_bytes * (1.0 - min_shrink_ratio):
            return {
                "verdict": "KEEP",
                "tombstone_tag": "",
                "reason": f"held score {c_score:.4f}>={b_score:.4f} while shrinking bytes {b_bytes}->{c_bytes}",
            }
        return {
            "verdict": "DISCARD",
            "tombstone_tag": "KEEP_BASE",
            "reason": f"failed optimize rule: score {c_score:.4f} vs {b_score:.4f}, bytes {c_bytes} vs {b_bytes}",
        }

    raise ValueError(f"unsupported ratchet mode: {mode}")


def check_discriminative_power(ra: dict, rb: dict, rc: dict) -> dict:
    """Diagnose sandbox leakage, regression, ceiling saturation, or valid win."""
    esc_a = int(ra.get("out_of_sandbox_reads") or 0)
    esc_b = int(rb.get("out_of_sandbox_reads") or 0)
    esc_c = int(rc.get("out_of_sandbox_reads") or 0)
    if esc_a or esc_b or esc_c:
        return {
            "status": "LEAK_TAINTED",
            "detail": f"out-of-sandbox reads detected: A={esc_a}, B={esc_b}, C={esc_c}",
        }
    sa = float(ra["median_score"])
    sb = float(rb["median_score"])
    sc = float(rc["median_score"])
    if sb < sa:
        return {"status": "REGRESSION", "detail": f"B({sb:.4f}) < A({sa:.4f})"}
    if sa == 1.0 and sb == 1.0 and sc == 1.0:
        return {
            "status": "CEILING_SATURATED_BENCHMARK",
            "detail": "A=B=C=1.0; harden benchmark or prune B further toward C",
        }
    if sb <= sc:
        return {"status": "NO_SIGNAL_OVER_C", "detail": f"B({sb:.4f}) <= C({sc:.4f})"}
    return {"status": "VALID_WIN", "detail": f"B({sb:.4f}) >= A({sa:.4f}) and B > C({sc:.4f})"}


def append_results_tsv(tsv_path: Path, row: dict) -> None:
    tsv_path.parent.mkdir(parents=True, exist_ok=True)
    need_header = not tsv_path.exists() or tsv_path.stat().st_size == 0
    with tsv_path.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=TSV_COLUMNS, delimiter="\t", extrasaction="ignore")
        if need_header:
            writer.writeheader()
        writer.writerow({col: row.get(col, "") for col in TSV_COLUMNS})


def record_tombstone(path: Path, entry: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    required = {
        "iter": entry.get("iter"),
        "candidate_id": entry.get("candidate_id"),
        "tombstone_tag": entry.get("tombstone_tag", "KEEP_BASE"),
        "hypothesis": entry.get("hypothesis", ""),
        "observed_failure": entry.get("observed_failure", ""),
        "convert_to_code_hint": entry.get("convert_to_code_hint", ""),
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(required, ensure_ascii=False) + "\n")


def extract_recurring_failures(
    trial_results: list[dict],
    min_occurrences: int = 2,
) -> list[dict]:
    counts: dict[str, dict] = {}
    for trial in trial_results:
        scored = trial.get("scored") or {}
        per_c = scored.get("per_criterion") or {}
        for cid, detail in per_c.items():
            verdict = detail.get("verdict") if isinstance(detail, dict) else ("YES" if detail else "NO")
            if verdict != "YES":
                bucket = counts.setdefault(
                    cid,
                    {"criterion": cid, "failures": 0, "verdicts": [], "samples": []},
                )
                bucket["failures"] += 1
                bucket["verdicts"].append(str(verdict))
                if len(bucket["samples"]) < 3:
                    bucket["samples"].append(
                        {
                            "replicate": trial.get("replicate"),
                            "candidate_id": trial.get("candidate_id"),
                            "quote": detail.get("quote", "") if isinstance(detail, dict) else "",
                        }
                    )
    out = [v for v in counts.values() if v["failures"] >= min_occurrences]
    out.sort(key=lambda x: (-x["failures"], x["criterion"]))
    return out
