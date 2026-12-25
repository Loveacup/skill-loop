#!/usr/bin/env python3
"""Reusable declarative ablation & AutoResearch runner (eliminates copy-pasted ring scripts)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import statistics

import autoresearch
import decision_judge
import harness


def score_trial_dual(
    trial: dict,
    scenario: dict,
    eval_model: str,
    *,
    hard_probes_fn=None,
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

    return {
        "score": score,
        "decision_pass_rate": d_res["pass_rate"],
        "per_criterion": per_c,
        "decision_per_criterion": d_res["per_criterion"],
        "decision_usage": d_res["usage"],
        "judge_model": l_res["judge"],
        "judge_usage": l_res["usage"],
        "probes": probes,
        "compare": cmp_res,
    }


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
) -> dict:
    use_scorer = scorer_fn or (
        lambda tr: score_trial_dual(tr, scenario, model, hard_probes_fn=hard_probes_fn)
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
        max_workers=min(3, max(1, n)),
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

    c_cmp = sum(t["scored"]["compare"]["compared"] for t in agg["trials"])
    c_agr = sum(t["scored"]["compare"]["agree"] for t in agg["trials"])
    c_amb = sum(t["scored"]["compare"]["ambiguous"] for t in agg["trials"])
    agr_rate = round(c_agr / c_cmp, 4) if c_cmp else 0.0
    d_rates = [t["scored"]["decision_pass_rate"] for t in agg["trials"]]
    fails = autoresearch.extract_recurring_failures(agg["trials"], min_occurrences=1)

    return {
        "scenario": scenario["id"],
        "cond": cond,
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
        "always_never_opened": agg["always_never_opened"],
        "avg_input_tokens": agg["avg_input_tokens"],
        "avg_total_tokens": agg["avg_total_tokens"],
        "criterion_failures": dict(sorted(criterion_failures.items())),
        "failures": fails,
        "mismatches": [
            {"rep": t["replicate"], "mm": t["scored"]["compare"]["mismatches"]}
            for t in agg["trials"]
            if t["scored"]["compare"]["mismatches"]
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
) -> dict:
    """Freeze protocol, run A/B/C cells, write results.tsv/tombstones/raw JSON, diagnose ceilings."""
    run_dir.mkdir(parents=True, exist_ok=True)
    sha = autoresearch.freeze_protocol(protocol, run_dir / "protocol.json")
    tsv_path = run_dir / "results.tsv"
    if tsv_path.exists():
        tsv_path.unlink()

    jobs = []
    for sc in scenarios:
        for cond, prompt_text in sc["conditions"].items():
            jobs.append((sc, cond, prompt_text))

    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = [
            ex.submit(
                run_ablation_cell,
                sc,
                cond,
                prompt_text,
                model=primary_model,
                n=int(protocol.get("replicates_per_cell", 3)),
                fixture_dir=sc.get("fixture_dir"),
                tools=sc.get("tools", "read,ls,find,grep"),
                timeout=int(sc.get("timeout", 180)),
                hard_probes_fn=hard_probes_fn,
            )
            for sc, cond, prompt_text in jobs
        ]
        for fut in as_completed(futs):
            results.append(fut.result())

    results.sort(key=lambda r: (r["scenario"], r["cond"]))
    by_key = {(r["scenario"], r["cond"]): r for r in results}
    rule = protocol.get("ratchet_rule", {"mode": "prune", "max_drop": 0.0, "max_spread": 0.0})
    verdicts: dict[str, dict] = {}
    for sc in scenarios:
        sid = sc["id"]
        if (sid, "A") in by_key and (sid, "B") in by_key:
            ra, rb = by_key[(sid, "A")], by_key[(sid, "B")]
            ratchet = autoresearch.decide_ratchet(
                {"median_score": ra["median_score"], "bytes": ra["sys_bytes"]},
                {
                    "median_score": rb["median_score"],
                    "bytes": rb["sys_bytes"],
                    "spread": rb["spread"],
                    "mode": rb.get("mode"),
                    "has_execution_probe": bool(hard_probes_fn is not None or rb.get("mode") == "sandbox"),
                    "out_of_sandbox_reads": int(rb.get("out_of_sandbox_reads") or 0),
                    "criterion_failures": rb["criterion_failures"],
                },
                rule,
            )
            disc = (
                autoresearch.check_discriminative_power(ra, rb, by_key[(sid, "C")])
                if (sid, "C") in by_key
                else None
            )
            verdicts[sid] = {"ratchet": ratchet, "discriminative_power": disc}
            if ratchet["verdict"] == "DISCARD":
                autoresearch.record_tombstone(
                    run_dir / "tombstones.jsonl",
                    {
                        "iter": f"{sid}_B",
                        "candidate_id": f"{sid}_B",
                        "tombstone_tag": ratchet["tombstone_tag"],
                        "hypothesis": f"candidate {sid}_B ({rb['sys_bytes']}B)",
                        "observed_failure": ratchet["reason"],
                        "convert_to_code_hint": ", ".join(rb["criterion_failures"].keys()),
                    },
                )
        for cond in sorted(sc["conditions"].keys()):
            row = by_key[(sid, cond)]
            v = verdicts[sid]["ratchet"]["verdict"] if (cond == "B" and sid in verdicts) else cond
            t_tag = verdicts[sid]["ratchet"]["tombstone_tag"] if (cond == "B" and sid in verdicts) else ""
            autoresearch.append_results_tsv(
                tsv_path,
                {
                    "iter": f"{sid}_{cond}",
                    "candidate_id": f"{sid}_{cond}",
                    "parent_id": f"{sid}_A" if cond != "A" else "base",
                    "mutation_summary": f"{sid} cond={cond}",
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
        "verdicts": verdicts,
        "results": results,
    }
    (run_dir / "raw_ablation.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return out
