#!/usr/bin/env python3
"""AutoResearch protocol freezing, anti-essay-illusion ratchet, TSV ledger, and tombstones."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import statistics
from pathlib import Path

from transcript_audit import check_eval_blinding

VALID_EXEC_MODES = frozenset({"sandbox", "exec", "repo", "tool"})
SIGNIFICANT_BLOAT_RATIO = 1.25
VERBOSITY_BIAS_RATIO = SIGNIFICANT_BLOAT_RATIO
VERBOSITY_BIAS_MIN_SAMPLES = 2
NEGATIVE_CONTROL_EPSILON = 1e-9
ORDER_FLIP_EPSILON = 1e-9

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
    except (TypeError, ValueError, OverflowError):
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


def _negative_control_value(container: dict) -> float | None:
    if not isinstance(container, dict):
        return None
    for key in ("negative_control_score", "negative_control"):
        if key not in container:
            continue
        raw = container.get(key)
        if isinstance(raw, dict):
            for sub in ("mean_score", "median_score", "score", "pass_rate"):
                val = _parse_finite(raw.get(sub))
                if val is not None:
                    return val
        else:
            val = _parse_finite(raw)
            if val is not None:
                return val
    return None


def _declares_negative_control(container: dict) -> bool:
    if not isinstance(container, dict):
        return False
    for key in ("negative_control_score", "negative_control", "negative_control_required"):
        if key in container and container.get(key) is not None:
            return True
    for key in ("negative_control_failed", "negative_control_regression"):
        if key in container:
            return True
    return False


def _negative_control_required(baseline: dict, candidate: dict, rule: dict) -> bool:
    for holder in (baseline, candidate, rule):
        if not isinstance(holder, dict):
            continue
        for key in ("require_negative_control", "negative_control_required"):
            if holder.get(key) is True:
                return True
    return False


def _negative_control_gate(baseline: dict, candidate: dict, rule: dict | None = None) -> dict | None:
    rule = rule or {}
    required = _negative_control_required(baseline, candidate, rule)
    for arm_name, arm in (("baseline", baseline), ("candidate", candidate)):
        if arm.get("negative_control_regression") is True or arm.get("negative_control_failed") is True:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "KEEP_BASE",
                "reason": f"negative_control failed/regression flagged by {arm_name} (KEEP_BASE)",
            }
        if (
            arm.get("negative_control_missing_evidence") is True
            or arm.get("negative_control_evidence_complete") is False
        ):
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "KEEP_BASE",
                "reason": (
                    f"negative_control required complete evidence missing/invalid for {arm_name} (KEEP_BASE)"
                ),
            }
    fails = candidate.get("negative_control_failures")
    if isinstance(fails, (int, float)) and not isinstance(fails, bool) and fails > 0:
        return {
            "verdict": "DISCARD",
            "tombstone_tag": "KEEP_BASE",
            "reason": f"negative_control failures={int(fails)} > 0 (KEEP_BASE)",
        }
    cand_nc = _negative_control_value(candidate)
    base_nc = _negative_control_value(baseline)
    declares = _declares_negative_control(baseline)
    if cand_nc is None:
        if declares or required:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "KEEP_BASE",
                "reason": (
                    "negative_control missing valid candidate score while "
                    "baseline declared or protocol required a negative control (KEEP_BASE)"
                ),
            }
        return None
    if base_nc is None:
        if required:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "KEEP_BASE",
                "reason": (
                    "negative_control required but missing valid baseline score (KEEP_BASE)"
                ),
            }
        if not declares:
            return None
        base_nc = 1.0
    if cand_nc < base_nc - NEGATIVE_CONTROL_EPSILON:
        return {
            "verdict": "DISCARD",
            "tombstone_tag": "KEEP_BASE",
            "reason": (
                f"negative_control regression: candidate {cand_nc:.4f} < baseline {base_nc:.4f}"
            ),
        }
    return None


def _has_objective_probe_gain(baseline: dict, candidate: dict, rule: dict) -> bool:
    for holder in (candidate, rule):
        if isinstance(holder, dict) and holder.get("objective_probe_gain") is True:
            return True
    if candidate.get("probe_gain") is True:
        return True
    raw_gain = _parse_finite(candidate.get("probe_gain"))
    if raw_gain is not None and raw_gain > 0:
        return True
    for key in ("objective_probe_score", "probe_score"):
        if key in candidate and key in baseline:
            c_val = _parse_finite(candidate.get(key))
            b_val = _parse_finite(baseline.get(key))
            if c_val is not None and b_val is not None and c_val > b_val + NEGATIVE_CONTROL_EPSILON:
                return True
    return False


ANSWER_LENGTH_KEYS = (
    "avg_output_tokens",
    "output_tokens",
    "response_tokens",
    "answer_tokens",
    "avg_response_tokens",
    "avg_answer_tokens",
    "avg_completion_tokens",
    "completion_tokens",
    "avg_output_bytes",
    "output_bytes",
    "answer_bytes",
    "response_bytes",
    "avg_response_bytes",
    "avg_answer_bytes",
)


def _answer_length_metric(baseline: dict, candidate: dict) -> tuple[str, float, float, float] | None:
    for key in ANSWER_LENGTH_KEYS:
        if key in baseline and key in candidate:
            b_val = _parse_finite(baseline.get(key))
            c_val = _parse_finite(candidate.get(key))
            if b_val is not None and c_val is not None and b_val > 0 and c_val > 0:
                return (key, c_val / b_val, b_val, c_val)
    return None


def _bloat_metric(baseline: dict, candidate: dict) -> tuple[str, float, float, float] | None:
    """Measure both system-byte growth and answer-length growth separately."""
    candidates: list[tuple[str, float, float, float]] = []
    sys_bytes = _parse_finite(candidate.get("sys_bytes"))
    base_bytes_key = "sys_bytes" if "sys_bytes" in baseline and "sys_bytes" in candidate else "bytes"
    b_bytes = _parse_finite(baseline.get("bytes", baseline.get("sys_bytes")))
    c_bytes = _parse_finite(candidate.get("bytes", candidate.get("sys_bytes")))
    if b_bytes is not None and c_bytes is not None and b_bytes > 0 and c_bytes > 0:
        candidates.append((base_bytes_key, c_bytes / b_bytes, b_bytes, c_bytes))
    answer_metric = _answer_length_metric(baseline, candidate)
    if answer_metric is not None:
        candidates.append(answer_metric)
    for key in (
        "tokens",
        "avg_total_tokens",
        "avg_output_tokens",
        "output_tokens",
        "avg_input_tokens",
        "total_tokens",
    ):
        if key in baseline and key in candidate and (answer_metric is None or key != answer_metric[0]):
            b_val = _parse_finite(baseline.get(key))
            c_val = _parse_finite(candidate.get(key))
            if b_val is not None and c_val is not None and b_val > 0 and c_val > 0:
                candidates.append((key, c_val / b_val, b_val, c_val))
                break
    if not candidates:
        return None
    return max(candidates, key=lambda item: item[1])


def _bloat_gate(baseline: dict, candidate: dict, rule: dict) -> dict | None:
    # Hard byte ceiling is never waived by any probe-gain exemption.
    max_bytes = _parse_finite(rule.get("max_bytes"))
    c_bytes_raw = _parse_finite(candidate.get("bytes", candidate.get("sys_bytes")))
    if max_bytes is not None and c_bytes_raw is not None and c_bytes_raw > max_bytes:
        return {
            "verdict": "DISCARD",
            "tombstone_tag": "NO_ENTRY",
            "reason": f"bytes {c_bytes_raw:.0f} exceeds hard max_bytes={max_bytes:.0f}",
        }
    metric = _bloat_metric(baseline, candidate)
    if metric is None:
        return None
    key, ratio, b_val, c_val = metric
    if ratio + 1e-12 < SIGNIFICANT_BLOAT_RATIO:
        return None
    probe_gain = _has_objective_probe_gain(baseline, candidate, rule)
    paired = candidate.get("paired_validation")
    if not isinstance(paired, dict):
        paired = candidate.get("paired_ab_ba")
    paired_evidence = (
        paired.get("verbosity_evidence")
        if isinstance(paired, dict) and isinstance(paired.get("verbosity_evidence"), dict)
        else None
    )
    allow_bloat_with_probe_gain = rule.get("allow_bloat_with_probe_gain", True) is True
    paired_confirmed = (
        isinstance(paired, dict)
        and paired.get("promote") is True
        and paired.get("verbosity_bias") is not True
    )
    if probe_gain and paired_confirmed and allow_bloat_with_probe_gain:
        # Answer/system growth justified by an objective probe gain and a
        # paired A/B B/A confirmation without systematic verbosity bias is
        # exempt; the hard max_bytes ceiling above still applies.
        return None
    if paired_evidence is not None:
        # Defer to the paired multi-outcome systematic verdict rather than
        # re-labeling an aggregate ratio from a single anomalous outcome.
        verbosity_bias = paired.get("verbosity_bias") is True and not probe_gain
    else:
        verbosity_bias = not probe_gain
    prefix = "verbosity_bias" if verbosity_bias else "significant_bloat"
    suffix = "with no objective probe gain" if verbosity_bias else "despite objective probe gain or non-systematic paired evidence"
    out = {
        "verdict": "DISCARD",
        "tombstone_tag": "KEEP_BASE",
        "reason": (
            f"{prefix}: {key} ratio {ratio:.3f} >= {SIGNIFICANT_BLOAT_RATIO:.2f} "
            f"(candidate {c_val:.0f} vs baseline {b_val:.0f}) {suffix}; KEEP_BASE"
        ),
        "verbosity_bias": verbosity_bias,
        "significant_bloat": True,
        "bloat_metric": key,
        "bloat_ratio": round(ratio, 4),
    }
    if paired_evidence is not None:
        out["paired_systematic_verbosity_bias"] = paired.get("verbosity_bias") is True
    return out


def _paired_validation_gate(candidate: dict, rule: dict) -> dict | None:
    paired = candidate.get("paired_validation")
    if not isinstance(paired, dict):
        paired = candidate.get("paired_ab_ba")
    if isinstance(paired, dict):
        status = str(paired.get("status") or "")
        promote = paired.get("promote") is True
        if paired.get("verbosity_bias") is True:
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "KEEP_BASE",
                "reason": "verbosity_bias: paired winner significantly longer without objective probe gain (KEEP_BASE)",
                "verbosity_bias": True,
            }
        if promote and status == "CONFIRMED_B":
            return None
        if paired.get("missing_order") is True or status in ("MISSING_ORDER", "INVALID"):
            return {
                "verdict": "DISCARD",
                "tombstone_tag": "NO_ENTRY",
                "reason": f"paired A/B B/A validation missing/invalid ({status or 'missing'}): cannot promote",
            }
        return {
            "verdict": "DISCARD",
            "tombstone_tag": "KEEP_BASE",
            "reason": f"paired A/B B/A validation did not confirm candidate: {status or 'not_confirmed'}",
        }
    if rule.get("require_paired_ab_ba") is True:
        return {
            "verdict": "DISCARD",
            "tombstone_tag": "NO_ENTRY",
            "reason": "missing paired A/B B/A normalized validation; cannot promote",
        }
    return None


def _common_keep_base_gates(baseline: dict, candidate: dict, rule: dict) -> dict | None:
    paired = _paired_validation_gate(candidate, rule)
    if paired is not None:
        return paired
    neg = _negative_control_gate(baseline, candidate, rule)
    if neg is not None:
        return neg
    return _bloat_gate(baseline, candidate, rule)


def _decide_ratchet_core(baseline: dict, candidate: dict, rule: dict) -> dict:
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
        gate = _common_keep_base_gates(baseline, candidate, rule)
        if gate is not None:
            return gate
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
        gate = _common_keep_base_gates(baseline, candidate, rule)
        if gate is not None:
            return gate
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


def _trial_score(trial: dict) -> float | None:
    if not isinstance(trial, dict):
        return None
    raw = trial.get("score")
    if raw is None:
        scored = trial.get("scored")
        if isinstance(scored, dict):
            raw = scored.get("score")
    return _parse_finite(raw)


def _trial_dropped(trial: dict, score: float | None) -> bool:
    if not isinstance(trial, dict):
        return True
    if trial.get("dropped") is True or trial.get("dropout") is True:
        return True
    if trial.get("completed") is False:
        return True
    status = str(trial.get("status") or "").strip().lower()
    if status in {"dropped", "dropout", "timeout", "error", "failed", "missing", "incomplete"}:
        return True
    return score is None


def _trial_non_adherent(trial: dict) -> bool:
    if not isinstance(trial, dict):
        return False
    if trial.get("non_adherent") is True or trial.get("nonadherent") is True:
        return True
    if trial.get("adherent") is False:
        return True
    if trial.get("protocol_violation") is True or trial.get("non_adherence") is True:
        return True
    return False


def _median_scores(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return round(ordered[mid], 4)
    return round((ordered[mid - 1] + ordered[mid]) / 2.0, 4)


def _summary_block(scores: list[float], **extra: int) -> dict:
    n = len(scores)
    mean = round(sum(scores) / n, 4) if n else 0.0
    block = {
        "n": n,
        "scores": [round(x, 4) for x in scores],
        "mean_score": mean,
        "median_score": _median_scores(scores),
    }
    block.update(extra)
    return block


def summarize_itt_and_per_protocol(trials) -> dict:
    """Summarize ITT first (full allocated replicates, worst-case 0 for missing) then per-protocol."""
    if isinstance(trials, (list, tuple)):
        allocated = list(trials)
    else:
        allocated = []
    allocated_n = len(allocated)
    observed_n = 0
    dropped_n = 0
    non_adherent_n = 0
    itt_scores: list[float] = []
    pp_scores: list[float] = []
    for trial in allocated:
        score = _trial_score(trial)
        if score is not None:
            observed_n += 1
        dropped = _trial_dropped(trial, score)
        non_adherent = _trial_non_adherent(trial)
        if dropped:
            dropped_n += 1
        if non_adherent:
            non_adherent_n += 1
        # ITT keeps every allocated replicate; missing/dropped outcomes are conservatively 0.
        itt_scores.append(float(score) if score is not None else 0.0)
        if not dropped and not non_adherent and score is not None:
            pp_scores.append(float(score))
    itt_summary = _summary_block(
        itt_scores,
        n_allocated=allocated_n,
        n_observed=observed_n,
        n_dropped=dropped_n,
        n_non_adherent=non_adherent_n,
    )
    per_protocol_summary = _summary_block(
        pp_scores,
        n_allocated=allocated_n,
        n_completed=len(pp_scores),
        # Deduplicate trials flagged both dropped and non-adherent: exclusion is
        # always allocated minus completed, never sum of overlapping flags.
        n_excluded=max(0, allocated_n - len(pp_scores)),
    )
    return {
        "itt_summary": itt_summary,
        "per_protocol_summary": per_protocol_summary,
        "n_allocated": allocated_n,
        "n_dropped": dropped_n,
        "n_non_adherent": non_adherent_n,
    }


def _extract_cell_summaries(container: dict) -> dict | None:
    if not isinstance(container, dict):
        return None
    raw_trials = container.get("trials")
    if raw_trials is None:
        raw_trials = container.get("allocated_trials")
    if isinstance(raw_trials, (list, tuple)):
        return summarize_itt_and_per_protocol(raw_trials)
    itt = container.get("itt_summary")
    pp = container.get("per_protocol_summary")
    if isinstance(itt, dict) and isinstance(pp, dict):
        return {
            "itt_summary": itt,
            "per_protocol_summary": pp,
            "n_allocated": int(itt.get("n_allocated") or container.get("n_allocated") or 0),
            "n_dropped": int(itt.get("n_dropped") or container.get("n_dropped") or 0),
            "n_non_adherent": int(itt.get("n_non_adherent") or container.get("n_non_adherent") or 0),
        }
    return None


def _summary_score(summary: dict) -> float | None:
    if not isinstance(summary, dict):
        return None
    for key in ("mean_score", "median_score", "score", "rate"):
        val = _parse_finite(summary.get(key))
        if val is not None:
            return val
    return None


def _arm_attrition_info(sums: dict | None) -> dict | None:
    if sums is None:
        return None
    itt = sums["itt_summary"]
    pp = sums["per_protocol_summary"]
    n_alloc = int(itt.get("n_allocated") or sums.get("n_allocated") or 0)
    n_completed = int(pp.get("n_completed") or pp.get("n") or len(pp.get("scores") or []))
    n_dropped = int(sums.get("n_dropped") or itt.get("n_dropped") or 0)
    n_non_adherent = int(sums.get("n_non_adherent") or itt.get("n_non_adherent") or 0)
    n_excluded = max(0, n_alloc - n_completed, int(pp.get("n_excluded") or 0))
    return {
        "itt_summary": itt,
        "per_protocol_summary": pp,
        "n_allocated": n_alloc,
        "n_completed": n_completed,
        "n_dropped": n_dropped,
        "n_non_adherent": n_non_adherent,
        "n_excluded": n_excluded,
        "has_attrition": bool(n_dropped > 0 or n_non_adherent > 0 or n_excluded > 0),
    }


def _container_attrition_flag(container: dict) -> bool:
    if not isinstance(container, dict):
        return False
    for key in (
        "n_dropped",
        "n_non_adherent",
        "dropped_count",
        "non_adherent_count",
    ):
        val = container.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return True
    itt = container.get("itt_summary")
    if isinstance(itt, dict):
        for key in ("n_dropped", "n_non_adherent"):
            val = itt.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                return True
    pp = container.get("per_protocol_summary")
    if isinstance(pp, dict):
        val = pp.get("n_excluded")
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return True
    return False


def _attrition_gate(baseline: dict, candidate: dict, rule: dict) -> dict | None:
    """Compare ITT first, then per-protocol, whenever EITHER arm has attrition.

    Any dropout or non-adherence in baseline or candidate forces both summaries
    to be compared; a promotion flip between ITT and per-protocol fails closed
    with NO_ENTRY. Double-flagged trials are excluded once via allocated minus
    completed.
    """
    base_sums = _extract_cell_summaries(baseline)
    cand_sums = _extract_cell_summaries(candidate)
    base_info = _arm_attrition_info(base_sums)
    cand_info = _arm_attrition_info(cand_sums)
    base_flag = _container_attrition_flag(baseline)
    cand_flag = _container_attrition_flag(candidate)
    base_has = bool((base_info and base_info["has_attrition"]) or base_flag)
    cand_has = bool((cand_info and cand_info["has_attrition"]) or cand_flag)
    if not base_has and not cand_has:
        return None

    if cand_sums is None or (base_has and base_sums is None):
        available_itt = cand_info["itt_summary"] if cand_info else {}
        available_pp = cand_info["per_protocol_summary"] if cand_info else {}
        return {
            "itt_summary": available_itt,
            "per_protocol_summary": available_pp,
            "n_dropped": cand_info["n_dropped"] if cand_info else 0,
            "n_non_adherent": cand_info["n_non_adherent"] if cand_info else 0,
            "fail_closed": True,
            "reason": "attrition present without ITT/per-protocol summaries; fail closed",
        }

    c_itt = cand_sums["itt_summary"]
    c_pp = cand_sums["per_protocol_summary"]
    b_itt_score = _summary_score(base_info["itt_summary"]) if base_info else _parse_finite(baseline.get("median_score"))
    b_pp_score = _summary_score(base_info["per_protocol_summary"]) if base_info else _parse_finite(baseline.get("median_score"))
    c_itt_score = _summary_score(c_itt)
    c_pp_score = _summary_score(c_pp)
    c_n_alloc = cand_info["n_allocated"] if cand_info else 0
    c_n_completed = cand_info["n_completed"] if cand_info else 0
    c_dropped = cand_info["n_dropped"] if cand_info else 0
    c_non_adherent = cand_info["n_non_adherent"] if cand_info else 0
    if None in (b_itt_score, b_pp_score, c_itt_score, c_pp_score):
        return {
            "itt_summary": c_itt,
            "per_protocol_summary": c_pp,
            "n_dropped": c_dropped,
            "n_non_adherent": c_non_adherent,
            "fail_closed": True,
            "reason": "invalid/missing ITT or per-protocol summary scores; fail closed",
        }

    base_itt = dict(baseline, median_score=b_itt_score)
    base_pp = dict(baseline, median_score=b_pp_score)
    cand_itt = dict(candidate, median_score=c_itt_score)
    cand_pp = dict(candidate, median_score=c_pp_score)
    itt_verdict = _decide_ratchet_core(base_itt, cand_itt, rule)
    pp_verdict = _decide_ratchet_core(base_pp, cand_pp, rule)
    itt_promotes = itt_verdict.get("verdict") == "KEEP"
    pp_promotes = pp_verdict.get("verdict") == "KEEP"
    # Any arm attrition requires double KEEP: ITT and per-protocol must both
    # keep. Double rejection must never fall back to the raw median score.
    fail_closed = not (itt_promotes and pp_promotes)
    base_tag = ""
    if base_info and base_info["has_attrition"]:
        base_tag = (
            f"baseline(n_allocated={base_info['n_allocated']}, n_dropped={base_info['n_dropped']}, "
            f"n_non_adherent={base_info['n_non_adherent']}, n_excluded={base_info['n_excluded']}) "
        )
    cand_tag = (
        f"candidate(n_allocated={c_n_alloc}, n_dropped={c_dropped}, "
        f"n_non_adherent={c_non_adherent}, n_excluded={cand_info['n_excluded'] if cand_info else 0})"
    )
    reason = ""
    if fail_closed:
        if not itt_promotes and not pp_promotes:
            flip = "both ITT and per-protocol reject (double rejection; no median fallback)"
        else:
            flip = "dropout/non-adherence can flip promotion"
        reason = (
            f"{flip}: {base_tag}{cand_tag}: "
            f"itt_summary baseline={b_itt_score} candidate={c_itt_score} -> {itt_verdict.get('verdict')}; "
            f"per_protocol_summary baseline={b_pp_score} candidate={c_pp_score} "
            f"(n_completed={c_n_completed}) -> {pp_verdict.get('verdict')}; fail closed"
        )
    return {
        "itt_summary": c_itt,
        "per_protocol_summary": c_pp,
        "itt_verdict": itt_verdict,
        "per_protocol_verdict": pp_verdict,
        "n_dropped": c_dropped,
        "n_non_adherent": c_non_adherent,
        "fail_closed": fail_closed,
        "reason": reason,
    }

def decide_ratchet(baseline: dict, candidate: dict, rule: dict) -> dict:
    attrition = _attrition_gate(baseline, candidate, rule)
    if attrition is not None and attrition.get("fail_closed"):
        return {
            "verdict": "DISCARD",
            "tombstone_tag": "NO_ENTRY",
            "reason": attrition["reason"],
            "itt_summary": attrition["itt_summary"],
            "per_protocol_summary": attrition["per_protocol_summary"],
            "attrition": attrition,
            "verbosity_bias": False,
            "significant_bloat": False,
        }
    result = dict(_decide_ratchet_core(baseline, candidate, rule))
    if attrition is not None:
        result["itt_summary"] = attrition["itt_summary"]
        result["per_protocol_summary"] = attrition["per_protocol_summary"]
        result["attrition"] = attrition
    result.setdefault("verbosity_bias", False)
    result.setdefault("significant_bloat", False)
    return result


def _paired_arm_score(arm: object) -> float | None:
    if isinstance(arm, dict):
        for key in ("median_score", "mean_score", "score", "pass_rate"):
            if key in arm:
                val = _parse_finite(arm.get(key))
                if val is not None:
                    return val
        return None
    return _parse_finite(arm)


def _arm_metric(arm: object, keys: tuple[str, ...]) -> float | None:
    if not isinstance(arm, dict):
        return None
    for key in keys:
        if key in arm:
            val = _parse_finite(arm.get(key))
            if val is not None:
                return val
    return None


def _arm_probe_gain(winner_arm: object, loser_arm: object) -> bool:
    for arm in (winner_arm, loser_arm):
        if isinstance(arm, dict):
            if arm.get("objective_probe_gain") is True or arm.get("probe_gain") is True:
                return True
    if isinstance(winner_arm, dict):
        raw_gain = _parse_finite(winner_arm.get("probe_gain"))
        if raw_gain is not None and raw_gain > 0:
            return True
        for key in ("objective_probe_score", "probe_score"):
            w_val = _parse_finite(winner_arm.get(key))
            l_val = _parse_finite(loser_arm.get(key)) if isinstance(loser_arm, dict) else None
            if w_val is not None and l_val is not None and w_val > l_val + NEGATIVE_CONTROL_EPSILON:
                return True
    return False


def _arm_outcome_list(arm: object) -> list | None:
    if not isinstance(arm, dict):
        return None
    for key in ("outcomes", "paired_outcomes", "samples", "trials"):
        value = arm.get(key)
        if isinstance(value, (list, tuple)) and len(value) > 0:
            return list(value)
    return None


def _make_verbosity_sample(winner_item: object, loser_item: object, probe_gain: bool = False) -> dict:
    sample: dict = {
        "bytes_ratio": None,
        "tokens_ratio": None,
        "probe_gain": bool(probe_gain or _arm_probe_gain(winner_item, loser_item)),
    }
    # Prefer answer-length metrics when present; fall back to legacy byte/token
    # fields for backwards compatibility. System-byte growth is tracked
    # separately by _bloat_gate.
    w_bytes = _arm_metric(winner_item, ("avg_output_bytes", "output_bytes", "answer_bytes", "sys_bytes", "bytes"))
    l_bytes = _arm_metric(loser_item, ("avg_output_bytes", "output_bytes", "answer_bytes", "sys_bytes", "bytes"))
    if w_bytes is not None and l_bytes is not None and w_bytes > 0 and l_bytes > 0:
        sample["bytes_ratio"] = w_bytes / l_bytes
    w_tokens = _arm_metric(
        winner_item,
        ("avg_output_tokens", "output_tokens", "response_tokens", "avg_total_tokens", "tokens", "avg_input_tokens", "total_tokens"),
    )
    l_tokens = _arm_metric(
        loser_item,
        ("avg_output_tokens", "output_tokens", "response_tokens", "avg_total_tokens", "tokens", "avg_input_tokens", "total_tokens"),
    )
    if w_tokens is not None and l_tokens is not None and w_tokens > 0 and l_tokens > 0:
        sample["tokens_ratio"] = w_tokens / l_tokens
    return sample


def evaluate_verbosity_bias(
    samples: object,
    *,
    ratio_threshold: float = VERBOSITY_BIAS_RATIO,
    min_samples: int = VERBOSITY_BIAS_MIN_SAMPLES,
) -> dict:
    """Systematic verbosity-bias detector over paired win/loss outcomes.

    Denominator per metric is the count of valid paired outcomes carrying both
    winner and loser measurements (missing/unmeasured outcomes are excluded).
    A metric is systematically bloated only when at least ``min_samples`` (2)
    valid paired outcomes exist, strictly more than half of them reach the
    threshold ratio (>=1.25x), and the median ratio also reaches it. A single
    anomaly can therefore never trigger the conclusion.
    """
    threshold = _parse_finite(ratio_threshold)
    if threshold is None or threshold <= 0:
        threshold = VERBOSITY_BIAS_RATIO
    try:
        min_n = max(2, int(min_samples))
    except (TypeError, ValueError, OverflowError):
        min_n = VERBOSITY_BIAS_MIN_SAMPLES
    bytes_ratios: list[float] = []
    token_ratios: list[float] = []
    probe_gain = False
    raw_samples = samples if isinstance(samples, (list, tuple)) else []
    for item in raw_samples:
        if not isinstance(item, dict):
            continue
        if item.get("probe_gain") is True:
            probe_gain = True
        if "bytes_ratio" in item:
            b_ratio = _parse_finite(item.get("bytes_ratio"))
        else:
            wb = _parse_finite(item.get("winner_bytes"))
            lb = _parse_finite(item.get("loser_bytes"))
            b_ratio = wb / lb if wb is not None and lb is not None and wb > 0 and lb > 0 else None
        if b_ratio is not None and b_ratio > 0:
            bytes_ratios.append(b_ratio)
        if "tokens_ratio" in item:
            t_ratio = _parse_finite(item.get("tokens_ratio"))
        else:
            wt = _parse_finite(item.get("winner_tokens"))
            lt = _parse_finite(item.get("loser_tokens"))
            t_ratio = wt / lt if wt is not None and lt is not None and wt > 0 and lt > 0 else None
        if t_ratio is not None and t_ratio > 0:
            token_ratios.append(t_ratio)

    def _metric_summary(ratios: list[float]) -> dict:
        n = len(ratios)
        high = sum(1 for r in ratios if r + 1e-12 >= threshold)
        median_ratio = statistics.median(ratios) if ratios else None
        systematic = (
            n >= min_n
            and high > n / 2.0
            and median_ratio is not None
            and median_ratio + 1e-12 >= threshold
        )
        return {
            "denominator": n,
            "high_count": high,
            "high_fraction": round(high / n, 4) if n else 0.0,
            "median_ratio": round(median_ratio, 4) if median_ratio is not None else None,
            "ratios": [round(r, 4) for r in ratios],
            "systematic": systematic,
        }

    bytes_summary = _metric_summary(bytes_ratios)
    tokens_summary = _metric_summary(token_ratios)
    systematic_bloat = bool(bytes_summary["systematic"] or tokens_summary["systematic"])
    return {
        "verbosity_bias": systematic_bloat and not probe_gain,
        "significant_bloat": systematic_bloat,
        "probe_gain": probe_gain,
        "threshold": threshold,
        "min_samples": min_n,
        "denominator": {
            "bytes": bytes_summary["denominator"],
            "tokens": tokens_summary["denominator"],
        },
        "high_counts": {
            "bytes": bytes_summary["high_count"],
            "tokens": tokens_summary["high_count"],
        },
        "median_ratios": {
            "bytes": bytes_summary["median_ratio"],
            "tokens": tokens_summary["median_ratio"],
        },
        "bytes": bytes_summary,
        "tokens": tokens_summary,
        "rule": (
            f"at least {min_n} valid paired outcomes; ratio >= {threshold:.2f} in "
            "strict majority and median >= threshold; no objective probe gain"
        ),
    }


def evaluate_paired_ab_ba(
    forward: object = None,
    reverse: object = None,
    *,
    allowed_domain_terms: object = None,
) -> dict:
    """Mandatory paired A/B then B/A normalized order validation.

    Normalization: average the paired B-A advantage across both orders so order-specific
    baseline shifts cancel. Opposite signs beyond ORDER_FLIP_EPSILON -> tie; a missing
    order/invalid score -> cannot promote (NO_ENTRY). Verbosity bias threshold is
    SIGNIFICANT_BLOAT_RATIO: winner at least 25% longer in bytes or tokens with no
    objective probe gain is explicitly flagged and cannot promote.
    """
    del allowed_domain_terms
    if reverse is None and isinstance(forward, dict):
        lowered = {str(k).lower(): v for k, v in forward.items()}
        if "ab" in lowered or "ba" in lowered or "forward" in lowered or "reverse" in lowered:
            reverse = lowered.get("ba", lowered.get("reverse"))
            forward = lowered.get("ab", lowered.get("forward"))
    thresholds = {
        "bloat_ratio": SIGNIFICANT_BLOAT_RATIO,
        "order_epsilon": ORDER_FLIP_EPSILON,
    }
    base_result = {
        "status": "INVALID",
        "winner": None,
        "promote": False,
        "order_flip": False,
        "missing_order": False,
        "verbosity_bias": False,
        "significant_bloat": False,
        "forward_delta": None,
        "reverse_delta": None,
        "normalized_delta": None,
        "normalized_relative_delta": None,
        "thresholds": thresholds,
        "reason": "",
    }
    if not isinstance(forward, dict) or not isinstance(reverse, dict):
        base_result["missing_order"] = reverse is None
        base_result["status"] = "MISSING_ORDER" if reverse is None else "INVALID"
        base_result["reason"] = (
            "missing B/A reverse order; cannot promote"
            if reverse is None
            else "forward/reverse order payloads must be dicts with A and B"
        )
        return base_result

    a_ab = _paired_arm_score(forward.get("A"))
    b_ab = _paired_arm_score(forward.get("B"))
    a_ba = _paired_arm_score(reverse.get("A"))
    b_ba = _paired_arm_score(reverse.get("B"))
    if a_ab is None or b_ab is None or a_ba is None or b_ba is None:
        base_result["status"] = "MISSING_ORDER"
        base_result["missing_order"] = True
        base_result["reason"] = "missing A/B arm in one order; cannot promote"
        return base_result

    forward_delta = b_ab - a_ab
    reverse_delta = b_ba - a_ba
    normalized_delta = (forward_delta + reverse_delta) / 2.0
    scale = (abs(a_ab) + abs(b_ab) + abs(a_ba) + abs(b_ba)) / 4.0
    normalized_relative = normalized_delta / max(scale, 1e-9)
    result = dict(base_result)
    result.update(
        {
            "forward_delta": round(forward_delta, 6),
            "reverse_delta": round(reverse_delta, 6),
            "normalized_delta": round(normalized_delta, 6),
            "normalized_relative_delta": round(normalized_relative, 6),
        }
    )
    opposite = (
        (forward_delta > ORDER_FLIP_EPSILON and reverse_delta < -ORDER_FLIP_EPSILON)
        or (forward_delta < -ORDER_FLIP_EPSILON and reverse_delta > ORDER_FLIP_EPSILON)
    )
    if opposite:
        result.update(
            {
                "status": "TIE_ORDER_FLIP",
                "winner": "tie",
                "order_flip": True,
                "reason": (
                    f"order flip: A/B delta {forward_delta:.4f} vs B/A delta {reverse_delta:.4f} -> tie"
                ),
            }
        )
        return result
    if normalized_delta > ORDER_FLIP_EPSILON:
        winner = "B"
        status = "CONFIRMED_B"
        promote = True
    elif normalized_delta < -ORDER_FLIP_EPSILON:
        winner = "A"
        status = "CONFIRMED_A"
        promote = False
    else:
        result.update(
            {
                "status": "TIE_EQUAL",
                "winner": "tie",
                "reason": f"normalized paired delta {normalized_delta:.6f} is within tie epsilon",
            }
        )
        return result

    # Winner length/probe bias check across both order payloads and any
    # per-outcome samples. Systematic conclusion requires majority + median;
    # one anomalous outcome cannot trigger verbosity_bias.
    winner_key, loser_key = ("B", "A") if winner == "B" else ("A", "B")
    samples: list[dict] = []
    for order_payload in (forward, reverse):
        w_arm = order_payload.get(winner_key)
        l_arm = order_payload.get(loser_key)
        order_probe = _arm_probe_gain(w_arm, l_arm)
        w_outcomes = _arm_outcome_list(w_arm)
        l_outcomes = _arm_outcome_list(l_arm)
        if w_outcomes is not None and l_outcomes is not None:
            for w_item, l_item in zip(w_outcomes, l_outcomes):
                samples.append(_make_verbosity_sample(w_item, l_item, order_probe))
        else:
            samples.append(_make_verbosity_sample(w_arm, l_arm, order_probe))
    evidence = evaluate_verbosity_bias(samples)
    bytes_ratios = evidence["bytes"]["ratios"]
    token_ratios = evidence["tokens"]["ratios"]
    max_bytes_ratio = max(bytes_ratios) if bytes_ratios else 1.0
    max_token_ratio = max(token_ratios) if token_ratios else 1.0
    significant_bloat = bool(evidence["significant_bloat"])
    verbosity_bias = bool(evidence["verbosity_bias"])
    result.update(
        {
            "winner": winner,
            "status": status,
            "promote": promote and not verbosity_bias,
            "significant_bloat": significant_bloat,
            "verbosity_bias": verbosity_bias,
            "bytes_ratio": round(max_bytes_ratio, 4),
            "tokens_ratio": round(max_token_ratio, 4),
            "bytes_ratio_median": evidence["median_ratios"]["bytes"],
            "tokens_ratio_median": evidence["median_ratios"]["tokens"],
            "verbosity_evidence": evidence,
            "reason": (
                f"paired A/B B/A normalized delta {normalized_delta:.4f} confirms {winner}"
            ),
        }
    )
    if verbosity_bias:
        result["status"] = "VERBOSITY_BIAS" if winner == "B" else status
        ev_b = evidence["bytes"]
        ev_t = evidence["tokens"]
        result["reason"] = (
            f"verbosity_bias: systematic longer winner {winner}; "
            f"bytes median={evidence['median_ratios']['bytes']} high={ev_b['high_count']}/{ev_b['denominator']}, "
            f"tokens median={evidence['median_ratios']['tokens']} high={ev_t['high_count']}/{ev_t['denominator']} "
            f">= {SIGNIFICANT_BLOAT_RATIO:.2f} with no objective probe gain"
        )
    return result


normalize_paired_ab_ba = evaluate_paired_ab_ba
validate_paired_ab_ba = evaluate_paired_ab_ba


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
