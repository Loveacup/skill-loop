#!/usr/bin/env python3
"""AutoResearch protocol freezing, anti-essay-illusion ratchet, TSV ledger, and tombstones."""
from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path

VALID_EXEC_MODES = frozenset({"sandbox", "exec", "repo", "tool"})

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


def _parse_finite(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _strict_nonneg_int(value: object) -> bool:
    return type(value) is int and value >= 0


def _strict_positive_int(value: object) -> bool:
    return type(value) is int and value >= 1


def _strict_rate(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float):
        return math.isfinite(value) and 0.0 <= value <= 1.0
    return 0 <= value <= 1


def _ratchet_limit_override(candidate: dict, rule: dict) -> dict | None:
    if "max_losses" in rule and candidate["paired_losses"] > rule["max_losses"]:
        return {
            "verdict": "DISCARD",
            "tombstone_tag": "KEEP_BASE",
            "reason": "paired_losses exceeds max_losses (strict non-negative int gate)",
        }
    if (
        rule.get("require_contrary_case") is True
        and candidate["contrary_cases_passed"] < candidate["contrary_cases_total"]
    ):
        return {
            "verdict": "DISCARD",
            "tombstone_tag": "KEEP_BASE",
            "reason": (
                "contrary_cases_passed < contrary_cases_total "
                "(legitimate-exception over-blocking)"
            ),
        }
    return None


def decide_ratchet(baseline: dict, candidate: dict, rule: dict) -> dict:
    # Fail-closed validation for optional loss and contrary-case gates.
    if "max_losses" in rule:
        max_losses = rule.get("max_losses")
        paired_losses = candidate.get("paired_losses")
        if not _strict_nonneg_int(max_losses) or not _strict_nonneg_int(paired_losses):
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "NO_ENTRY",
                "reason": (
                    "invalid max_losses/paired_losses "
                    f"(max_losses_type={type(max_losses).__name__}, "
                    f"paired_losses_type={type(paired_losses).__name__}; "
                    "strict non-negative ints required)"
                ),
            }
    if rule.get("require_contrary_case") is True:
        total = candidate.get("contrary_cases_total")
        passed = candidate.get("contrary_cases_passed")
        if not _strict_positive_int(total):
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "NO_ENTRY",
                "reason": (
                    "invalid contrary_cases_total "
                    f"(type={type(total).__name__}; strict int >=1 required)"
                ),
            }
        if type(passed) is not int or passed < 0 or passed > total:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "NO_ENTRY",
                "reason": (
                    "invalid contrary_cases_passed "
                    f"(type={type(passed).__name__}; strict int in 0..total required)"
                ),
            }

    mode = rule.get("mode", "optimize")
    b_score = _parse_finite(baseline.get("median_score"))
    c_score = _parse_finite(candidate.get("median_score"))
    if b_score is None or c_score is None:
        return {
            "verdict": "DISCARD",
            "tombstone_tag": "NO_ENTRY",
            "reason": "non-finite median_score rejected (NaN/Inf)",
        }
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

    # 0b) Anti-Essay-Illusion Gate: strict execution mode allowlist + probe flag.
    if rule.get("require_execution_evidence", True):
        cand_mode = str(candidate.get("mode") or "").strip().lower()
        raw_probe = candidate.get("has_execution_probe")
        has_probe = raw_probe is True
        if cand_mode not in VALID_EXEC_MODES or not has_probe:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "NO_ENTRY",
                "reason": f"essay-only/invalid mode '{cand_mode}' lacks execution evidence (allowed={sorted(VALID_EXEC_MODES)}, has_execution_probe={raw_probe!r})",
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

    # 2) Enforce max_spread (fail closed when enabled but spread is missing or non-finite).
    if "max_spread" in rule:
        max_spread = _parse_finite(rule.get("max_spread"))
        c_spread = _parse_finite(candidate.get("spread"))
        if max_spread is None or c_spread is None:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "NO_ENTRY",
                "reason": "missing or non-finite spread or max_spread rejected (NO_ENTRY)",
            }
        if c_spread > max_spread:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "KEEP_BASE",
                "reason": f"spread {c_spread:.4f} exceeds max_spread={max_spread:.4f}",
            }

    if mode == "prune":
        max_drop = _parse_finite(rule.get("max_drop", 0.0))
        min_gain = _parse_finite(rule.get("min_gain", 0.02))
        if max_drop is None or min_gain is None:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "NO_ENTRY",
                "reason": "non-finite prune threshold rejected (NaN/Inf)",
            }
        override = _ratchet_limit_override(candidate, rule)
        if override is not None:
            return override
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
        min_gain = _parse_finite(rule.get("min_gain", 0.02))
        min_shrink_ratio = _parse_finite(rule.get("min_shrink_ratio", 0.15))
        if min_gain is None or min_shrink_ratio is None:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "NO_ENTRY",
                "reason": "non-finite optimize threshold rejected (NaN/Inf)",
            }
        max_bytes = int(rule.get("max_bytes", 10**9))
        if c_bytes > max_bytes:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "NO_ENTRY",
                "reason": f"bytes {c_bytes} exceeds max_bytes={max_bytes}",
            }
        override = _ratchet_limit_override(candidate, rule)
        if override is not None:
            return override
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



