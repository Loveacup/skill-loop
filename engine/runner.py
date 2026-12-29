#!/usr/bin/env python3
"""Reusable declarative ablation & AutoResearch runner (eliminates copy-pasted ring scripts)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import inspect
import json
from pathlib import Path
import statistics

import autoresearch
import decision_judge
import harness


def _median_value(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return round(ordered[mid], 4)
    return round((ordered[mid - 1] + ordered[mid]) / 2.0, 4)


def _merge_cell_summaries(cells: list[dict]) -> dict | None:
    usable = [
        c
        for c in cells
        if isinstance(c, dict)
        and isinstance(c.get("itt_summary"), dict)
        and isinstance(c.get("per_protocol_summary"), dict)
    ]
    if not usable:
        return None
    itt_scores: list[float] = []
    pp_scores: list[float] = []
    n_allocated = n_observed = n_dropped = n_non_adherent = n_completed = 0
    for cell in usable:
        itt = cell["itt_summary"]
        pp = cell["per_protocol_summary"]
        itt_scores.extend(float(x) for x in (itt.get("scores") or []))
        pp_scores.extend(float(x) for x in (pp.get("scores") or []))
        n_allocated += int(itt.get("n_allocated") or 0)
        n_observed += int(itt.get("n_observed") or 0)
        n_dropped += int(itt.get("n_dropped") or 0)
        n_non_adherent += int(itt.get("n_non_adherent") or 0)
        n_completed += int(pp.get("n_completed") or len(pp.get("scores") or []))
    itt_summary = {
        "n": len(itt_scores),
        "scores": [round(x, 4) for x in itt_scores],
        "mean_score": round(sum(itt_scores) / len(itt_scores), 4) if itt_scores else 0.0,
        "median_score": _median_value(itt_scores),
        "n_allocated": n_allocated,
        "n_observed": n_observed,
        "n_dropped": n_dropped,
        "n_non_adherent": n_non_adherent,
    }
    per_protocol_summary = {
        "n": len(pp_scores),
        "scores": [round(x, 4) for x in pp_scores],
        "mean_score": round(sum(pp_scores) / len(pp_scores), 4) if pp_scores else 0.0,
        "median_score": _median_value(pp_scores),
        "n_allocated": n_allocated,
        "n_completed": n_completed,
        "n_excluded": max(0, n_allocated - n_completed),
    }
    return {
        "itt_summary": itt_summary,
        "per_protocol_summary": per_protocol_summary,
        "n_allocated": n_allocated,
        "n_dropped": n_dropped,
        "n_non_adherent": n_non_adherent,
    }


def _normalize_pairwise_choice(raw) -> str:
    """Return 'left', 'right', or 'tie' from a pairwise judge payload."""
    if isinstance(raw, bool):
        return "left" if raw else "right"
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in {"left", "a", "first", "1", "left_wins", "win_left"}:
            return "left"
        if val in {"right", "b", "second", "2", "right_wins", "win_right"}:
            return "right"
        return "tie"
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if raw > 0:
            return "left"
        if raw < 0:
            return "right"
        return "tie"
    if isinstance(raw, dict):
        for key in ("winner", "preferred", "preference", "choice", "verdict", "result"):
            if key in raw and raw.get(key) is not None:
                return _normalize_pairwise_choice(raw.get(key))
        if raw.get("left_wins") is True or raw.get("prefer_left") is True:
            return "left"
        if raw.get("right_wins") is True or raw.get("prefer_right") is True:
            return "right"
        for key in ("score", "delta", "margin"):
            val = autoresearch._parse_finite(raw.get(key))
            if val is not None:
                if val > 0:
                    return "left"
                if val < 0:
                    return "right"
                return "tie"
    return "tie"


def evaluate_pairwise_ab_ba(
    prompt: str,
    answer_a: str,
    answer_b: str,
    pairwise_judge_fn,
    *,
    context: str | None = None,
) -> dict:
    """True AB then BA pairwise judging with swapped left/right positions."""
    full_prompt = f"{context}\n{prompt}" if context else prompt
    raw_ab = pairwise_judge_fn(full_prompt, answer_a, answer_b)
    raw_ba = pairwise_judge_fn(full_prompt, answer_b, answer_a)
    side_ab = _normalize_pairwise_choice(raw_ab)
    side_ba = _normalize_pairwise_choice(raw_ba)
    winner_ab = {"left": "A", "right": "B"}.get(side_ab, "tie")
    winner_ba = {"left": "B", "right": "A"}.get(side_ba, "tie")
    if winner_ab == "tie" or winner_ba == "tie":
        order_flip = False
        winner = "tie"
    elif winner_ab != winner_ba:
        order_flip = True
        winner = "tie"
    else:
        order_flip = False
        winner = winner_ab
    promote = winner == "B"
    status = (
        "TIE_ORDER_FLIP"
        if order_flip
        else ("CONFIRMED_B" if winner == "B" else ("CONFIRMED_A" if winner == "A" else "TIE"))
    )
    return {
        "mode": "pairwise_ab_ba",
        "prompt": full_prompt,
        "ab": raw_ab,
        "ba": raw_ba,
        "winner_ab": winner_ab,
        "winner_ba": winner_ba,
        "winner": winner,
        "status": status,
        "promote": promote,
        "verbosity_bias": False,
        "order_flip": order_flip,
        "missing_order": False,
    }


def _normalize_single_judge_result(raw, criteria: list[dict]) -> dict:
    if isinstance(raw, bool):
        pass_rate = 1.0 if raw else 0.0
        raw = {"pass_rate": pass_rate}
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        raw = {"pass_rate": float(raw)}
    if isinstance(raw, dict):
        per_c = raw.get("per_criterion")
        if not isinstance(per_c, dict):
            pass_rate = autoresearch._parse_finite(raw.get("pass_rate", raw.get("score", raw.get("rate"))))
            if pass_rate is None:
                pass_rate = 0.0
            per_c = {
                str(c.get("id", i)): {"verdict": "YES" if pass_rate >= 0.5 else "NO"}
                for i, c in enumerate(criteria)
                if isinstance(c, dict)
            }
        return {
            "judge": str(raw.get("judge") or raw.get("judge_model") or "single_answer_judge"),
            "per_criterion": per_c,
            "usage": raw.get("usage") if isinstance(raw.get("usage"), dict) else {},
            "pass_rate": autoresearch._parse_finite(raw.get("pass_rate", raw.get("score"))) or 0.0,
        }
    return {
        "judge": "single_answer_judge",
        "per_criterion": {},
        "usage": {},
        "pass_rate": 0.0,
    }


def score_trial_dual(
    trial: dict,
    scenario: dict,
    eval_model: str,
    *,
    hard_probes_fn=None,
    judge_fn=None,
) -> dict:
    opened = trial.get("opened_files") or []
    is_sandbox = scenario.get("mode", "qa") == "sandbox"
    probes = hard_probes_fn(trial) if hard_probes_fn is not None else {}

    state: dict = {
        "task_context": scenario["context"],
        "candidate_answer": trial["final_text"],
    }
    if is_sandbox:
        state["opened_files"] = sorted(opened)
    if probes:
        state["deterministic_probes"] = probes

    d_res = decision_judge.score_with_group_decision(state, scenario["criteria"])
    if judge_fn is not None:
        prompt_text = f"{scenario['context']}\n{scenario.get('prompt', '')}"
        answer_text = trial["final_text"]
        raw_judge = None
        try:
            sig = inspect.signature(judge_fn)
            positional = [
                p
                for p in sig.parameters.values()
                if p.kind
                in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
            has_varargs = any(
                p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values()
            )
            if has_varargs or len(positional) >= 3:
                raw_judge = judge_fn(prompt_text, answer_text, scenario)
            elif len(positional) == 2:
                raw_judge = judge_fn(prompt_text, answer_text)
            elif len(positional) == 1:
                raw_judge = judge_fn(answer_text)
            else:
                raw_judge = judge_fn()
        except (TypeError, ValueError):
            raw_judge = judge_fn(prompt_text, answer_text)
        l_res = _normalize_single_judge_result(raw_judge, scenario["criteria"])
    else:
        l_res = decision_judge.score_with_cross_llm_atomic(
            answer_text=trial["final_text"],
            task_context=scenario["context"],
            criteria=scenario["criteria"],
            eval_model=eval_model,
            opened_files=opened if is_sandbox else None,
        )

    per_c = dict(l_res["per_criterion"])
    if isinstance(probes.get("criterion_overrides"), dict):
        for cid, detail in probes["criterion_overrides"].items():
            if cid in per_c:
                per_c[cid] = detail

    yes_cnt = sum(1 for v in per_c.values() if v.get("verdict") == "YES")
    total = len(scenario["criteria"])
    score = round(yes_cnt / total, 4) if total else 0.0
    l_gated = dict(l_res)
    l_gated["per_criterion"] = per_c
    l_gated["yes_count"] = yes_cnt
    l_gated["pass_rate"] = score
    cmp_res = decision_judge.compare_judges(d_res, l_gated)

    raw_nc = probes.get("negative_control_score", probes.get("negative_control"))
    if isinstance(raw_nc, dict):
        raw_nc = raw_nc.get("median_score", raw_nc.get("mean_score", raw_nc.get("score")))
    nc_val = autoresearch._parse_finite(raw_nc)
    probe_gain = False
    for gain_key in ("objective_probe_gain", "probe_gain"):
        raw_gain = probes.get(gain_key)
        if raw_gain is True:
            probe_gain = True
            break
        gain_num = autoresearch._parse_finite(raw_gain)
        if gain_num is not None and gain_num > 0:
            probe_gain = True
            break

    raw_failed = probes.get("negative_control_failed")
    if raw_failed is None:
        raw_failed = trial.get("negative_control_failed", False)
    negative_control_failed = raw_failed is True

    return {
        "score": score,
        "decision_pass_rate": d_res["pass_rate"],
        "per_criterion": per_c,
        "decision_per_criterion": d_res["per_criterion"],
        "decision_usage": d_res["usage"],
        "judge_model": l_res["judge"],
        "judge_usage": l_res["usage"],
        "judge_mode": "order_repeat_consistency",
        "mode": "order_repeat_consistency",
        "probes": probes,
        "negative_control_score": nc_val,
        "negative_control_failed": negative_control_failed,
        "objective_probe_gain": probe_gain,
        "compare": cmp_res,
    }


def _raw_negative_control_score_present(raw) -> bool:
    if raw is None:
        return False
    if isinstance(raw, bool):
        return raw is True
    if isinstance(raw, str):
        return bool(raw.strip())
    if isinstance(raw, (list, tuple, set, frozenset, dict)):
        return bool(raw)
    return True


def _negative_control_score_value(container: dict) -> float | None:
    if not isinstance(container, dict):
        return None
    for key in ("negative_control_score", "negative_control"):
        if key not in container:
            continue
        raw = container.get(key)
        if isinstance(raw, dict):
            for sub in ("median_score", "mean_score", "score", "pass_rate"):
                val = autoresearch._parse_finite(raw.get(sub))
                if val is not None:
                    return val
        else:
            val = autoresearch._parse_finite(raw)
            if val is not None:
                return val
    return None


def _has_real_negative_control_signal(container) -> bool:
    """Distinguish real negative-control evidence from empty internal placeholders."""
    if not isinstance(container, dict):
        return False
    if container.get("negative_control_signal") is True:
        return True
    for key in ("negative_control_score", "negative_control"):
        if key in container and _raw_negative_control_score_present(container.get(key)):
            return True
    if (
        container.get("negative_control_failed") is True
        or container.get("negative_control_regression") is True
    ):
        return True
    if container.get("negative_control_missing_evidence") is True:
        return True
    if container.get("negative_control_complete") is True:
        return True
    if container.get("negative_control_required") is True:
        return True
    raw_valid = container.get("negative_control_valid_trials")
    if (
        isinstance(raw_valid, (int, float))
        and not isinstance(raw_valid, bool)
        and raw_valid > 0
    ):
        return True
    raw_trials = container.get("negative_control_trials")
    if isinstance(raw_trials, (list, tuple, set, frozenset, dict)) and len(raw_trials) > 0:
        return True
    if (
        isinstance(raw_trials, (int, float))
        and not isinstance(raw_trials, bool)
        and raw_trials > 0
    ):
        if container.get("negative_control_signal") is False:
            pass
        else:
            placeholder = (
                container.get("negative_control_score") is None
                and container.get("negative_control") is None
                and container.get("negative_control_failed") is not True
                and isinstance(raw_valid, (int, float))
                and not isinstance(raw_valid, bool)
                and raw_valid == 0
                and container.get("negative_control_complete") is False
            )
            if not placeholder:
                return True
    for nested_key in ("trials", "trial_results"):
        nested = container.get(nested_key)
        if isinstance(nested, (list, tuple)):
            for item in nested:
                if _has_real_negative_control_signal(item):
                    return True
                if isinstance(item, dict):
                    for sub_key in ("scored", "probes"):
                        if _has_real_negative_control_signal(item.get(sub_key)):
                            return True
    return False


def _negative_control_cell_complete(cell: dict | None, expected_n: int) -> bool:
    if not isinstance(cell, dict):
        return False
    if cell.get("negative_control_failed") is True or cell.get("negative_control_regression") is True:
        return False
    if cell.get("negative_control_missing_evidence") is True:
        return False
    if "negative_control_complete" in cell and cell.get("negative_control_complete") is not True:
        return False
    if _negative_control_score_value(cell) is None:
        return False
    has_sequence_meta = any(
        key in cell
        for key in (
            "negative_control_complete",
            "negative_control_trials",
            "negative_control_valid_trials",
        )
    )
    if not has_sequence_meta:
        # Legacy/synthetic cell with only an aggregate score and no sequence metadata.
        return True
    raw_trials = cell.get("negative_control_trials")
    raw_valid = cell.get("negative_control_valid_trials")
    if isinstance(raw_trials, (list, tuple)):
        if len(raw_trials) != expected_n:
            return False
        for item in raw_trials:
            if isinstance(item, dict):
                if item.get("negative_control_failed") is True:
                    return False
                if _negative_control_score_value(item) is None:
                    return False
            elif autoresearch._parse_finite(item) is None:
                return False
        if raw_valid is not None:
            if isinstance(raw_valid, bool) or not isinstance(raw_valid, (int, float)):
                return False
            if int(raw_valid) != expected_n:
                return False
        return True
    if raw_trials is not None:
        if isinstance(raw_trials, bool) or not isinstance(raw_trials, (int, float)):
            return False
        if int(raw_trials) != expected_n:
            return False
    if raw_valid is not None:
        if isinstance(raw_valid, bool) or not isinstance(raw_valid, (int, float)):
            return False
        if int(raw_valid) != expected_n:
            return False
    if raw_trials is None or raw_valid is None:
        return cell.get("negative_control_complete") is True
    return True


def _blinding_fixture_inputs(fixture_dir: Path | None) -> tuple[list[str], list[str]]:
    # Unified fail-closed precheck: reject root/descendant symlinks (including
    # dangling/internal links) and any root escape before collecting paths.
    entries = harness.validate_fixture_tree(fixture_dir)
    blinding_paths = [rel for rel, _name in entries]
    blinding_names = [name for _rel, name in entries]
    return blinding_paths, blinding_names


def _check_eval_blinding_or_raise(
    scenario: dict,
    system_prompt: str,
    *,
    fixture_dir: Path | None,
    allowed_domain_terms=None,
    trusted_documents=None,
) -> dict:
    blinding_paths, blinding_names = _blinding_fixture_inputs(fixture_dir)
    terms = allowed_domain_terms
    if terms is None:
        terms = scenario.get("allowed_domain_terms", scenario.get("allowed_terms"))
    if trusted_documents is None:
        trusted_documents = scenario.get("trusted_documents")
    # Candidate system prompt and appended task prompt are independently
    # untrusted inputs. Never concatenate them or grant header-based doc trust.
    blinding = autoresearch.check_eval_blinding(
        workspace_paths=blinding_paths,
        filenames=blinding_names,
        prompt=scenario.get("prompt", ""),
        candidate_prompt=system_prompt,
        allowed_domain_terms=terms,
        trusted_documents=trusted_documents,
    )
    if not blinding["ok"]:
        raise ValueError(
            f"eval blinding violation in scenario {scenario.get('id')!r}: {blinding['reason']}"
        )
    return blinding


def run_ablation_cell(
    scenario: dict,
    cond: str,
    system_prompt: str,
    *,
    model: str,
    n: int = 3,
    fixture_dir: Path | None = None,
    tools: str = "read,ls,find,grep",
    timeout: int = 180,
    hard_probes_fn=None,
    replicates_runner=harness.run_replicates,
    scorer_fn=None,
    order: str | None = None,
    allowed_domain_terms=None,
    max_workers: int | None = None,
    judge_fn=None,
    pairwise_judge_fn=None,
    trusted_documents=None,
) -> dict:
    blinding = _check_eval_blinding_or_raise(
        scenario,
        system_prompt,
        fixture_dir=fixture_dir,
        allowed_domain_terms=allowed_domain_terms,
        trusted_documents=trusted_documents,
    )
    use_scorer = scorer_fn or (
        lambda tr: score_trial_dual(
            tr, scenario, model, hard_probes_fn=hard_probes_fn, judge_fn=judge_fn
        )
    )
    replicate_workers = (
        min(3, max(1, n)) if max_workers is None else max(1, int(max_workers))
    )
    agg = replicates_runner(
        model=model,
        system_prompt=system_prompt,
        user_prompt=scenario["prompt"],
        n=n,
        mode=scenario.get("mode", "qa"),
        fixture_dir=fixture_dir if scenario.get("mode", "qa") == "sandbox" else None,
        tools=tools,
        timeout=timeout,
        max_workers=replicate_workers,
        scorer=use_scorer,
    )
    criterion_failures: dict[str, int] = {}
    for t in agg["trials"]:
        t["candidate_id"] = f"{scenario['id']}_{cond}"
        per_c = (t.get("scored") or {}).get("per_criterion") or {}
        for cid, detail in per_c.items():
            verdict = detail.get("verdict") if isinstance(detail, dict) else ("YES" if detail else "NO")
            if verdict != "YES":
                criterion_failures[cid] = criterion_failures.get(cid, 0) + 1

    c_cmp = c_agr = c_amb = 0
    d_rates = []
    for trial in agg["trials"]:
        scored = trial.get("scored") or {}
        cmp = scored.get("compare") or {}
        c_cmp += int(cmp.get("compared") or 0)
        c_agr += int(cmp.get("agree") or 0)
        c_amb += int(cmp.get("ambiguous") or 0)
        rate = autoresearch._parse_finite(scored.get("decision_pass_rate"))
        if rate is not None:
            d_rates.append(rate)
    agr_rate = round(c_agr / c_cmp, 4) if c_cmp else 0.0
    fails = autoresearch.extract_recurring_failures(agg["trials"], min_occurrences=1)
    summaries = autoresearch.summarize_itt_and_per_protocol(agg["trials"])
    nc_values: list[float] = []
    probe_gain = False
    negative_control_failed = False
    negative_control_signal = False
    for trial in agg["trials"]:
        scored = trial.get("scored") or {}
        sources = (trial, scored, trial.get("probes"), scored.get("probes"))
        for source in sources:
            if not isinstance(source, dict):
                continue
            if source.get("negative_control_failed") is True:
                negative_control_failed = True
                negative_control_signal = True
                break
            if source.get("negative_control_regression") is True:
                negative_control_signal = True
        for source in sources:
            if not isinstance(source, dict):
                continue
            for score_key in ("negative_control_score", "negative_control"):
                if score_key in source and _raw_negative_control_score_present(source.get(score_key)):
                    negative_control_signal = True
            raw_trials = source.get("negative_control_trials")
            if isinstance(raw_trials, (list, tuple, set, frozenset, dict)) and raw_trials:
                negative_control_signal = True
            elif (
                isinstance(raw_trials, (int, float))
                and not isinstance(raw_trials, bool)
                and raw_trials > 0
            ):
                negative_control_signal = True
            if source.get("negative_control_missing_evidence") is True:
                negative_control_signal = True
            raw_nc = source.get("negative_control_score")
            if raw_nc is None:
                raw_nc = source.get("negative_control")
            if isinstance(raw_nc, dict):
                raw_nc = raw_nc.get("median_score", raw_nc.get("mean_score", raw_nc.get("score")))
            nc_val = autoresearch._parse_finite(raw_nc)
            if nc_val is not None:
                nc_values.append(nc_val)
                break
        for source in sources:
            if not isinstance(source, dict):
                continue
            for gain_key in ("objective_probe_gain", "probe_gain"):
                raw_gain = source.get(gain_key)
                if raw_gain is True:
                    probe_gain = True
                    break
                gain_num = autoresearch._parse_finite(raw_gain)
                if gain_num is not None and gain_num > 0:
                    probe_gain = True
                    break
            if probe_gain:
                break
    nc_trial_count = len(agg.get("trials") or [])
    nc_valid_count = len(nc_values)
    expected_nc_trials = max(0, int(n))
    negative_control_complete = (
        nc_trial_count == expected_nc_trials
        and nc_valid_count == expected_nc_trials
        and not negative_control_failed
    )
    if not nc_values:
        scenario_nc = scenario.get("negative_control_score")
        if scenario_nc is not None:
            if _raw_negative_control_score_present(scenario_nc):
                negative_control_signal = True
            nc_val = autoresearch._parse_finite(scenario_nc)
            if nc_val is not None:
                nc_values.append(nc_val)

    return {
        "scenario": scenario["id"],
        "cond": cond,
        "order": order,
        "mode": scenario.get("mode", "qa"),
        "model": model,
        "sys_bytes": len(system_prompt.encode("utf-8")),
        "median_score": agg["median_score"],
        "spread": agg["spread"],
        "decision_median": round(statistics.median(d_rates), 4) if d_rates else 0.0,
        "compared": c_cmp,
        "agreed": c_agr,
        "ambiguous": c_amb,
        "agreement_rate": agr_rate,
        "avg_opened_files": agg["avg_opened_files"],
        "out_of_sandbox_reads": int(agg.get("total_out_of_sandbox_reads") or 0),
        "out_of_sandbox_files": list(agg.get("out_of_sandbox_files") or []),
        "opened_counts": agg["opened_counts"],
        "in_prompt_only_counts": agg.get("in_prompt_only_counts", {}),
        "always_never_opened": agg["always_never_opened"],
        "avg_input_tokens": agg["avg_input_tokens"],
        "avg_total_tokens": agg["avg_total_tokens"],
        "criterion_failures": dict(sorted(criterion_failures.items())),
        "failures": fails,
        "eval_blinding": blinding,
        "itt_summary": summaries["itt_summary"],
        "per_protocol_summary": summaries["per_protocol_summary"],
        "n_dropped": summaries["n_dropped"],
        "n_non_adherent": summaries["n_non_adherent"],
        "negative_control_score": (
            round(statistics.median(nc_values), 4) if nc_values else None
        ),
        "negative_control_failed": negative_control_failed,
        "negative_control_signal": negative_control_signal,
        "negative_control_trials": nc_trial_count,
        "negative_control_valid_trials": nc_valid_count,
        "negative_control_complete": negative_control_complete,
        "objective_probe_gain": probe_gain,
        "judge_mode": "pairwise_ab_ba" if pairwise_judge_fn is not None else "order_repeat_consistency",
        "trial_answers": [t.get("final_text") for t in agg["trials"]],
        "mismatches": [
            {"rep": t["replicate"], "mm": (t.get("scored") or {}).get("compare", {}).get("mismatches")}
            for t in agg["trials"]
            if ((t.get("scored") or {}).get("compare") or {}).get("mismatches")
        ],
    }


def run_ablation_suite(
    scenarios: list[dict],
    protocol: dict,
    run_dir: Path,
    *,
    primary_model: str = "model/primary-a",
    max_workers: int = 3,
    hard_probes_fn=None,
    judge_fn=None,
    pairwise_judge_fn=None,
) -> dict:
    """Freeze protocol, run paired A/B B/A + C cells, write results.tsv/tombstones/raw JSON."""
    run_dir.mkdir(parents=True, exist_ok=True)
    sha = autoresearch.freeze_protocol(protocol, run_dir / "protocol.json")
    tsv_path = run_dir / "results.tsv"
    if tsv_path.exists():
        tsv_path.unlink()

    def _run_cell(sc, cond, prompt_text, order, allowed_terms):
        return run_ablation_cell(
            sc,
            cond,
            prompt_text,
            model=primary_model,
            n=int(protocol.get("replicates_per_cell", 3)),
            fixture_dir=sc.get("fixture_dir"),
            tools=sc.get("tools", "read,ls,find,grep"),
            timeout=int(sc.get("timeout", 180)),
            hard_probes_fn=hard_probes_fn,
            order=order,
            allowed_domain_terms=allowed_terms,
            max_workers=max_workers,
            judge_fn=judge_fn,
            pairwise_judge_fn=pairwise_judge_fn,
            trusted_documents=sc.get("trusted_documents", protocol.get("trusted_documents")),
        )

    def _run_scenario(sc):
        # Preserve the same-arm replicate pool, but complete and score each
        # cell in strict AB (A then B) followed by BA (B then A) order so a
        # slow arm cannot reorder judge observation when scenarios run default
        # concurrency.
        allowed_terms = sc.get("allowed_domain_terms", protocol.get("allowed_domain_terms"))
        conditions = sc["conditions"]
        # Precheck every condition + appended task before running any trial so
        # a later leaking arm cannot execute after an earlier clean arm.
        for _cond, prompt_text in conditions.items():
            _check_eval_blinding_or_raise(
                sc,
                prompt_text,
                fixture_dir=sc.get("fixture_dir"),
                allowed_domain_terms=allowed_terms,
                trusted_documents=sc.get("trusted_documents", protocol.get("trusted_documents")),
            )
        out = []
        for cond in ("A", "B"):
            if cond in conditions:
                out.append(_run_cell(sc, cond, conditions[cond], "AB", allowed_terms))
        for cond in ("B", "A"):
            if cond in conditions:
                out.append(_run_cell(sc, cond, conditions[cond], "BA", allowed_terms))
        for cond, prompt_text in conditions.items():
            if cond not in ("A", "B"):
                out.append(_run_cell(sc, cond, prompt_text, None, allowed_terms))
        return out

    # Real comparison entry: per scenario execute and score AB then BA in
    # order; different scenarios may still run concurrently in independent
    # outer slots and never wait on one another's replicate pools.
    results: list[dict] = []
    workers = max(1, int(max_workers))
    if workers <= 1 or len(scenarios) <= 1:
        for sc in scenarios:
            results.extend(_run_scenario(sc))
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(scenarios))) as ex:
            futs = [ex.submit(_run_scenario, sc) for sc in scenarios]
            for fut in futs:
                results.extend(fut.result())

    results.sort(key=lambda r: (r["scenario"], r["cond"], r.get("order") or ""))
    by_key = {(r["scenario"], r["cond"], r.get("order")): r for r in results}
    base_rule = protocol.get(
        "ratchet_rule", {"mode": "prune", "max_drop": 0.0, "max_spread": 0.0}
    )
    verdicts: dict[str, dict] = {}
    for sc in scenarios:
        sid = sc["id"]
        a_ab = by_key.get((sid, "A", "AB"))
        b_ab = by_key.get((sid, "B", "AB"))
        a_ba = by_key.get((sid, "A", "BA"))
        b_ba = by_key.get((sid, "B", "BA"))
        if a_ab is not None and b_ab is not None:
            forward = {"A": a_ab, "B": b_ab}
            reverse = (
                {"A": a_ba, "B": b_ba}
                if (a_ba is not None and b_ba is not None)
                else None
            )
            paired = autoresearch.evaluate_paired_ab_ba(forward, reverse)
            if pairwise_judge_fn is not None:
                answers_a = list(a_ab.get("trial_answers") or [])
                answers_b = list(b_ab.get("trial_answers") or [])
                pair_samples = [
                    evaluate_pairwise_ab_ba(
                        sc.get("prompt", ""),
                        str(ans_a),
                        str(ans_b),
                        pairwise_judge_fn,
                        context=sc.get("context"),
                    )
                    for ans_a, ans_b in zip(answers_a, answers_b)
                ]
                if pair_samples:
                    b_wins = sum(1 for item in pair_samples if item.get("promote") is True)
                    a_wins = sum(1 for item in pair_samples if item.get("winner") == "A")
                    flips = sum(1 for item in pair_samples if item.get("order_flip") is True)
                    if flips:
                        status = "TIE_ORDER_FLIP"
                        promote = False
                        winner = "tie"
                    elif b_wins > a_wins:
                        status = "CONFIRMED_B"
                        promote = True
                        winner = "B"
                    elif a_wins > b_wins:
                        status = "CONFIRMED_A"
                        promote = False
                        winner = "A"
                    else:
                        status = "TIE"
                        promote = False
                        winner = "tie"
                    paired = {
                        "mode": "pairwise_ab_ba",
                        "status": status,
                        "promote": promote,
                        "winner": winner,
                        "verbosity_bias": False,
                        "order_flip": bool(flips),
                        "missing_order": False,
                        "samples": pair_samples,
                    }
            base_cells = [a_ab] + ([a_ba] if a_ba is not None else [])
            cand_cells = [b_ab] + ([b_ba] if b_ba is not None else [])

            def _avg_field(cells: list[dict], key: str, default=None):
                vals = []
                for cell in cells:
                    val = autoresearch._parse_finite(cell.get(key))
                    if val is not None:
                        vals.append(val)
                if not vals:
                    return default
                return round(sum(vals) / len(vals), 4)

            base_score = _avg_field(base_cells, "median_score")
            cand_score = _avg_field(cand_cells, "median_score")
            base_bytes = int(round(_avg_field(base_cells, "sys_bytes", 0) or 0))
            cand_bytes = int(round(_avg_field(cand_cells, "sys_bytes", 0) or 0))
            base_tokens = _avg_field(base_cells, "avg_total_tokens")
            cand_tokens = _avg_field(cand_cells, "avg_total_tokens")
            explicit_require_nc = bool(
                protocol.get("require_negative_control") is True
                or protocol.get("negative_control_required") is True
                or base_rule.get("require_negative_control") is True
                or base_rule.get("negative_control_required") is True
                or sc.get("require_negative_control") is True
                or sc.get("negative_control_required") is True
            )
            # Any real negative-control signal on either arm/order/trial makes
            # the requirement effective; empty internal placeholders do not.
            effective_require_nc = bool(
                explicit_require_nc
                or any(
                    _has_real_negative_control_signal(cell)
                    for cell in base_cells + cand_cells
                )
            )
            expected_nc_trials = max(0, int(protocol.get("replicates_per_cell", 3)))

            def _complete_nc_cell(cell: dict | None) -> bool:
                return _negative_control_cell_complete(cell, expected_nc_trials)

            base_nc_complete = bool(
                a_ab is not None
                and a_ba is not None
                and all(_complete_nc_cell(cell) for cell in base_cells)
            )
            cand_nc_complete = bool(
                b_ab is not None
                and b_ba is not None
                and all(_complete_nc_cell(cell) for cell in cand_cells)
            )
            if effective_require_nc:
                # Effective requirement: validate complete per-trial evidence
                # across both arms and both orders before any aggregation. A
                # sparse sequence is never averaged from remaining scores.
                base_nc = (
                    _avg_field(base_cells, "negative_control_score")
                    if base_nc_complete
                    else None
                )
                cand_nc = (
                    _avg_field(cand_cells, "negative_control_score")
                    if cand_nc_complete
                    else None
                )
            else:
                base_nc = _avg_field(base_cells, "negative_control_score")
                cand_nc = _avg_field(cand_cells, "negative_control_score")

            base_payload: dict = {"median_score": base_score, "bytes": base_bytes}
            if base_tokens is not None:
                base_payload["avg_total_tokens"] = base_tokens
            if base_nc is not None:
                base_payload["negative_control_score"] = base_nc
            if any(cell.get("negative_control_failed") is True for cell in base_cells):
                base_payload["negative_control_failed"] = True
            if effective_require_nc:
                base_payload["negative_control_required"] = True
                base_payload["negative_control_evidence_complete"] = base_nc_complete
                if not base_nc_complete:
                    base_payload["negative_control_missing_evidence"] = True
            base_summaries = _merge_cell_summaries(base_cells)
            if base_summaries is not None:
                base_payload["itt_summary"] = base_summaries["itt_summary"]
                base_payload["per_protocol_summary"] = base_summaries["per_protocol_summary"]

            merged_failures: dict[str, int] = {}
            for cell in cand_cells:
                for cid, cnt in (cell.get("criterion_failures") or {}).items():
                    merged_failures[cid] = max(merged_failures.get(cid, 0), int(cnt))
            cand_spreads = [
                autoresearch._parse_finite(cell.get("spread")) for cell in cand_cells
            ]
            cand_spread = (
                None
                if not cand_spreads or any(val is None for val in cand_spreads)
                else max(cand_spreads)
            )
            base_out_of_sandbox = sum(
                int(cell.get("out_of_sandbox_reads") or 0) for cell in base_cells
            )
            cand_out_of_sandbox = sum(
                int(cell.get("out_of_sandbox_reads") or 0) for cell in cand_cells
            )
            cand_nc_failed = any(
                cell.get("negative_control_failed") is True for cell in cand_cells
            )
            base_nc_failed = any(
                cell.get("negative_control_failed") is True for cell in base_cells
            )
            cand_payload: dict = {
                "median_score": cand_score,
                "bytes": cand_bytes,
                "spread": cand_spread,
                "mode": b_ab.get("mode"),
                "has_execution_probe": bool(
                    hard_probes_fn is not None or b_ab.get("mode") == "sandbox"
                ),
                "out_of_sandbox_reads": cand_out_of_sandbox,
                "criterion_failures": merged_failures,
                "paired_validation": paired,
                "negative_control_failed": bool(cand_nc_failed or base_nc_failed),
                "objective_probe_gain": any(
                    bool(cell.get("objective_probe_gain")) for cell in cand_cells
                ),
            }
            if effective_require_nc:
                cand_payload["negative_control_required"] = True
                cand_payload["negative_control_evidence_complete"] = cand_nc_complete
                if not cand_nc_complete:
                    cand_payload["negative_control_missing_evidence"] = True
            if cand_tokens is not None:
                cand_payload["avg_total_tokens"] = cand_tokens
            if cand_nc is not None:
                cand_payload["negative_control_score"] = cand_nc
            cand_summaries = _merge_cell_summaries(cand_cells)
            if cand_summaries is not None:
                cand_payload["itt_summary"] = cand_summaries["itt_summary"]
                cand_payload["per_protocol_summary"] = cand_summaries["per_protocol_summary"]

            rule = dict(base_rule)
            rule["require_paired_ab_ba"] = True
            ratchet = autoresearch.decide_ratchet(base_payload, cand_payload, rule)
            rc = by_key.get((sid, "C", None))
            disc = (
                autoresearch.check_discriminative_power(
                    {
                        "median_score": base_score,
                        "out_of_sandbox_reads": base_out_of_sandbox,
                    },
                    {
                        "median_score": cand_score,
                        "out_of_sandbox_reads": cand_out_of_sandbox,
                    },
                    rc,
                )
                if rc is not None
                else None
            )
            verdicts[sid] = {
                "ratchet": ratchet,
                "discriminative_power": disc,
                "paired_validation": paired,
            }
            if ratchet["verdict"] == "DISCARD":
                autoresearch.record_tombstone(
                    run_dir / "tombstones.jsonl",
                    {
                        "iter": f"{sid}_B",
                        "candidate_id": f"{sid}_B",
                        "tombstone_tag": ratchet["tombstone_tag"],
                        "hypothesis": f"candidate {sid}_B ({cand_bytes}B)",
                        "observed_failure": ratchet["reason"],
                        "convert_to_code_hint": ", ".join(merged_failures.keys()),
                    },
                )

        for row in results:
            if row["scenario"] != sid:
                continue
            cond = row["cond"]
            order = row.get("order")
            suffix = f"_{order}" if order else ""
            v = cond
            t_tag = ""
            if cond == "B" and sid in verdicts:
                v = verdicts[sid]["ratchet"]["verdict"]
                t_tag = verdicts[sid]["ratchet"]["tombstone_tag"]
            autoresearch.append_results_tsv(
                tsv_path,
                {
                    "iter": f"{sid}_{cond}{suffix}",
                    "candidate_id": f"{sid}_{cond}{suffix}",
                    "parent_id": f"{sid}_A" if cond != "A" else "base",
                    "mutation_summary": f"{sid} cond={cond} order={order or '-'}",
                    "bytes": row["sys_bytes"],
                    "median_score": row["median_score"],
                    "spread": row["spread"],
                    "decision_agreement": row["agreement_rate"],
                    "avg_opened_files": row["avg_opened_files"],
                    "never_opened_count": len(row["always_never_opened"]),
                    "avg_input_tokens": row["avg_input_tokens"],
                    "verdict": v,
                    "tombstone_tag": t_tag,
                    "protocol_sha256": sha[:12],
                },
            )

    total_cmp = sum(r["compared"] for r in results)
    total_agr = sum(r["agreed"] for r in results)
    total_amb = sum(r["ambiguous"] for r in results)
    out = {
        "protocol_sha256": sha,
        "total_compared": total_cmp,
        "total_agreed": total_agr,
        "total_ambiguous": total_amb,
        "agreement_rate": round(total_agr / total_cmp, 4) if total_cmp else 0.0,
        "judge_mode": "pairwise_ab_ba" if pairwise_judge_fn is not None else "order_repeat_consistency",
        "verdicts": verdicts,
        "results": results,
    }
    (run_dir / "raw_ablation.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return out