def _shadow_result(
    verdict: str,
    tombstone_tag: str,
    *,
    total_events: int = 0,
    would_fire_count: int = 0,
    self_recovered_count: int = 0,
    false_positive_count: int = 0,
    self_recovery_rate: float = 0.0,
    false_positive_rate: float = 0.0,
    reason: str = "",
) -> dict:
    return {
        "verdict": verdict,
        "tombstone_tag": tombstone_tag,
        "reason": reason,
        "total_events": total_events,
        "would_fire_count": would_fire_count,
        "self_recovered_count": self_recovered_count,
        "false_positive_count": false_positive_count,
        "self_recovery_rate": self_recovery_rate,
        "false_positive_rate": false_positive_rate,
    }


def evaluate_shadow_trial(
    events,
    *,
    min_would_fire=1,
    max_self_recovery_rate=0.5,
    max_false_positive_rate=0.05,
) -> dict:
    """Evaluate zero-byte shadow-trial events with fail-closed taint handling."""
    if not _strict_positive_int(min_would_fire):
        return _shadow_result(
            "TAINTED",
            "NO_ENTRY",
            reason=(
                "invalid min_would_fire "
                f"(type={type(min_would_fire).__name__}; strict int >=1 required)"
            ),
        )
    if not _strict_rate(max_self_recovery_rate):
        return _shadow_result(
            "TAINTED",
            "NO_ENTRY",
            reason=(
                "invalid max_self_recovery_rate "
                f"(type={type(max_self_recovery_rate).__name__}; "
                "finite number in [0,1] required)"
            ),
        )
    if not _strict_rate(max_false_positive_rate):
        return _shadow_result(
            "TAINTED",
            "NO_ENTRY",
            reason=(
                "invalid max_false_positive_rate "
                f"(type={type(max_false_positive_rate).__name__}; "
                "finite number in [0,1] required)"
            ),
        )

    try:
        iterator = iter(events)
    except TypeError:
        return _shadow_result(
            "TAINTED",
            "NO_ENTRY",
            reason="events must be an iterable of event dicts",
        )

    total_events = 0
    would_fire_count = 0
    self_recovered_count = 0
    false_positive_count = 0
    for event in iterator:
        if not isinstance(event, dict):
            return _shadow_result(
                "TAINTED",
                "NO_ENTRY",
                reason=f"non-dict event at index {total_events}: {type(event).__name__}",
            )
        if "injected_bytes" not in event:
            return _shadow_result(
                "TAINTED",
                "NO_ENTRY",
                reason=(
                    f"missing injected_bytes at index {total_events} "
                    "(exact int 0 required)"
                ),
            )
        injected_bytes = event["injected_bytes"]
        if type(injected_bytes) is not int or injected_bytes != 0:
            return _shadow_result(
                "TAINTED",
                "NO_ENTRY",
                reason=(
                    f"invalid injected_bytes at index {total_events}: "
                    f"type={type(injected_bytes).__name__} (exact int 0 required)"
                ),
            )
        total_events += 1
        if event.get("would_fire"):
            would_fire_count += 1
            if event.get("self_recovered"):
                self_recovered_count += 1
            if event.get("false_positive") or event.get("legitimate_exception"):
                false_positive_count += 1

    if would_fire_count:
        self_recovery_rate = self_recovered_count / would_fire_count
        false_positive_rate = false_positive_count / would_fire_count
    else:
        self_recovery_rate = 0.0
        false_positive_rate = 0.0

    if would_fire_count < min_would_fire:
        verdict, tombstone_tag = "HOLD_SILENT", ""
        reason = (
            f"insufficient samples: would_fire_count={would_fire_count} "
            "below min_would_fire"
        )
    elif false_positive_rate > max_false_positive_rate:
        verdict, tombstone_tag = "DROP_FALSE_POSITIVE", "KEEP_BASE"
        reason = (
            f"false_positive_rate {false_positive_rate:.6f} exceeds "
            f"max_false_positive_rate={max_false_positive_rate}"
        )
    elif self_recovery_rate > max_self_recovery_rate:
        verdict, tombstone_tag = "DROP_SELF_RECOVERED", "KEEP_BASE"
        reason = (
            f"self_recovery_rate {self_recovery_rate:.6f} exceeds "
            f"max_self_recovery_rate={max_self_recovery_rate}"
        )
    else:
        verdict, tombstone_tag, reason = "PROMOTE_TO_ACTIVE", "", ""

    return _shadow_result(
        verdict,
        tombstone_tag,
        total_events=total_events,
        would_fire_count=would_fire_count,
        self_recovered_count=self_recovered_count,
        false_positive_count=false_positive_count,
        self_recovery_rate=self_recovery_rate,
        false_positive_rate=false_positive_rate,
        reason=reason,
    )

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
    sa = _parse_finite(ra.get("median_score"))
    sb = _parse_finite(rb.get("median_score"))
    sc = _parse_finite(rc.get("median_score"))
    if sa is None or sb is None or sc is None:
        return {"status": "INVALID_NONFINITE", "detail": "non-finite median_score in A/B/C"}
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
