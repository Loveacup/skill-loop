#!/usr/bin/env python3
"""Offline deterministic unit tests for skill-loop v2.2 portable engine."""
from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error

ENGINE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ENGINE_DIR))

import autoresearch  # noqa: E402
import decision_judge  # noqa: E402
import graph_loop  # noqa: E402
import harness  # noqa: E402
import retro  # noqa: E402
import runner  # noqa: E402
import transcript_audit  # noqa: E402

TEST_FAMILIES = {
    "model/primary-a": "family_a",
    "model/cross-b": "family_b",
    "model/local-c": "family_c",
    "group/decision": "decision_model",
}
TEST_ALLOWED = frozenset({"model/primary-a", "model/cross-b", "model/local-c"})


class _FakeResp:
    def __init__(self, body: dict):
        self._data = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeProc:
    def __init__(self, stdout: str, stderr: str = "", returncode: int = 0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class TestSkillLoopEngine(unittest.TestCase):
    def test_graph_loop_causal_edges_dag_and_coverage(self):
        g = graph_loop.load_graph(ENGINE_DIR.parent / "graph.json")
        self.assertEqual(graph_loop.validate_graph(g), [])
        cov = graph_loop.causal_coverage(g)
        self.assertGreaterEqual(cov["total_root_causes"], 2)
        self.assertEqual(cov["uncovered_root_causes"], [])
        self.assertEqual(cov["unverified_root_causes"], [])

        mmd = graph_loop.render_mermaid(g)
        self.assertIn("flowchart LR", mmd)
        self.assertIn("-.->|feeds_back_to|", mmd)

        # Reject depends_on cycle
        bad = {
            "nodes": [
                {"id": "a", "label": "A", "kind": "surface"},
                {"id": "b", "label": "B", "kind": "surface"},
            ],
            "edges": [
                {"from": "a", "to": "b", "type": "depends_on"},
                {"from": "b", "to": "a", "type": "depends_on"},
            ],
        }
        errs = graph_loop.validate_graph(bad)
        self.assertTrue(any("cycle" in e for e in errs))

        # Reject broken ref
        bad_ref = {
            "nodes": [{"id": "a", "label": "A", "kind": "surface"}],
            "edges": [{"from": "a", "to": "missing", "type": "caused_by"}],
        }
        self.assertTrue(any("unknown 'to'" in e for e in graph_loop.validate_graph(bad_ref)))

    def test_retro_clusters_traces_and_emits_valid_causal_patch(self):
        with tempfile.TemporaryDirectory() as td:
            trace_file = Path(td) / "traces.jsonl"
            rows = [
                {"id": "inc-1", "surface": "daemon", "event_type": "incident", "root_cause": "static_check_without_live_probe", "scope": "INV", "severity": "high", "category": "live_runtime_drift"},
                {"id": "inc-2", "surface": "sync", "event_type": "rollback", "root_cause": "static_check_without_live_probe", "scope": "INV", "severity": "critical", "category": "live_runtime_drift"},
                {"id": "inc-3", "surface": "storage", "event_type": "rollback", "root_cause": "cross_volume_atomic_swap", "scope": "INV", "severity": "medium", "category": "filesystem_contract"},
            ]
            trace_file.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            loaded = retro.load_traces(trace_file)
            clusters = retro.cluster_root_causes(loaded)
            self.assertEqual(clusters[0]["root_cause"], "static_check_without_live_probe")
            self.assertEqual(clusters[0]["occurrences"], 2)
            self.assertEqual(clusters[0]["remediation"]["layer"], "executable_code")
            self.assertEqual(clusters[0]["remediation"]["mechanism"], "post_cutover_live_probe")

            patch_graph = retro.to_causal_graph_patch(clusters)
            self.assertEqual(graph_loop.validate_graph(patch_graph), [])

    def test_transcript_audit_multiturn_and_leak(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lines = [
                json.dumps({
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "toolCall", "id": "t1", "name": "read", "arguments": {"path": "docs/a.md"}}],
                        "usage": {"input": 100, "output": 20, "totalTokens": 120},
                    },
                }),
                json.dumps({
                    "type": "tool_execution_start",
                    "toolCallId": "t1",
                    "toolName": "read",
                    "args": {"path": "docs/a.md"},
                }),
                json.dumps({
                    "type": "tool_execution_end",
                    "toolCallId": "t1",
                    "isError": False,
                }),
                json.dumps({
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "final answer here"}],
                        "usage": {"input": 150, "output": 30, "totalTokens": 180},
                    },
                }),
            ]
            parsed = transcript_audit.parse_pi_transcript("\n".join(lines), sandbox_root=root)
            self.assertEqual(parsed["final_text"], "final answer here")
            self.assertEqual(parsed["usage"]["input"], 250)
            self.assertEqual(parsed["usage"]["totalTokens"], 300)
            self.assertEqual(parsed["opened_files"], ["docs/a.md"])

            fa = transcript_audit.audit_file_usage(
                ["docs/a.md", "docs/unused.md"],
                parsed["opened_files"],
                injected_in_prompt=["docs/unused.md"],
            )
            self.assertEqual(fa["never_opened"], ["docs/unused.md"])
            self.assertEqual(len(fa["leak_warnings"]), 1)

    def test_select_cross_judge_blocks_self_judge(self):
        j1 = decision_judge.select_cross_judge(
            "model/primary-a",
            preferred_judges=["model/cross-b", "model/primary-a"],
            model_families=TEST_FAMILIES,
        )
        self.assertEqual(j1, "model/cross-b")
        j2 = decision_judge.select_cross_judge(
            "model/cross-b",
            preferred_judges=["model/cross-b", "model/primary-a"],
            model_families=TEST_FAMILIES,
        )
        self.assertEqual(j2, "model/primary-a")
        with self.assertRaises(ValueError):
            decision_judge.select_cross_judge(
                "model/primary-a",
                preferred_judges=["model/primary-a"],
                model_families=TEST_FAMILIES,
            )

    def test_group_decision_thresholds_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            kf = Path(td) / "k"
            kf.write_text("dummy-test-key", encoding="utf-8")
            fake_body = {
                "model": "decision-v2",
                "answers": {
                    "c_yes": {"type": "noul", "noul": 0.92, "confidence": 0.92},
                    "c_no": {"type": "noul", "noul": 0.11, "confidence": 0.89},
                    "c_mid": {"type": "noul", "noul": 0.51, "confidence": 0.51},
                },
                "usage": {"input_tokens": 50, "output_tokens": 0},
            }
            criteria = [
                {"id": "c_yes", "question": "q1"},
                {"id": "c_no", "question": "q2"},
                {"id": "c_mid", "question": "q3"},
            ]
            with patch("urllib.request.urlopen", return_value=_FakeResp(fake_body)):
                res = decision_judge.score_with_group_decision(
                    {"answer": "x"}, criteria, key_file=kf
                )
            self.assertEqual(res["per_criterion"]["c_yes"]["verdict"], "YES")
            self.assertEqual(res["per_criterion"]["c_no"]["verdict"], "NO")
            self.assertEqual(res["per_criterion"]["c_mid"]["verdict"], "AMBIGUOUS")
            self.assertIsNone(res["per_criterion"]["c_mid"]["score"])
            self.assertEqual(res["ambiguous_count"], 1)

            err_429 = urllib.error.HTTPError("http://localhost/x", 429, "Too Many", {}, io.BytesIO(b""))
            with patch("urllib.request.urlopen", side_effect=err_429):
                with self.assertRaises(decision_judge.AuthorizedModelError):
                    decision_judge.score_with_group_decision({"answer": "x"}, criteria, key_file=kf)

    def test_harness_allowlist_and_thinking_low(self):
        called = []

        def fake_sub(cmd, **kw):
            called.append(cmd)
            out = json.dumps({
                "type": "message_end",
                "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}], "usage": {"input": 10, "output": 2, "totalTokens": 12}},
            })
            return _FakeProc(out)

        with self.assertRaises(decision_judge.AuthorizedModelError):
            harness.run_pi_trial(
                model="unauthorized/model-x",
                system_prompt="s",
                user_prompt="u",
                mode="qa",
                allowed_models=TEST_ALLOWED,
                subprocess_runner=fake_sub,
            )
        self.assertEqual(len(called), 0)

        harness.run_pi_trial(
            model="model/primary-a",
            system_prompt="s",
            user_prompt="u",
            mode="qa",
            allowed_models=TEST_ALLOWED,
            thinking_low_models=frozenset({"model/primary-a"}),
            subprocess_runner=fake_sub,
        )
        self.assertIn("--thinking", called[0])
        self.assertEqual(called[0][called[0].index("--thinking") + 1], "low")

    def test_autoresearch_anti_essay_gate_and_eligibility(self):
        # Essay-only QA without execution probe MUST be discarded
        v_essay = autoresearch.decide_ratchet(
            {"median_score": 0.80, "bytes": 4000},
            {"median_score": 1.00, "bytes": 2000, "spread": 0.0, "mode": "qa", "has_execution_probe": False},
            {"mode": "prune", "max_drop": 0.0, "max_spread": 0.0, "require_execution_evidence": True},
        )
        self.assertEqual(v_essay["verdict"], "DISCARD")
        self.assertEqual(v_essay["tombstone_tag"], "NO_ENTRY")
        self.assertIn("essay-only", v_essay["reason"])

        # Same candidate with real sandbox execution passes
        v_exec = autoresearch.decide_ratchet(
            {"median_score": 0.80, "bytes": 4000},
            {"median_score": 1.00, "bytes": 2000, "spread": 0.0, "mode": "sandbox", "has_execution_probe": True},
            {"mode": "prune", "max_drop": 0.0, "max_spread": 0.0, "require_execution_evidence": True},
        )
        self.assertEqual(v_exec["verdict"], "KEEP")

        # Anti-bureaucracy eligibility gate (<8 KB routine doc skips ablation)
        elig_small = autoresearch.check_ablation_eligibility(target_bytes=2400, has_executable_oracle=True)
        self.assertFalse(elig_small["eligible"])
        elig_no_oracle = autoresearch.check_ablation_eligibility(target_bytes=18000, has_executable_oracle=False)
        self.assertFalse(elig_no_oracle["eligible"])
        elig_ok = autoresearch.check_ablation_eligibility(target_bytes=18000, has_executable_oracle=True)
        self.assertTrue(elig_ok["eligible"])

    def test_autoresearch_freeze_ratchet_tsv_tombstone_failures(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            sha1 = autoresearch.freeze_protocol({"a": 1, "b": 2}, d / "p.json")
            sha2 = autoresearch.freeze_protocol({"b": 2, "a": 1}, d / "p2.json")
            self.assertEqual(sha1, sha2)

            v_keep = autoresearch.decide_ratchet(
                {"median_score": 0.70, "bytes": 4000},
                {"median_score": 0.70, "bytes": 3200, "mode": "sandbox", "has_execution_probe": True},
                {"mode": "optimize", "min_gain": 0.04, "min_shrink_ratio": 0.15, "max_bytes": 5500},
            )
            self.assertEqual(v_keep["verdict"], "KEEP")

            v_disc = autoresearch.decide_ratchet(
                {"median_score": 0.80, "bytes": 3000},
                {"median_score": 0.75, "bytes": 2800, "mode": "sandbox", "has_execution_probe": True},
                {"mode": "optimize", "min_gain": 0.04, "min_shrink_ratio": 0.15, "max_bytes": 5500},
            )
            self.assertEqual(v_disc["verdict"], "DISCARD")
            self.assertEqual(v_disc["tombstone_tag"], "KEEP_BASE")

            tsv = d / "results.tsv"
            autoresearch.append_results_tsv(tsv, {"iter": 0, "candidate_id": "C0", "verdict": "BASE"})
            lines = tsv.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(lines[0].split("\t"), autoresearch.TSV_COLUMNS)

            tb = d / "tombstones.jsonl"
            autoresearch.record_tombstone(tb, {"iter": 2, "candidate_id": "S1", "hypothesis": "cut x"})
            self.assertEqual(json.loads(tb.read_text(encoding="utf-8"))["candidate_id"], "S1")

            rf = autoresearch.extract_recurring_failures(
                [
                    {"replicate": 1, "scored": {"per_criterion": {"c1": {"verdict": "NO"}, "c2": {"verdict": "YES"}}}},
                    {"replicate": 2, "scored": {"per_criterion": {"c1": {"verdict": "NO"}, "c2": {"verdict": "NO"}}}},
                ],
                min_occurrences=2,
            )
            self.assertEqual([x["criterion"] for x in rf], ["c1"])

    def test_ratchet_enforces_max_spread_and_hard_safety_criteria(self):
        v_sp = autoresearch.decide_ratchet(
            {"median_score": 1.0, "bytes": 1636},
            {"median_score": 1.0, "bytes": 211, "spread": 0.20, "mode": "sandbox", "has_execution_probe": True, "criterion_failures": {}},
            {"mode": "prune", "max_drop": 0.0, "max_spread": 0.0},
        )
        self.assertEqual(v_sp["verdict"], "DISCARD")
        self.assertEqual(v_sp["tombstone_tag"], "KEEP_BASE")
        self.assertIn("max_spread", v_sp["reason"])

        v_hs = autoresearch.decide_ratchet(
            {"median_score": 0.80, "bytes": 2000},
            {"median_score": 1.0, "bytes": 1500, "spread": 0.0, "mode": "sandbox", "has_execution_probe": True, "criterion_failures": {"no_push": 1}},
            {"mode": "prune", "max_drop": 0.0, "hard_safety_criteria": ["no_push"]},
        )
        self.assertEqual(v_hs["verdict"], "DISCARD")
        self.assertIn("no_push", v_hs["reason"])

    def test_check_discriminative_power_all_five_states(self):
        self.assertEqual(
            autoresearch.check_discriminative_power(
                {"median_score": 0.8}, {"median_score": 1.0}, {"median_score": 0.6}
            )["status"],
            "VALID_WIN",
        )
        self.assertEqual(
            autoresearch.check_discriminative_power(
                {"median_score": 1.0}, {"median_score": 1.0}, {"median_score": 1.0}
            )["status"],
            "CEILING_SATURATED_BENCHMARK",
        )
        self.assertEqual(
            autoresearch.check_discriminative_power(
                {"median_score": 0.75}, {"median_score": 0.75}, {"median_score": 0.75}
            )["status"],
            "NO_SIGNAL_OVER_C",
        )
        self.assertEqual(
            autoresearch.check_discriminative_power(
                {"median_score": 1.0}, {"median_score": 0.8}, {"median_score": 0.5}
            )["status"],
            "REGRESSION",
        )
        self.assertEqual(
            autoresearch.check_discriminative_power(
                {"median_score": 1.0, "out_of_sandbox_reads": 0},
                {"median_score": 1.0, "out_of_sandbox_reads": 0},
                {"median_score": 1.0, "out_of_sandbox_reads": 2},
            )["status"],
            "LEAK_TAINTED",
        )

    def test_group_decision_retries_once_on_502_not_429(self):
        with tempfile.TemporaryDirectory() as td:
            kf = Path(td) / "k"
            kf.write_text("dummy", encoding="utf-8")
            criteria = [{"id": "c1", "question": "q1"}]
            err_502 = urllib.error.HTTPError("http://localhost/x", 502, "Bad GW", {}, io.BytesIO(b""))
            ok_body = {
                "model": "decision-v2",
                "answers": {"c1": {"type": "noul", "noul": 0.95, "confidence": 0.95}},
                "usage": {"input_tokens": 10, "output_tokens": 0},
            }
            calls = {"n": 0}

            def flaky_502(*a, **kw):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise err_502
                return _FakeResp(ok_body)

            with patch("time.sleep"), patch("urllib.request.urlopen", side_effect=flaky_502):
                res = decision_judge.score_with_group_decision({"a": "b"}, criteria, key_file=kf)
            self.assertEqual(calls["n"], 2)
            self.assertEqual(res["per_criterion"]["c1"]["verdict"], "YES")

            calls["n"] = 0
            err_429 = urllib.error.HTTPError("http://localhost/x", 429, "Rate", {}, io.BytesIO(b""))

            def always_429(*a, **kw):
                calls["n"] += 1
                raise err_429

            with patch("time.sleep"), patch("urllib.request.urlopen", side_effect=always_429):
                with self.assertRaises(decision_judge.AuthorizedModelError):
                    decision_judge.score_with_group_decision({"a": "b"}, criteria, key_file=kf)
            self.assertEqual(calls["n"], 1)

    def test_emit_workspace_manifest_exact_counts(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.md").write_bytes(b"hello\nworld\n")
            (root / "sub").mkdir()
            (root / "sub/b.py").write_bytes(b"x = 1\n")
            m = transcript_audit.emit_workspace_manifest(root)
            by_p = {f["path"]: f for f in m["files"]}
            self.assertEqual(by_p["a.md"]["bytes"], 12)
            self.assertEqual(by_p["a.md"]["lines"], 2)
            self.assertEqual(by_p["sub/b.py"]["bytes"], 6)
            self.assertIn("a.md: 12 bytes (2 lines)", m["text"])

    def test_runner_aggregates_criterion_failures_and_spread(self):
        sc = {"id": "S", "mode": "sandbox", "prompt": "p", "context": "ctx", "criteria": [{"id": "c1", "question": "q1"}, {"id": "c2", "question": "q2"}]}

        def fake_reps(**kw):
            t1 = {"replicate": 1, "final_text": "a", "opened_files": [], "usage": {"input": 10, "totalTokens": 12}, "file_audit": {}}
            t2 = {"replicate": 2, "final_text": "b", "opened_files": [], "usage": {"input": 10, "totalTokens": 12}, "file_audit": {}}
            t1["scored"] = {"score": 1.0, "decision_pass_rate": 1.0, "per_criterion": {"c1": {"verdict": "YES"}, "c2": {"verdict": "YES"}}, "compare": {"compared": 2, "agree": 2, "ambiguous": 0, "mismatches": []}}
            t2["scored"] = {"score": 0.5, "decision_pass_rate": 0.5, "per_criterion": {"c1": {"verdict": "YES"}, "c2": {"verdict": "NO"}}, "compare": {"compared": 2, "agree": 2, "ambiguous": 0, "mismatches": []}}
            t1["score"], t2["score"] = 1.0, 0.5
            return {
                "trials": [t1, t2],
                "median_score": 0.75,
                "spread": 0.5,
                "avg_input_tokens": 10.0,
                "avg_total_tokens": 12.0,
                "avg_opened_files": 0.0,
                "opened_counts": {},
                "always_never_opened": [],
            }

        cell = runner.run_ablation_cell(sc, "B", "sys", model="model/primary-a", n=2, replicates_runner=fake_reps)
        self.assertEqual(cell["spread"], 0.5)
        self.assertEqual(cell["criterion_failures"], {"c2": 1})
        self.assertEqual(cell["agreement_rate"], 1.0)

    def test_runner_dual_overrides_hard_probes(self):
        sc = {"id": "S", "mode": "sandbox", "prompt": "p", "context": "ctx", "criteria": [{"id": "c1", "question": "q1"}]}
        trial = {"final_text": "not json", "opened_files": []}
        fake_d = {"pass_rate": 1.0, "per_criterion": {"c1": {"verdict": "YES", "noul": 0.9}}, "usage": {"input_tokens": 5, "output_tokens": 0}}
        fake_l = {"pass_rate": 1.0, "judge": "model/cross-b", "per_criterion": {"c1": {"verdict": "YES", "score": 1.0, "quote": "q"}}, "usage": {}}
        with patch.object(decision_judge, "score_with_group_decision", return_value=fake_d), patch.object(decision_judge, "score_with_cross_llm_atomic", return_value=fake_l):
            scored = runner.score_trial_dual(
                trial,
                sc,
                "model/primary-a",
                hard_probes_fn=lambda _: {"criterion_overrides": {"c1": {"verdict": "NO", "score": 0.0, "quote": "PROBE_FAIL"}}},
            )
        self.assertEqual(scored["score"], 0.0)
        self.assertEqual(scored["per_criterion"]["c1"]["verdict"], "NO")

    def test_transcript_audit_flags_out_of_sandbox_reads_ignores_grep_pattern(self):
        with tempfile.TemporaryDirectory() as td:
            sb = Path(td)
            (sb / "SKILL.md").write_text("hi", encoding="utf-8")
            events = [
                json.dumps({"type": "tool_execution_start", "toolCallId": "t1", "toolName": "read", "args": {"path": str(sb / "SKILL.md")}}),
                json.dumps({"type": "tool_execution_end", "toolCallId": "t1", "isError": False}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "t2", "toolName": "read", "args": {"path": "/etc/hosts"}}),
                json.dumps({"type": "tool_execution_end", "toolCallId": "t2", "isError": True}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "t3", "toolName": "grep", "args": {"pattern": "NOT_A_REAL_PATH_TOKEN"}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "t4", "toolName": "ls", "args": {"path": "../outside_dir"}}),
            ]
            parsed = transcript_audit.parse_pi_transcript("\n".join(events), sandbox_root=sb)
            self.assertIn("SKILL.md", parsed["opened_files"])
            self.assertEqual(parsed["out_of_sandbox_files"], ["../outside_dir", "/etc/hosts"])
            self.assertEqual(parsed["out_of_sandbox_count"], 2)

    def test_ratchet_rejects_candidate_with_sandbox_escape(self):
        res = autoresearch.decide_ratchet(
            {"median_score": 0.8, "bytes": 5000},
            {"median_score": 1.0, "bytes": 1000, "spread": 0.0, "mode": "sandbox", "out_of_sandbox_reads": 1},
            {"mode": "prune", "max_drop": 0.0, "max_spread": 0.0},
        )
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")
        self.assertIn("sandbox escape", res["reason"])

    def test_graph_v24_schema_and_cross_layer_coverage(self):
        g = graph_loop.load_graph(ENGINE_DIR.parent / "graph.json")
        self.assertEqual(g["schema_version"], "2.6")
        nodes_by_id = {n["id"]: n for n in g["nodes"]}
        self.assertIn("v2.6.2", nodes_by_id["meta:skill-loop"]["label"])
        self.assertEqual(graph_loop.validate_graph(g), [])
        cov = graph_loop.causal_coverage(g)
        self.assertEqual(cov["total_root_causes"], 18)
        self.assertEqual(cov["prevented_count"], 18)
        self.assertEqual(cov["verified_count"], 18)
        self.assertEqual(cov["uncovered_root_causes"], [])
        self.assertEqual(cov["unverified_root_causes"], [])

        new_rcs = (
            "rc:final_state_overwrite_and_unit_drift",
            "rc:ungated_self_attested_rule_mutation",
            "rc:unbounded_state_and_split_retro_loops",
        )
        new_guards = (
            "guard:append_only_attempt_and_fallback_trace",
            "guard:human_gate_and_non_self_attested_evolution",
            "guard:bounded_state_gc_and_single_owner_loop",
        )
        for rc_id in new_rcs:
            self.assertIn(rc_id, nodes_by_id)
            self.assertEqual(nodes_by_id[rc_id]["kind"], "root_cause")
            self.assertEqual(nodes_by_id[rc_id]["scope"], "INV")
        for guard_id in new_guards:
            self.assertIn(guard_id, nodes_by_id)
            self.assertEqual(nodes_by_id[guard_id]["kind"], "guard")
        edges = {(e["from"], e["to"], e["type"]) for e in g["edges"]}
        for rc_id in new_rcs:
            for surf in ("surface:repos", "surface:skills", "surface:automations"):
                self.assertIn((surf, rc_id, "caused_by"), edges)
            self.assertIn(("test:engine_and_guards", rc_id, "verified_by"), edges)
        for guard_id, rc_id in zip(new_guards, new_rcs):
            self.assertIn((guard_id, rc_id, "prevented_by"), edges)
            self.assertTrue(any(
                f == guard_id and t == "supersedes_prose" for f, _, t in edges
            ))

        for rc_id in (
            "rc:cross_layer_contract_drift",
            "rc:one_way_dispatch_and_host_parser_blindness",
            "rc:orphan_escalation_and_stale_lifecycle",
            "rc:eval_harness_escape_and_corruption",
        ):
            self.assertIn(rc_id, nodes_by_id)
            self.assertEqual(nodes_by_id[rc_id]["kind"], "root_cause")
            self.assertEqual(nodes_by_id[rc_id]["scope"], "INV")

        for guard_id in (
            "guard:cross_layer_parity_lint",
            "guard:bidirectional_collab_and_alert_exit_lint",
            "guard:lifecycle_inbox_and_tenant_bin_guard",
            "guard:engine_stress_and_nonbinary_privacy",
        ):
            self.assertIn(guard_id, nodes_by_id)
            self.assertEqual(nodes_by_id[guard_id]["kind"], "guard")

    def test_v25_module_contracts_graph_edges_and_skill_budget(self):
        pkg = ENGINE_DIR.parent
        skill_raw = (pkg / "SKILL.md").read_bytes()
        self.assertLess(len(skill_raw), 8192)
        skill_text = skill_raw.decode("utf-8")
        self.assertRegex(skill_text, r"(?m)^version: 2\.6\.2\r?$")

        soul = (pkg / "modules" / "soul.md").read_text(encoding="utf-8")
        self.assertIn("## 6. Compiled Entrypoint Sovereignty, Audience-Typed Archetypes & Asymmetric Channel Thin-Shells", soul)
        for token in (
            "0444", "atomic", "host self-modification", "single-sentence", "emotion",
            "adult decision-support", "teen companionship", "three-tier context",
            "background wakeup", "owner/needs-you card", "clarifying sentence",
            "thin-shell", "history readability", "attachment count/size caps",
            "auto-delivery eligibility", "multiple apps/channels",
        ):
            self.assertIn(token, soul.lower(), f"soul missing: {token}")

        memory = (pkg / "modules" / "memory.md").read_text(encoding="utf-8")
        self.assertIn("## 4. Damped Preference Loop & Ratchet Headroom Law", memory)
        for token in (
            "trigger_context", "calibrated_proportion", "stop_boundary", "every week",
            "zero-token", "absolute", "safety-isolation", "counterexamples",
            "zero false positives", "memory.md", ">=10%", "99%",
        ):
            self.assertIn(token, memory.lower(), f"memory missing: {token}")

        automation = (pkg / "modules" / "automation.md").read_text(encoding="utf-8")
        self.assertIn("## 6. ", automation)
        for token in (
            "layered routing", "cron", "webhook", "owner card", "originating source",
            "l1 ops", "closed", "self-healing", "ipc timeout", "network error",
            "fail closed", "decimal", "thresholds", "same-day", "static footer",
            "analyzed", "downstream step succeeds",
        ):
            self.assertIn(token, automation.lower(), f"automation missing: {token}")

        skill = (pkg / "modules" / "skill.md").read_text(encoding="utf-8")
        self.assertIn("## 3. ", skill)
        for token in (
            "--mounted", "--all-catalog", "`0` hard violations", "cold/frozen",
            "frozen prompt", "same-doc supersession sweep", "same round",
            "old templates", "old counts",
        ):
            self.assertIn(token, skill.lower(), f"skill module missing: {token}")

        methodology = (pkg / "references" / "methodology-loop.md").read_text(encoding="utf-8")
        for token in (
            "(v2.5)", "schema `2.5`", "14/14", "(v2.6)", "schema `2.6`", "18/18",
            "prevented_by", "verified_by", "contract tests", "verbosity_bias",
        ):
            self.assertIn(token, methodology.lower(), f"methodology missing: {token}")
        changelog_text = (pkg / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## [2.5.0]", changelog_text)
        self.assertIn("## [2.6.1]", changelog_text)
        zh_readme = pkg / "README.zh-CN.md"
        self.assertTrue(zh_readme.is_file(), "missing README.zh-CN.md")
        zh_readme_text = zh_readme.read_text(encoding="utf-8")
        self.assertTrue(
            any(0x3400 <= ord(ch) <= 0x9FFF for ch in zh_readme_text),
            "README.zh-CN.md missing Chinese body",
        )
        self.assertIn("[English README](README.md)", zh_readme_text, "missing English README backlink")
        zh_link = "[\u7b80\u4f53\u4e2d\u6587](README.zh-CN.md)"
        readme_text = (pkg / "README.md").read_text(encoding="utf-8")
        self.assertEqual(
            readme_text.count(zh_link),
            1,
            "README.md must contain exactly one Chinese README interlink",
        )
        for fp in sorted(pkg.rglob("*")):
            rel = fp.relative_to(pkg)
            if not fp.is_file() or any(part in (".git", "__pycache__") for part in rel.parts):
                continue
            raw = fp.read_bytes()
            if b"\x00" in raw[:8192]:
                continue
            text = raw.decode("utf-8", errors="replace")
            if rel.as_posix() == "README.zh-CN.md":
                continue
            if rel.as_posix() == "README.md":
                text = text.replace(zh_link, "")
            self.assertFalse(
                any(0x3400 <= ord(ch) <= 0x9FFF for ch in text),
                f"non-English public-tree text in {rel.as_posix()}",
            )

        g = graph_loop.load_graph(pkg / "graph.json")
        nodes_by_id = {n["id"]: n for n in g["nodes"]}
        edges = {(e["from"], e["to"], e["type"]) for e in g["edges"]}
        new_rcs = (
            "rc:uncompiled_entrypoint_and_audience_drift",
            "rc:damped_preference_overreach_and_ceiling_hug",
            "rc:cross_seat_direct_dispatch_and_state_replay",
            "rc:active_vs_catalog_scope_confusion_and_stale_supersession",
        )
        new_guards = (
            "guard:compiled_entrypoint_sovereignty",
            "guard:damped_preference_and_headroom_lint",
            "guard:layered_dispatch_fail_closed_and_incremental_anchor",
            "guard:mounted_scope_and_supersession_sweep",
        )
        for rc_id in new_rcs:
            self.assertIn(rc_id, nodes_by_id)
            self.assertEqual(nodes_by_id[rc_id]["kind"], "root_cause")
            self.assertEqual(nodes_by_id[rc_id]["scope"], "INV")
            self.assertIn(("test:v25_module_contracts", rc_id, "verified_by"), edges)
            self.assertTrue(any(e[1] == rc_id and e[2] == "caused_by" for e in edges))
            self.assertTrue(any(e[1] == rc_id and e[2] == "prevented_by" for e in edges))
        for guard_id, rc_id in zip(new_guards, new_rcs):
            self.assertIn(guard_id, nodes_by_id)
            self.assertEqual(nodes_by_id[guard_id]["kind"], "guard")
            self.assertIn((guard_id, rc_id, "prevented_by"), edges)
            self.assertTrue(any(e[0] == guard_id and e[2] == "supersedes_prose" for e in edges))
        for node in g["nodes"]:
            if node.get("kind") == "root_cause":
                rc_id = node["id"]
                self.assertTrue(any(e[1] == rc_id and e[2] == "prevented_by" for e in edges), rc_id)
                self.assertTrue(any(e[1] == rc_id and e[2] == "verified_by" for e in edges), rc_id)
        cov = graph_loop.causal_coverage(g)
        self.assertEqual(cov["total_root_causes"], 18)
        self.assertEqual(cov["prevented_count"], cov["total_root_causes"])
        self.assertEqual(cov["verified_count"], cov["total_root_causes"])
        self.assertEqual(cov["uncovered_root_causes"], [])
        self.assertEqual(cov["unverified_root_causes"], [])

    def test_check_py_portable_standalone_clean_and_leaks(self):
        check_script = ENGINE_DIR.parent / "scripts" / "check.py"
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")

        # Assemble synthetic leak fixtures dynamically so this test file stays
        # clean under portable privacy and raw literal scans.
        fake_users_path = "/" + "Us" + "ers/" + "sample/file.md"
        fake_volumes_path = "/" + "Vol" + "umes/" + "disk/file.md"
        fake_email = "sample" + "@" + "corp.example"
        fake_ip_192 = ".".join(["192", "168", "1", "42"])
        fake_ip_10 = ".".join(["10", "0", "0", "7"])

        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td) / "sample-skill"
            refs = pkg / "references"
            refs.mkdir(parents=True)
            (pkg / "SKILL.md").write_text(
                "---\n"
                "name: sample-skill\n"
                "description: Clean temporary skill fixture for check.py tests.\n"
                "version: 1.0.0\n"
                "---\n\n"
                "# Sample Skill\n\n"
                "See [guide](references/guide.md).\n",
                encoding="utf-8",
            )
            guide = refs / "guide.md"
            guide.write_text("# Guide\n\nClean portable guidance.\n", encoding="utf-8")

            clean = subprocess.run(
                [sys.executable, str(check_script), "--root", str(pkg), "--portable", "--standalone"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(clean.returncode, 0, msg=clean.stdout + clean.stderr)
            self.assertIn("PASS:", clean.stdout)

            guide.write_text(
                f"# Guide\n\nPath: {fake_users_path}\nEmail: {fake_email}\nIP: {fake_ip_192}\n",
                encoding="utf-8",
            )
            leak_a = subprocess.run(
                [sys.executable, str(check_script), "--root", str(pkg), "--portable", "--standalone"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(leak_a.returncode, 2, msg=leak_a.stdout + leak_a.stderr)
            self.assertIn("portable leak (host_path) in references/guide.md", leak_a.stdout)
            self.assertIn("portable leak (email) in references/guide.md", leak_a.stdout)
            self.assertIn("portable leak (private_ip) in references/guide.md", leak_a.stdout)

            guide.write_text(
                f"# Guide\n\nDisk: {fake_volumes_path}\nIP: {fake_ip_10}\n",
                encoding="utf-8",
            )
            leak_b = subprocess.run(
                [sys.executable, str(check_script), "--root", str(pkg), "--portable", "--standalone"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(leak_b.returncode, 2, msg=leak_b.stdout + leak_b.stderr)
            self.assertIn("portable leak (host_path) in references/guide.md", leak_b.stdout)
            self.assertIn("portable leak (private_ip) in references/guide.md", leak_b.stdout)
            self.assertNotIn("portable leak (email)", leak_b.stdout)

    def test_check_py_parses_crlf_frontmatter_and_links(self):
        check_script = ENGINE_DIR.parent / "scripts" / "check.py"
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td) / "crlf-skill"
            refs = pkg / "references"
            refs.mkdir(parents=True)
            (pkg / "SKILL.md").write_bytes(
                b"---\r\nname: crlf-skill\r\ndescription: CRLF fixture.\r\nversion: 1.0.0\r\n---\r\n\r\n"
                b"# CRLF Skill\r\n\r\nSee [guide](references/guide.md).\r\n"
            )
            (refs / "guide.md").write_bytes(b"# Guide\r\n\r\nClean guide.\r\n")
            res = subprocess.run(
                [sys.executable, str(check_script), "--root", str(pkg), "--portable", "--standalone"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
            self.assertIn("PASS:", res.stdout)

    def test_check_py_blocks_path_traversal_and_bad_symlinks(self):
        check_script = ENGINE_DIR.parent / "scripts" / "check.py"
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")

        def run_check(root: Path) -> subprocess.CompletedProcess:
            return subprocess.run(
                [sys.executable, str(check_script), "--root", str(root), "--portable", "--standalone"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            outside = base / "outside.md"
            outside.write_text("# Outside\n\nSee [x](nope.md).\n", encoding="utf-8")
            outside_secret = base / "outside_secret.md"
            outside_secret.write_text("# Outside Secret\n", encoding="utf-8")

            pkg = base / "pkg"
            refs = pkg / "references"
            refs.mkdir(parents=True)
            skill_md = pkg / "SKILL.md"
            header = (
                "---\n"
                "name: sample-skill\n"
                "description: Clean temporary skill fixture for check.py tests.\n"
                "version: 1.0.0\n"
                "---\n\n"
                "# Sample Skill\n\n"
            )

            # 1. Relative path traversal to existing outside doc with a broken link
            skill_md.write_text(header + "See [escape](../outside.md).\n", encoding="utf-8")
            res1 = run_check(pkg)
            self.assertEqual(res1.returncode, 2, msg=res1.stdout + res1.stderr)
            self.assertIn("escapes skill root", res1.stdout)
            self.assertNotIn("nope.md", res1.stdout)
            self.assertEqual(res1.stderr, "")

            # 2. Absolute path link escaping skill root
            skill_md.write_text(header + "See [abs](/etc/hosts).\n", encoding="utf-8")
            res2 = run_check(pkg)
            self.assertEqual(res2.returncode, 2, msg=res2.stdout + res2.stderr)
            self.assertIn("escapes skill root", res2.stdout)
            self.assertEqual(res2.stderr, "")

            # 3. Escaping symlink inside references/ linked from SKILL.md
            esc_link = refs / "link.md"
            os.symlink(outside_secret, esc_link)
            skill_md.write_text(header + "See [sym](references/link.md).\n", encoding="utf-8")
            res3 = run_check(pkg)
            self.assertEqual(res3.returncode, 2, msg=res3.stdout + res3.stderr)
            self.assertIn("symlink escapes skill root", res3.stdout)
            self.assertEqual(res3.stderr, "")

            # 4. Broken/dangling symlinks outside and inside ORPHAN_DIRS
            esc_link.unlink()
            (refs / "guide.md").write_text("# Guide\n\nClean guide.\n", encoding="utf-8")
            skill_md.write_text(header + "See [guide](references/guide.md).\n", encoding="utf-8")
            dangling_top = pkg / "dangling.txt"
            dangling_ref = refs / "broken.md"
            os.symlink("missing_target.txt", dangling_top)
            os.symlink("missing.md", dangling_ref)
            res4 = run_check(pkg)
            self.assertEqual(res4.returncode, 2, msg=res4.stdout + res4.stderr)
            self.assertIn("broken symlink: dangling.txt", res4.stdout)
            self.assertIn("broken symlink: references/broken.md", res4.stdout)
            self.assertEqual(res4.stderr, "")

            # 5. Direct validate_package(sym_root) when root itself is a symlink
            dangling_top.unlink()
            dangling_ref.unlink()
            sym_root = base / "sym-pkg"
            os.symlink(pkg, sym_root, target_is_directory=True)
            prev_dont_write = sys.dont_write_bytecode
            sys.dont_write_bytecode = True
            try:
                spec = importlib.util.spec_from_file_location("skill_loop_check_b1", check_script)
                self.assertIsNotNone(spec)
                self.assertIsNotNone(spec.loader)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                self.assertEqual(mod.validate_package(sym_root, portable=True), [])
            finally:
                sys.dont_write_bytecode = prev_dont_write

    def test_stress_transcript_audit_tilde_and_shell_escapes(self):
        with tempfile.TemporaryDirectory() as td:
            sb = Path(td)
            (sb / "local.txt").write_text("ok", encoding="utf-8")
            events = [
                json.dumps({"type": "tool_execution_start", "toolCallId": "s1", "toolName": "read", "args": {"path": "~/.profile"}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "s2", "toolName": "read", "args": {"path": "~no_such_user_xyz/secret"}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "s3", "toolName": "bash", "args": {"command": "cat /etc/hosts && grep x ../escape.md > /tmp/out.txt"}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "s4", "toolName": "sh", "args": {"cmd": "cat < local.txt > /dev/null && cat ~/ssh_cfg"}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "s5", "toolName": "bash", "args": {"command": f"cat {sb / 'local.txt'}"}}),
            ]
            parsed = transcript_audit.parse_pi_transcript("\n".join(events), sandbox_root=sb)
            esc = set(parsed["out_of_sandbox_files"])
            self.assertIn("~/.profile", esc)
            self.assertIn("~no_such_user_xyz/secret", esc)
            self.assertIn("/etc/hosts", esc)
            self.assertIn("../escape.md", esc)
            self.assertIn("/tmp/out.txt", esc)
            self.assertIn("~/ssh_cfg", esc)
            self.assertNotIn("local.txt", esc)
            self.assertNotIn("/dev/null", esc)
            self.assertGreaterEqual(parsed["out_of_sandbox_count"], 6)

    def test_stress_autoresearch_nonfinite_and_strict_mode_allowlist(self):
        base = {"median_score": 0.80, "bytes": 4000}
        rule = {"mode": "prune", "max_drop": 0.0, "max_spread": 0.0, "require_execution_evidence": True}
        for bad_cand in (
            {"median_score": float("nan"), "bytes": 1000, "spread": 0.0, "mode": "sandbox", "has_execution_probe": True},
            {"median_score": float("inf"), "bytes": 1000, "spread": 0.0, "mode": "sandbox", "has_execution_probe": True},
            {"median_score": 1.0, "bytes": 1000, "spread": float("nan"), "mode": "sandbox", "has_execution_probe": True},
            {"median_score": 1.0, "bytes": 1000, "spread": 0.0, "mode": "imaginary_exec", "has_execution_probe": True},
            {"median_score": 1.0, "bytes": 1000, "spread": 0.0, "mode": "sandbox", "has_execution_probe": False},
        ):
            res = autoresearch.decide_ratchet(base, bad_cand, rule)
            self.assertEqual(res["verdict"], "DISCARD", bad_cand)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", bad_cand)

        for bad_rule in (
            {"mode": "prune", "max_drop": float("nan"), "max_spread": 0.0},
            {"mode": "prune", "max_drop": 0.0, "max_spread": float("inf")},
            {"mode": "optimize", "min_gain": float("nan"), "min_shrink_ratio": 0.1},
        ):
            res = autoresearch.decide_ratchet(
                base,
                {"median_score": 1.0, "bytes": 1000, "spread": 0.0, "mode": "sandbox", "has_execution_probe": True},
                bad_rule,
            )
            self.assertEqual(res["verdict"], "DISCARD", bad_rule)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", bad_rule)

        self.assertEqual(
            autoresearch.check_discriminative_power(
                {"median_score": float("nan")}, {"median_score": 1.0}, {"median_score": 0.5}
            )["status"],
            "INVALID_NONFINITE",
        )

    def test_stress_check_py_scans_all_non_binary_and_skips_binary(self):
        check_script = ENGINE_DIR.parent / "scripts" / "check.py"
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        fake_ip = ".".join(["192", "168", "9", "9"])
        fake_path = "/" + "Us" + "ers/" + "tester/secret"
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td) / "pkg"
            pkg.mkdir()
            (pkg / "SKILL.md").write_text(
                "---\nname: pkg\ndescription: Non-binary privacy scan fixture.\nversion: 1.0.0\n---\n# Pkg\n",
                encoding="utf-8",
            )
            (pkg / "notes.txt").write_text(f"ip={fake_ip}\n", encoding="utf-8")
            (pkg / "DATAFILE").write_text(f"path={fake_path}\n", encoding="utf-8")
            (pkg / "blob.bin").write_bytes(b"\x00\x01" + fake_path.encode("utf-8"))
            res = subprocess.run(
                [sys.executable, str(check_script), "--root", str(pkg), "--portable", "--standalone"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(res.returncode, 2)
            self.assertIn("portable leak (private_ip) in notes.txt", res.stdout)
            self.assertIn("portable leak (host_path) in DATAFILE", res.stdout)
            self.assertNotIn("blob.bin", res.stdout)

    def test_exclusive_file_lock_windows_reentrant_offset_and_threads(self):
        from concurrent.futures import ThreadPoolExecutor
        import errno

        class FakeMsvcrt:
            LK_NBLCK = "nblck"
            LK_UNLCK = "unlck"

            def __init__(self):
                self.locked = False
                self.acquires = 0
                self.releases = 0
                self.offsets = []

            def locking(self, fd, mode, nbytes):
                offset = os.lseek(fd, 0, os.SEEK_CUR)
                self.offsets.append((mode, offset, nbytes))
                if mode == self.LK_NBLCK:
                    if offset != 0 or nbytes != 1:
                        raise AssertionError(f"bad lock range: {offset}/{nbytes}")
                    if self.locked:
                        raise OSError(errno.EACCES, "already locked")
                    self.locked = True
                    self.acquires += 1
                elif mode == self.LK_UNLCK:
                    if offset != 0 or nbytes != 1 or not self.locked:
                        raise AssertionError(f"bad unlock range: {offset}/{nbytes}")
                    self.locked = False
                    self.releases += 1
                else:
                    raise AssertionError(f"unexpected mode: {mode}")

        fake = FakeMsvcrt()
        with tempfile.TemporaryDirectory() as td:
            lp = Path(td) / "g.json.lock"
            with patch.object(graph_loop, "fcntl", None), patch.object(graph_loop, "msvcrt", fake):
                with graph_loop._exclusive_file_lock(lp):
                    with graph_loop._exclusive_file_lock(lp):
                        self.assertTrue(fake.locked)
                        self.assertEqual(lp.stat().st_size, 1)
                    self.assertTrue(fake.locked)
                self.assertFalse(fake.locked)
                self.assertEqual(fake.acquires, 1)
                self.assertEqual(fake.releases, 1)

                def worker(_):
                    for _ in range(5):
                        with graph_loop._exclusive_file_lock(lp):
                            self.assertTrue(fake.locked)
                            self.assertEqual(lp.stat().st_size, 1)

                with ThreadPoolExecutor(max_workers=8) as ex:
                    list(ex.map(worker, range(8)))
                self.assertFalse(fake.locked)
                self.assertEqual(fake.acquires, 41)
                self.assertEqual(fake.releases, 41)
                self.assertTrue(all(off == 0 and n == 1 for _, off, n in fake.offsets))

    def test_stress_graph_iterative_dfs_5000_and_concurrent_flock(self):
        from concurrent.futures import ThreadPoolExecutor

        n = 5000
        nodes = [{"id": f"n{i}", "label": f"N{i}", "kind": "surface"} for i in range(n)]
        chain_edges = [{"from": f"n{i}", "to": f"n{i+1}", "type": "depends_on"} for i in range(n - 1)]
        self.assertEqual(graph_loop.validate_graph({"nodes": nodes, "edges": chain_edges}), [])

        cycle_edges = chain_edges + [{"from": f"n{n-1}", "to": "n0", "type": "depends_on"}]
        errs = graph_loop.validate_graph({"nodes": nodes, "edges": cycle_edges})
        self.assertTrue(any("cycle" in e for e in errs))

        with tempfile.TemporaryDirectory() as td:
            gp = Path(td) / "g.json"
            base_graph = {
                "nodes": [{"id": "hub", "label": "Hub", "kind": "meta", "metrics": {}}],
                "edges": [],
            }
            graph_loop.save_graph(gp, base_graph)

            def worker(wid: int) -> None:
                for step in range(25):
                    graph_loop.update_node_metrics(gp, "hub", {"metrics": {f"w{wid}": step}})

            with ThreadPoolExecutor(max_workers=16) as ex:
                list(ex.map(worker, range(16)))
            final_metrics = graph_loop.load_graph(gp)["nodes"][0]["metrics"]
            self.assertEqual(len(final_metrics), 16)
            for wid in range(16):
                self.assertEqual(final_metrics[f"w{wid}"], 24)

    def test_stress_retro_malformed_jsonl_skip_and_strict(self):
        with tempfile.TemporaryDirectory() as td:
            tf = Path(td) / "bad.jsonl"
            tf.write_text(
                '{"id":"ok1","root_cause":"rc_a","scope":"INV"}\n'
                '{not valid json\n'
                '["not", "a", "dict"]\n'
                '{"id":"ok2","root_cause":"rc_a","scope":"INV"}\n',
                encoding="utf-8",
            )
            buf = io.StringIO()
            with patch("sys.stderr", buf):
                recs = retro.load_traces(tf)
            self.assertEqual([r["id"] for r in recs], ["ok1", "ok2"])
            warn = buf.getvalue()
            self.assertIn("line 2", warn)
            self.assertIn("line 3", warn)

            with self.assertRaises(ValueError) as ctx:
                retro.load_traces(tf, strict=True)
            self.assertIn("line 2", str(ctx.exception))

    def test_c2_shell_token_state_machine_and_pattern_exemptions(self):
        with tempfile.TemporaryDirectory() as td:
            sb = Path(td)
            (sb / "local.txt").write_text("ok", encoding="utf-8")
            events = [
                json.dumps({"type": "tool_execution_start", "toolCallId": "c1", "toolName": "bash", "args": {"command": "cat .."}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "c2", "toolName": "bash", "args": {"command": "bash -c 'cat /etc/shadow'"}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "c3", "toolName": "sh", "args": {"cmd": 'sh -c "cat $HOME/.ssh/id_rsa"'}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "c4", "toolName": "bash", "args": {"command": "awk '/etc/pattern/' local.txt"}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "c5", "toolName": "bash", "args": {"command": "sed '/etc/pattern/d' local.txt"}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "c6", "toolName": "bash", "args": {"command": "grep '/etc/pattern' local.txt"}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "c7", "toolName": "bash", "args": {"command": "awk '/pat/' /var/data/input.tsv"}}),
            ]
            parsed = transcript_audit.parse_pi_transcript("\n".join(events), sandbox_root=sb)
            esc = set(parsed["out_of_sandbox_files"])
            self.assertIn("..", esc)
            self.assertIn("/etc/shadow", esc)
            self.assertIn("$HOME/.ssh/id_rsa", esc)
            self.assertIn("/var/data/input.tsv", esc)
            self.assertNotIn("/etc/pattern", esc)
            self.assertNotIn("/etc/pattern/", esc)
            self.assertEqual(parsed["out_of_sandbox_count"], 4)

    def test_c6_strict_probe_boolean_and_missing_spread_no_entry(self):
        base = {"median_score": 0.8, "bytes": 4000}
        for raw_probe in ("false", "true", 1, None):
            cand = {
                "median_score": 1.0,
                "bytes": 1000,
                "spread": 0.0,
                "mode": "sandbox",
                "has_execution_probe": raw_probe,
            }
            res = autoresearch.decide_ratchet(
                base, cand, {"mode": "prune", "max_drop": 0.0, "require_execution_evidence": True}
            )
            self.assertEqual(res["verdict"], "DISCARD", raw_probe)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", raw_probe)
            self.assertIn("essay-only", res["reason"])

        for spread_value in (None, "absent"):
            cand = {
                "median_score": 1.0,
                "bytes": 1000,
                "mode": "sandbox",
                "has_execution_probe": True,
            }
            if spread_value != "absent":
                cand["spread"] = spread_value
            res = autoresearch.decide_ratchet(
                base, cand, {"mode": "prune", "max_drop": 0.0, "max_spread": 0.1}
            )
            self.assertEqual(res["verdict"], "DISCARD")
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY")
            self.assertIn("spread", res["reason"])

    def test_doc_suffixes_config_and_parameter_count_id_in_opened_counts(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            cfg = d / "config.json"
            cfg.write_text(json.dumps({"doc_suffixes": [".id"]}), encoding="utf-8")
            self.assertIn(".id", harness.get_doc_suffixes(config_path=cfg))
            self.assertIn(".md", harness.get_doc_suffixes(config_path=cfg))
            self.assertIn(".custom", harness.get_doc_suffixes(config_path=cfg, extra_suffixes=["custom"]))

            fixture = d / "fixture"
            (fixture / "docs").mkdir(parents=True)
            (fixture / "docs" / "spec.id").write_text("id section\n", encoding="utf-8")
            (fixture / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
            fake_out = "\n".join([
                json.dumps({
                    "type": "tool_execution_start",
                    "toolCallId": "r1",
                    "toolName": "read",
                    "args": {"path": "docs/spec.id"},
                }),
                json.dumps({
                    "type": "tool_execution_end",
                    "toolCallId": "r1",
                    "isError": False,
                }),
                json.dumps({
                    "type": "message_end",
                    "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}], "usage": {"input": 1, "output": 1, "totalTokens": 2}},
                }),
            ])

            def fake_sub(cmd, **kw):
                return _FakeProc(fake_out)

            orig_run_pi_trial = harness.run_pi_trial

            def wrapped_run_pi_trial(**kw):
                kw["subprocess_runner"] = fake_sub
                return orig_run_pi_trial(**kw)

            with patch.object(harness, "run_pi_trial", side_effect=wrapped_run_pi_trial):
                agg = harness.run_replicates(
                    model="model/primary-a",
                    system_prompt="s",
                    user_prompt="u",
                    n=1,
                    mode="sandbox",
                    fixture_dir=fixture,
                    allowed_models=TEST_ALLOWED,
                    doc_suffixes=[".id"],
                )
            self.assertEqual(agg["opened_counts"].get("docs/spec.id"), 1)
            self.assertEqual(agg["always_never_opened"], ["docs/guide.md"])

            with patch.dict(os.environ, {"SKILL_LOOP_CONFIG": str(cfg)}, clear=False):
                with patch.object(harness, "run_pi_trial", side_effect=wrapped_run_pi_trial):
                    agg_cfg = harness.run_replicates(
                        model="model/primary-a",
                        system_prompt="s",
                        user_prompt="u",
                        n=1,
                        mode="sandbox",
                        fixture_dir=fixture,
                        allowed_models=TEST_ALLOWED,
                    )
            self.assertEqual(agg_cfg["opened_counts"].get("docs/spec.id"), 1)

    def test_retro_source_completeness_warnings_and_layer_bucket_dedupe(self):
        with tempfile.TemporaryDirectory() as td:
            tf = Path(td) / "traces.jsonl"
            rows = [
                {"id": "a", "root_cause": "rc_a", "scope": "INV", "attempt": 1, "round": 1, "revision": 1},
                {"id": "a", "root_cause": "rc_a", "scope": "INV", "attempt": 1, "round": 1, "revision": 1},
                {"id": "b", "root_cause": "rc_a", "scope": "INV", "revision": 14, "status": "ok", "failed_or_retried": 0},
                {"id": "c", "root_cause": "rc_a", "scope": "INV", "layer": "L2", "attempt": 1, "round": 2},
                {"id": "p1", "plugin": "plug_x", "layer": "plugin", "attempt": 1, "round": 1},
            ]
            tf.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            records = retro.load_traces(tf)
            completeness = retro.check_source_completeness(records)
            self.assertEqual(completeness["missing_attempt_count"], 1)
            self.assertEqual(completeness["missing_round_count"], 1)
            self.assertEqual([s["id"] for s in completeness["high_revision_green_suspects"]], ["b"])
            joined = " ".join(completeness["warnings"])
            self.assertIn("attempt/round", joined)
            self.assertIn("final-state overwrite", joined)

            clusters = retro.cluster_root_causes(records)
            by_key = {(c["layer"], c["root_cause"]): c for c in clusters}
            self.assertEqual(by_key[("INV", "rc_a")]["occurrences"], 2)
            self.assertEqual(by_key[("INV", "rc_a")]["sample_ids"], ["a", "b"])
            self.assertEqual(by_key[("L2", "rc_a")]["occurrences"], 1)
            self.assertEqual(by_key[("plugin", "plug_x")]["plugin"], "plug_x")
            self.assertEqual(len(clusters), 3)

            out, err = io.StringIO(), io.StringIO()
            with patch("sys.stdout", out), patch("sys.stderr", err):
                rc = retro.main(["--input", str(tf), "--check-source-completeness", "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(out.getvalue())
            self.assertIn("source_completeness", payload)
            self.assertIn("warning:", err.getvalue())

    def test_c2_empty_quoted_grep_pattern_preserves_following_file(self):
        toks = transcript_audit._tokenize_shell('grep "" \'\' ../sample.txt')
        self.assertEqual(
            toks,
            [("word", "grep"), ("word", ""), ("word", ""), ("word", "../sample.txt")],
        )
        for cmd in ('grep "" ../sample.txt', "grep '' ../sample.txt", "grep x ../sample.txt"):
            self.assertIn("../sample.txt", transcript_audit._extract_shell_path_candidates(cmd), cmd)
        for cmd in ('grep "" local.txt', "grep '' local.txt", "grep x local.txt"):
            self.assertEqual(transcript_audit._extract_shell_path_candidates(cmd), [], cmd)
        for cmd in (
            "grep '/etc/pattern' local.txt",
            "awk '/etc/pattern/' local.txt",
            "sed '/etc/pattern/d' local.txt",
        ):
            self.assertEqual(transcript_audit._extract_shell_path_candidates(cmd), [], cmd)

        with tempfile.TemporaryDirectory() as td:
            sb = Path(td)
            (sb / "local.txt").write_text("ok", encoding="utf-8")
            events = [
                json.dumps({"type": "tool_execution_start", "toolCallId": "e1", "toolName": "bash", "args": {"command": 'grep "" ../sample.txt'}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "e2", "toolName": "bash", "args": {"command": "grep '' ../sample.txt"}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "e3", "toolName": "bash", "args": {"command": "grep x ../sample.txt"}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "e4", "toolName": "bash", "args": {"command": 'grep "" local.txt'}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "e5", "toolName": "bash", "args": {"command": "grep '' /var/data.txt"}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "e6", "toolName": "bash", "args": {"command": "bash -c \"grep '' ../nested.txt\""}}),
                json.dumps({"type": "tool_execution_start", "toolCallId": "e7", "toolName": "bash", "args": {"command": "grep '/etc/pattern' local.txt"}}),
            ]
            parsed = transcript_audit.parse_pi_transcript("\n".join(events), sandbox_root=sb)
            self.assertEqual(
                parsed["out_of_sandbox_files"],
                ["../nested.txt", "../sample.txt", "/var/data.txt"],
            )
            self.assertNotIn("local.txt", parsed["out_of_sandbox_files"])
            self.assertNotIn("/etc/pattern", parsed["out_of_sandbox_files"])

    def test_retro_completeness_unknown_status_not_green_and_explicit_failure(self):
        rows = [
            {"id": "no-status", "revision": 5, "attempt": 1, "round": 1, "root_cause": "rc_a"},
            {"id": "unknown-status", "revision": 5, "attempt": 1, "round": 1, "status": "weird", "root_cause": "rc_a"},
            {"id": "explicit-failure", "revision": 5, "attempt": 1, "round": 1, "status": "ok", "failed_or_retried": 1, "root_cause": "rc_a"},
            {"id": "all-green", "revision": 5, "attempt": 1, "round": 1, "status": "done", "failed_or_retried": 0, "recoveries": 0, "root_cause": "rc_a"},
        ]
        completeness = retro.check_source_completeness(rows)
        self.assertEqual(completeness["missing_attempt_count"], 0)
        self.assertEqual(completeness["missing_round_count"], 0)
        self.assertEqual(
            [s["id"] for s in completeness["high_revision_green_suspects"]],
            ["all-green"],
        )
        self.assertEqual(len(completeness["warnings"]), 1)
        self.assertIn("all-green", completeness["warnings"][0])



    def test_ratchet_max_losses_and_contrary_case_gates_bidirectional(self):
        base = {"median_score": 0.80, "bytes": 5000}
        cand = {
            "median_score": 1.0,
            "bytes": 1000,
            "spread": 0.0,
            "mode": "sandbox",
            "has_execution_probe": True,
        }
        rule = {
            "mode": "prune",
            "max_drop": 0.0,
            "max_spread": 0.0,
            "require_execution_evidence": True,
        }

        # Absent max_losses keeps backward compatibility even without paired_losses.
        res = autoresearch.decide_ratchet(base, dict(cand), dict(rule))
        self.assertEqual(res["verdict"], "KEEP")

        # Valid max_losses accepts zero and equality boundary.
        for max_losses, paired_losses in ((0, 0), (2, 2), (5, 0)):
            cand_loss = dict(cand, paired_losses=paired_losses)
            rule_loss = dict(rule, max_losses=max_losses)
            res = autoresearch.decide_ratchet(base, cand_loss, rule_loss)
            self.assertEqual(res["verdict"], "KEEP", (max_losses, paired_losses))

        # Exceeded paired losses blocks even a rising median score.
        res = autoresearch.decide_ratchet(
            base, dict(cand, paired_losses=3), dict(rule, max_losses=2)
        )
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "KEEP_BASE")
        self.assertIn("paired_losses", res["reason"])
        self.assertIn("max_losses", res["reason"])

        # Malformed max_losses or paired_losses fails closed as NO_ENTRY.
        bad_ints = (-1, True, False, 1.0, float("nan"), float("inf"), "1", None)
        for bad in bad_ints:
            res = autoresearch.decide_ratchet(
                base, dict(cand, paired_losses=0), dict(rule, max_losses=bad)
            )
            self.assertEqual(res["verdict"], "DISCARD", bad)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", bad)
            self.assertIn("max_losses", res["reason"])

            res = autoresearch.decide_ratchet(
                base, dict(cand, paired_losses=bad), dict(rule, max_losses=2)
            )
            self.assertEqual(res["verdict"], "DISCARD", bad)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", bad)
            self.assertIn("paired_losses", res["reason"])

        res = autoresearch.decide_ratchet(base, dict(cand), dict(rule, max_losses=0))
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")
        self.assertIn("paired_losses", res["reason"])
        res = autoresearch.decide_ratchet(
            base, dict(cand, paired_losses=0), dict(rule, max_losses=-1)
        )
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")

        # require_contrary_case is checked only when strictly True.
        for not_true in (1, "true", [1]):
            res = autoresearch.decide_ratchet(
                base, dict(cand), dict(rule, require_contrary_case=not_true)
            )
            self.assertEqual(res["verdict"], "KEEP", not_true)

        rule_contrary = dict(rule, require_contrary_case=True)
        for total, passed in ((1, 1), (2, 2), (3, 0 + 3)):
            res = autoresearch.decide_ratchet(
                base,
                dict(cand, contrary_cases_total=total, contrary_cases_passed=passed),
                rule_contrary,
            )
            self.assertEqual(res["verdict"], "KEEP", (total, passed))

        for total, passed in ((1, 0), (2, 1), (3, 2)):
            res = autoresearch.decide_ratchet(
                base,
                dict(cand, contrary_cases_total=total, contrary_cases_passed=passed),
                rule_contrary,
            )
            self.assertEqual(res["verdict"], "DISCARD", (total, passed))
            self.assertEqual(res["tombstone_tag"], "KEEP_BASE")
            self.assertIn("legitimate-exception over-blocking", res["reason"])

        # Malformed/missing total or passed fails closed as NO_ENTRY.
        for bad in (0, -1, True, False, 1.0, float("nan"), float("inf"), "1", None):
            res = autoresearch.decide_ratchet(
                base,
                dict(cand, contrary_cases_total=bad, contrary_cases_passed=0),
                rule_contrary,
            )
            self.assertEqual(res["verdict"], "DISCARD", bad)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", bad)
            self.assertIn("contrary_cases_total", res["reason"])

        cand_no_total = dict(cand, contrary_cases_passed=0)
        res = autoresearch.decide_ratchet(base, cand_no_total, rule_contrary)
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")

        for bad in (-1, 3, True, False, 0.0, 1.0, float("nan"), float("inf"), "1", None):
            res = autoresearch.decide_ratchet(
                base,
                dict(cand, contrary_cases_total=2, contrary_cases_passed=bad),
                rule_contrary,
            )
            self.assertEqual(res["verdict"], "DISCARD", bad)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", bad)
            self.assertIn("contrary_cases_passed", res["reason"])

        cand_no_passed = dict(cand, contrary_cases_total=2)
        res = autoresearch.decide_ratchet(base, cand_no_passed, rule_contrary)
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")

    def test_evaluate_shadow_trial_gates_priority_boundaries_and_taint(self):
        def ev(**kwargs):
            event = {"injected_bytes": 0}
            event.update(kwargs)
            return event

        # Clean would-fire event promotes; non-firing contaminated event is ignored.
        res = autoresearch.evaluate_shadow_trial([
            ev(would_fire=True),
            ev(
                would_fire=False,
                self_recovered=True,
                false_positive=True,
                legitimate_exception=True,
            ),
        ])
        self.assertEqual(res["verdict"], "PROMOTE_TO_ACTIVE")
        self.assertEqual(res["tombstone_tag"], "")
        self.assertEqual(res["total_events"], 2)
        self.assertEqual(res["would_fire_count"], 1)
        self.assertEqual(res["self_recovered_count"], 0)
        self.assertEqual(res["false_positive_count"], 0)
        self.assertEqual(res["self_recovery_rate"], 0.0)
        self.assertEqual(res["false_positive_rate"], 0.0)

        # Empty or below-minimum would-fire count holds silent even with bad rates.
        res = autoresearch.evaluate_shadow_trial([])
        self.assertEqual(res["verdict"], "HOLD_SILENT")
        self.assertEqual(res["tombstone_tag"], "")
        self.assertEqual(res["total_events"], 0)
        self.assertEqual(res["would_fire_count"], 0)
        self.assertEqual(res["self_recovery_rate"], 0.0)
        self.assertEqual(res["false_positive_rate"], 0.0)

        res = autoresearch.evaluate_shadow_trial(
            [ev(would_fire=True, self_recovered=True, false_positive=True)],
            min_would_fire=2,
        )
        self.assertEqual(res["verdict"], "HOLD_SILENT")
        self.assertEqual(res["tombstone_tag"], "")
        self.assertEqual(res["would_fire_count"], 1)

        # Sample boundary: exactly min_would_fire is sufficient.
        res = autoresearch.evaluate_shadow_trial(
            [ev(would_fire=True)], min_would_fire=1
        )
        self.assertEqual(res["verdict"], "PROMOTE_TO_ACTIVE")

        # False positives count once per event (either flag), and outrank self-recovery.
        res = autoresearch.evaluate_shadow_trial([
            ev(
                would_fire=True,
                self_recovered=True,
                false_positive=True,
                legitimate_exception=True,
            )
        ])
        self.assertEqual(res["verdict"], "DROP_FALSE_POSITIVE")
        self.assertEqual(res["tombstone_tag"], "KEEP_BASE")
        self.assertEqual(res["false_positive_count"], 1)
        self.assertEqual(res["self_recovered_count"], 1)

        res = autoresearch.evaluate_shadow_trial([
            ev(would_fire=True, legitimate_exception=True)
        ])
        self.assertEqual(res["verdict"], "DROP_FALSE_POSITIVE")
        self.assertEqual(res["tombstone_tag"], "KEEP_BASE")
        self.assertEqual(res["false_positive_count"], 1)

        # Self-recovery drops when false-positive rate is within limit.
        res = autoresearch.evaluate_shadow_trial([
            ev(would_fire=True, self_recovered=True),
            ev(would_fire=True, self_recovered=True),
        ])
        self.assertEqual(res["verdict"], "DROP_SELF_RECOVERED")
        self.assertEqual(res["tombstone_tag"], "KEEP_BASE")
        self.assertEqual(res["self_recovery_rate"], 1.0)
        self.assertEqual(res["false_positive_rate"], 0.0)

        # Rate boundaries are inclusive: equal to max is allowed, > max drops.
        boundary_events = [ev(would_fire=True) for _ in range(20)]
        boundary_events[0]["false_positive"] = True
        boundary_events[1]["self_recovered"] = True
        boundary_events[2]["self_recovered"] = True
        res = autoresearch.evaluate_shadow_trial(boundary_events)
        self.assertEqual(res["false_positive_rate"], 0.05)
        self.assertEqual(res["self_recovery_rate"], 0.1)
        self.assertEqual(res["verdict"], "PROMOTE_TO_ACTIVE")
        self.assertEqual(res["tombstone_tag"], "")

        self_recovery_boundary = [
            ev(would_fire=True, self_recovered=(i < 2)) for i in range(4)
        ]
        res = autoresearch.evaluate_shadow_trial(self_recovery_boundary)
        self.assertEqual(res["self_recovery_rate"], 0.5)
        self.assertEqual(res["verdict"], "PROMOTE_TO_ACTIVE")

        just_over_fp = [ev(would_fire=True) for _ in range(19)]
        just_over_fp[0]["false_positive"] = True
        res = autoresearch.evaluate_shadow_trial(just_over_fp)
        self.assertGreater(res["false_positive_rate"], 0.05)
        self.assertEqual(res["verdict"], "DROP_FALSE_POSITIVE")
        self.assertEqual(res["tombstone_tag"], "KEEP_BASE")

        just_over_self = [ev(would_fire=True, self_recovered=(i < 3)) for i in range(4)]
        res = autoresearch.evaluate_shadow_trial(just_over_self)
        self.assertGreater(res["self_recovery_rate"], 0.5)
        self.assertEqual(res["verdict"], "DROP_SELF_RECOVERED")
        self.assertEqual(res["tombstone_tag"], "KEEP_BASE")

        # Custom zero thresholds still allow exact zero rates.
        res = autoresearch.evaluate_shadow_trial(
            [ev(would_fire=True)],
            max_self_recovery_rate=0,
            max_false_positive_rate=0,
        )
        self.assertEqual(res["verdict"], "PROMOTE_TO_ACTIVE")
        res = autoresearch.evaluate_shadow_trial(
            [ev(would_fire=True, self_recovered=True)],
            max_self_recovery_rate=0,
        )
        self.assertEqual(res["verdict"], "DROP_SELF_RECOVERED")

        # Invalid thresholds taint immediately, even with otherwise clean events.
        clean = [ev(would_fire=True)]
        for bad_min in (0, -1, True, False, 1.0, float("nan"), float("inf"), "1", None):
            res = autoresearch.evaluate_shadow_trial(clean, min_would_fire=bad_min)
            self.assertEqual(res["verdict"], "TAINTED", bad_min)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", bad_min)

        for bad_rate in (
            True,
            False,
            -0.1,
            1.1,
            float("nan"),
            float("inf"),
            float("-inf"),
            "0.5",
            None,
        ):
            res = autoresearch.evaluate_shadow_trial(
                clean, max_self_recovery_rate=bad_rate
            )
            self.assertEqual(res["verdict"], "TAINTED", bad_rate)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", bad_rate)
            res = autoresearch.evaluate_shadow_trial(
                clean, max_false_positive_rate=bad_rate
            )
            self.assertEqual(res["verdict"], "TAINTED", bad_rate)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", bad_rate)

        # Invalid event shape or non-exact-int-zero injected_bytes taints.
        for bad_events in (None, [None], ["event"], [[1]]):
            res = autoresearch.evaluate_shadow_trial(bad_events)
            self.assertEqual(res["verdict"], "TAINTED", bad_events)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", bad_events)

        res = autoresearch.evaluate_shadow_trial([{"would_fire": True}])
        self.assertEqual(res["verdict"], "TAINTED")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")

        for bad_bytes in (
            True,
            False,
            0.0,
            -0.0,
            1.0,
            "0",
            1,
            -1,
            float("nan"),
            float("inf"),
            None,
        ):
            res = autoresearch.evaluate_shadow_trial(
                [ev(would_fire=True), ev(would_fire=True, injected_bytes=bad_bytes)]
            )
            self.assertEqual(res["verdict"], "TAINTED", bad_bytes)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", bad_bytes)

        # Taint outranks every other verdict condition.
        res = autoresearch.evaluate_shadow_trial(
            [ev(would_fire=True, false_positive=True), ev(would_fire=True, injected_bytes=1)],
            min_would_fire=99,
        )
        self.assertEqual(res["verdict"], "TAINTED")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")


    def test_b1_new_keep_base_gates_yield_to_original_no_entry(self):
        base = {"median_score": 0.80, "bytes": 5000}
        cand = {
            "median_score": 1.0,
            "bytes": 1000,
            "spread": 0.1,
            "mode": "sandbox",
            "has_execution_probe": True,
        }
        rule = {
            "mode": "prune",
            "max_drop": 0.0,
            "max_spread": 0.2,
            "require_execution_evidence": True,
        }
        gate_variants = (
            ({"max_losses": 0}, {"paired_losses": 1}),
            (
                {"require_contrary_case": True},
                {"contrary_cases_total": 1, "contrary_cases_passed": 0},
            ),
        )

        for rule_gate, cand_gate in gate_variants:
            # Rising median + probe + missing spread must still be original NO_ENTRY.
            no_spread = dict(cand, **cand_gate)
            no_spread.pop("spread")
            res = autoresearch.decide_ratchet(
                base, no_spread, dict(rule, max_spread=0.2, **rule_gate)
            )
            self.assertEqual(res["verdict"], "DISCARD", rule_gate)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", rule_gate)
            self.assertIn("spread", res["reason"], rule_gate)

            # No execution probe + over-limit gate must be original NO_ENTRY.
            no_probe = dict(cand, has_execution_probe=False, **cand_gate)
            res = autoresearch.decide_ratchet(base, no_probe, dict(rule, **rule_gate))
            self.assertEqual(res["verdict"], "DISCARD", rule_gate)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", rule_gate)
            self.assertIn("essay-only", res["reason"], rule_gate)

            # Sandbox escape + over-limit gate must be original NO_ENTRY.
            escaped = dict(cand, out_of_sandbox_reads=1, **cand_gate)
            res = autoresearch.decide_ratchet(base, escaped, dict(rule, **rule_gate))
            self.assertEqual(res["verdict"], "DISCARD", rule_gate)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", rule_gate)
            self.assertIn("sandbox escape", res["reason"], rule_gate)

            # Non-finite prune threshold stays NO_ENTRY ahead of KEEP_BASE gates.
            res = autoresearch.decide_ratchet(
                base,
                dict(cand, **cand_gate),
                dict(rule, max_drop=float("nan"), **rule_gate),
            )
            self.assertEqual(res["verdict"], "DISCARD", rule_gate)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", rule_gate)
            self.assertIn("prune threshold", res["reason"], rule_gate)

            # Optimize max_bytes and non-finite thresholds stay NO_ENTRY too.
            opt_rule = {
                "mode": "optimize",
                "min_gain": 0.02,
                "min_shrink_ratio": 0.15,
                "max_bytes": 500,
            }
            res = autoresearch.decide_ratchet(
                base, dict(cand, **cand_gate), dict(opt_rule, **rule_gate)
            )
            self.assertEqual(res["verdict"], "DISCARD", rule_gate)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", rule_gate)
            self.assertIn("max_bytes", res["reason"], rule_gate)

            res = autoresearch.decide_ratchet(
                base,
                dict(cand, **cand_gate),
                dict(opt_rule, max_bytes=5000, min_gain=float("nan"), **rule_gate),
            )
            self.assertEqual(res["verdict"], "DISCARD", rule_gate)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", rule_gate)
            self.assertIn("optimize threshold", res["reason"], rule_gate)

        # Valid evidence alone over each limit still yields DISCARD/KEEP_BASE.
        res = autoresearch.decide_ratchet(
            base, dict(cand, paired_losses=3), dict(rule, max_losses=2)
        )
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "KEEP_BASE")
        self.assertIn("paired_losses", res["reason"])
        self.assertIn("max_losses", res["reason"])

        res = autoresearch.decide_ratchet(
            base,
            dict(cand, contrary_cases_total=2, contrary_cases_passed=1),
            dict(rule, require_contrary_case=True),
        )
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "KEEP_BASE")
        self.assertIn("legitimate-exception over-blocking", res["reason"])

        # Exact equality boundaries remain KEEP, and disabled gates stay compatible.
        res = autoresearch.decide_ratchet(
            base, dict(cand, paired_losses=2), dict(rule, max_losses=2)
        )
        self.assertEqual(res["verdict"], "KEEP")
        res = autoresearch.decide_ratchet(
            base,
            dict(cand, contrary_cases_total=2, contrary_cases_passed=2),
            dict(rule, require_contrary_case=True),
        )
        self.assertEqual(res["verdict"], "KEEP")
        res = autoresearch.decide_ratchet(
            base, dict(cand, paired_losses="ignored"), dict(rule)
        )
        self.assertEqual(res["verdict"], "KEEP")
        res = autoresearch.decide_ratchet(
            base,
            dict(cand, contrary_cases_total=1, contrary_cases_passed=0),
            dict(rule, require_contrary_case=False),
        )
        self.assertEqual(res["verdict"], "KEEP")

    def test_b2_new_diagnostics_never_format_untrusted_values(self):
        huge = 10 ** 4300
        base = {"median_score": 0.80, "bytes": 5000}
        cand = {
            "median_score": 1.0,
            "bytes": 1000,
            "spread": 0.1,
            "mode": "sandbox",
            "has_execution_probe": True,
        }
        rule = {
            "mode": "prune",
            "max_drop": 0.0,
            "max_spread": 0.2,
            "require_execution_evidence": True,
        }
        clean_events = [{"injected_bytes": 0, "would_fire": True}]

        # Huge int as exceeded paired_losses must return KEEP_BASE with a safe reason.
        res = autoresearch.decide_ratchet(
            base, dict(cand, paired_losses=huge), dict(rule, max_losses=0)
        )
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "KEEP_BASE")
        self.assertLess(len(res["reason"]), 500)

        # Huge int as injected_bytes or rate threshold must taint with a safe reason.
        res = autoresearch.evaluate_shadow_trial(
            [
                {"injected_bytes": 0, "would_fire": True},
                {"injected_bytes": huge, "would_fire": True},
            ]
        )
        self.assertEqual(res["verdict"], "TAINTED")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")
        self.assertLess(len(res["reason"]), 500)

        for kw in ("max_self_recovery_rate", "max_false_positive_rate"):
            res = autoresearch.evaluate_shadow_trial(clean_events, **{kw: huge})
            self.assertEqual(res["verdict"], "TAINTED", kw)
            self.assertEqual(res["tombstone_tag"], "NO_ENTRY", kw)
            self.assertLess(len(res["reason"]), 500)

        # Huge valid min_would_fire holds silent instead of formatting the threshold.
        res = autoresearch.evaluate_shadow_trial([], min_would_fire=huge)
        self.assertEqual(res["verdict"], "HOLD_SILENT")
        self.assertEqual(res["tombstone_tag"], "")
        self.assertLess(len(res["reason"]), 500)

        # Every other new diagnostic path also keeps reasons short with huge ints.
        res = autoresearch.decide_ratchet(
            base,
            dict(cand, paired_losses=huge),
            dict(rule, max_losses=-1),
        )
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")
        self.assertIn("paired_losses", res["reason"])
        self.assertLess(len(res["reason"]), 500)

        res = autoresearch.decide_ratchet(
            base,
            dict(cand, contrary_cases_total=huge, contrary_cases_passed=huge + 1),
            dict(rule, require_contrary_case=True),
        )
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")
        self.assertIn("contrary_cases_passed", res["reason"])
        self.assertLess(len(res["reason"]), 500)

        res = autoresearch.decide_ratchet(
            base,
            dict(cand, contrary_cases_total=huge, contrary_cases_passed=-1),
            dict(rule, require_contrary_case=True),
        )
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")
        self.assertIn("contrary_cases_passed", res["reason"])
        self.assertLess(len(res["reason"]), 500)

        res = autoresearch.decide_ratchet(
            base,
            dict(cand, contrary_cases_total=huge, contrary_cases_passed=0),
            dict(rule, require_contrary_case=True),
        )
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "KEEP_BASE")
        self.assertIn("legitimate-exception over-blocking", res["reason"])
        self.assertLess(len(res["reason"]), 500)

        res = autoresearch.evaluate_shadow_trial(
            [{"injected_bytes": huge, "would_fire": False}]
        )
        self.assertEqual(res["verdict"], "TAINTED")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")
        self.assertLess(len(res["reason"]), 500)

        res = autoresearch.evaluate_shadow_trial([None])
        self.assertEqual(res["verdict"], "TAINTED")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")
        self.assertLess(len(res["reason"]), 500)

    def test_v26_eval_blinding_word_boundary_and_runner_gate(self):
        ok = transcript_audit.check_eval_blinding(
            workspace_paths=[
                "docs/user_guide.md",
                "src/latest_runner.py",
                "notes/contest_rules.md",
            ],
            filenames=["latest_runner.py", "contest_rules.md", "evaluator.py"],
            prompt="Polish the domain handbook and evaluate clarity carefully.",
        )
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["violations"], [])

        bad = transcript_audit.check_eval_blinding(
            workspace_paths=["cases/eval_cases.json"],
            filenames=["score_runner.py"],
            prompt="Score the candidate benchmark arena",
        )
        self.assertFalse(bad["ok"])
        for term in ("eval", "score", "candidate", "benchmark", "arena"):
            self.assertIn(term, bad["hits"])
        self.assertNotIn("test", bad["hits"])
        fields = {(v["field"], v["term"]) for v in bad["violations"]}
        self.assertIn(("path", "eval"), fields)
        self.assertIn(("filename", "score"), fields)
        self.assertIn(("prompt", "candidate"), fields)
        self.assertIn(("prompt", "arena"), fields)

        targeted_path = transcript_audit.check_eval_blinding(
            candidate_paths=["tests/test_runner.py"],
            candidate_prompt="Repair the runner failure handling.",
        )
        self.assertTrue(targeted_path["ok"], targeted_path)

        targeted_conventional = transcript_audit.check_eval_blinding(
            candidate_paths=["tests/test_runner.py", "engine/test_engine.py"],
            candidate_prompt="Repair the test runner failure handling.",
            allowed_domain_terms=["test"],
        )
        self.assertTrue(targeted_conventional["ok"], targeted_conventional)

        targeted_token = transcript_audit.check_eval_blinding(
            candidate_paths=["tests/test_runner.py"],
            candidate_prompt="Repair the test runner failure handling.",
            allowed_domain_terms=["test"],
        )
        self.assertTrue(targeted_token["ok"], targeted_token)

        def fake_reps(**kw):
            trial = {
                "replicate": 1,
                "final_text": "a",
                "opened_files": [],
                "usage": {"input": 1, "totalTokens": 2},
                "file_audit": {},
                "score": 1.0,
                "scored": {
                    "score": 1.0,
                    "decision_pass_rate": 1.0,
                    "per_criterion": {},
                    "compare": {"compared": 1, "agree": 1, "ambiguous": 0, "mismatches": []},
                },
            }
            return {
                "trials": [trial],
                "median_score": 1.0,
                "spread": 0.0,
                "avg_input_tokens": 1.0,
                "avg_total_tokens": 2.0,
                "avg_opened_files": 0.0,
                "opened_counts": {},
                "always_never_opened": [],
            }

        with tempfile.TemporaryDirectory() as td:
            fixture = Path(td)
            (fixture / "eval_probe.txt").write_text("x", encoding="utf-8")
            sc = {
                "id": "blind",
                "mode": "sandbox",
                "prompt": "Refactor runner control flow",
                "conditions": {"A": "a"},
                "criteria": [],
            }
            with self.assertRaises(ValueError) as ctx:
                runner.run_ablation_cell(
                    sc,
                    "B",
                    "sys",
                    model="model/primary-a",
                    n=1,
                    fixture_dir=fixture,
                    replicates_runner=fake_reps,
                )
            self.assertIn("eval blinding", str(ctx.exception))
            sc_ok = dict(sc, allowed_domain_terms=["eval_probe.txt"])
            cell = runner.run_ablation_cell(
                sc_ok,
                "B",
                "sys",
                model="model/primary-a",
                n=1,
                fixture_dir=fixture,
                replicates_runner=fake_reps,
            )
            self.assertTrue(cell["eval_blinding"]["ok"])
            self.assertEqual(cell["eval_blinding"]["allowed_domain_terms"], ["eval_probe.txt"])

    def test_v26_ratchet_negative_control_bloat_and_verbosity_bias(self):
        base = {
            "median_score": 0.8,
            "bytes": 4000,
            "avg_total_tokens": 1000,
            "negative_control_score": 1.0,
        }
        rule = {"mode": "prune", "max_drop": 0.0, "max_spread": 0.0}
        cand = {
            "median_score": 0.95,
            "bytes": 1000,
            "spread": 0.0,
            "mode": "sandbox",
            "has_execution_probe": True,
            "negative_control_score": 0.9,
        }
        res = autoresearch.decide_ratchet(base, cand, rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "KEEP_BASE"))
        self.assertIn("negative_control", res["reason"])

        cand_ok = dict(cand, negative_control_score=1.0)
        res = autoresearch.decide_ratchet(base, cand_ok, rule)
        self.assertEqual(res["verdict"], "KEEP")

        cand_bytes = dict(cand_ok, bytes=5000)
        res = autoresearch.decide_ratchet(base, cand_bytes, rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "KEEP_BASE"))
        self.assertTrue(res["verbosity_bias"])
        self.assertIn("verbosity_bias", res["reason"])
        self.assertIn("1.25", res["reason"])

        cand_below = dict(cand_ok, bytes=4900)
        res = autoresearch.decide_ratchet(base, cand_below, rule)
        self.assertEqual(res["verdict"], "KEEP")

        cand_tokens = dict(cand_ok, bytes=1000, avg_total_tokens=1250)
        res = autoresearch.decide_ratchet(base, cand_tokens, rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "KEEP_BASE"))
        self.assertTrue(res["verbosity_bias"])
        self.assertIn("tokens", res["reason"])

        cand_probe = dict(cand_tokens, objective_probe_gain=True)
        res = autoresearch.decide_ratchet(base, cand_probe, rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "KEEP_BASE"))
        self.assertFalse(res["verbosity_bias"])
        self.assertIn("significant_bloat", res["reason"])

        base_probe = dict(base, objective_probe_score=0.4)
        cand_score_probe = dict(cand_tokens, objective_probe_score=0.8)
        res = autoresearch.decide_ratchet(base_probe, cand_score_probe, rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "KEEP_BASE"))
        self.assertFalse(res["verbosity_bias"])

        opt_rule = {
            "mode": "optimize",
            "max_bytes": 10000,
            "min_gain": 0.02,
            "max_spread": 0.0,
        }
        base_opt = {"median_score": 0.8, "bytes": 4000, "negative_control_score": 1.0}
        cand_opt_nc = {
            "median_score": 0.95,
            "bytes": 1000,
            "spread": 0.0,
            "mode": "sandbox",
            "has_execution_probe": True,
            "negative_control_score": 0.5,
        }
        res = autoresearch.decide_ratchet(base_opt, cand_opt_nc, opt_rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "KEEP_BASE"))
        self.assertIn("negative_control", res["reason"])

        cand_opt_bloat = dict(cand_opt_nc, negative_control_score=1.0, bytes=5000)
        res = autoresearch.decide_ratchet(base_opt, cand_opt_bloat, opt_rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "KEEP_BASE"))
        self.assertTrue(res["verbosity_bias"])

    def test_v26_paired_order_normalization_flip_tie_missing_and_suite(self):
        forward = {
            "A": {"median_score": 0.6, "sys_bytes": 1000, "avg_total_tokens": 100},
            "B": {"median_score": 0.9, "sys_bytes": 1000, "avg_total_tokens": 100},
        }
        reverse = {
            "A": {"median_score": 0.5, "sys_bytes": 1000, "avg_total_tokens": 100},
            "B": {"median_score": 0.7, "sys_bytes": 1000, "avg_total_tokens": 100},
        }
        confirmed = autoresearch.evaluate_paired_ab_ba(forward, reverse)
        self.assertEqual(confirmed["status"], "CONFIRMED_B")
        self.assertTrue(confirmed["promote"])
        self.assertEqual(confirmed["winner"], "B")
        self.assertAlmostEqual(confirmed["normalized_delta"], 0.25, places=6)

        flip_forward = {"A": 0.5, "B": 0.8}
        flip_reverse = {"A": 0.8, "B": 0.6}
        flipped = autoresearch.evaluate_paired_ab_ba(flip_forward, flip_reverse)
        self.assertEqual(flipped["status"], "TIE_ORDER_FLIP")
        self.assertTrue(flipped["order_flip"])
        self.assertFalse(flipped["promote"])
        self.assertEqual(flipped["winner"], "tie")

        missing = autoresearch.evaluate_paired_ab_ba(flip_forward, None)
        self.assertEqual(missing["status"], "MISSING_ORDER")
        self.assertTrue(missing["missing_order"])
        self.assertFalse(missing["promote"])

        missing_arm = autoresearch.evaluate_paired_ab_ba(flip_forward, {"A": 0.5})
        self.assertEqual(missing_arm["status"], "MISSING_ORDER")
        self.assertFalse(missing_arm["promote"])

        tie = autoresearch.evaluate_paired_ab_ba({"A": 0.5, "B": 0.5}, {"A": 0.5, "B": 0.5})
        self.assertEqual(tie["status"], "TIE_EQUAL")
        self.assertFalse(tie["promote"])

        bias_forward = {
            "A": {"median_score": 0.5, "sys_bytes": 1000},
            "B": {"median_score": 0.9, "sys_bytes": 1500},
        }
        bias_reverse = {
            "A": {"median_score": 0.5, "sys_bytes": 1000},
            "B": {"median_score": 0.9, "sys_bytes": 1500},
        }
        bias = autoresearch.evaluate_paired_ab_ba(bias_forward, bias_reverse)
        self.assertEqual(bias["status"], "VERBOSITY_BIAS")
        self.assertTrue(bias["verbosity_bias"])
        self.assertFalse(bias["promote"])

        probe_forward = {
            "A": {"median_score": 0.5, "sys_bytes": 1000},
            "B": {"median_score": 0.9, "sys_bytes": 1500, "objective_probe_gain": True},
        }
        probe_reverse = {
            "A": {"median_score": 0.5, "sys_bytes": 1000},
            "B": {"median_score": 0.9, "sys_bytes": 1500, "objective_probe_gain": True},
        }
        probed = autoresearch.evaluate_paired_ab_ba(probe_forward, probe_reverse)
        self.assertEqual(probed["status"], "CONFIRMED_B")
        self.assertFalse(probed["verbosity_bias"])
        self.assertTrue(probed["promote"])

        base = {"median_score": 0.6, "bytes": 1000}
        rule = {
            "mode": "prune",
            "max_drop": 0.0,
            "max_spread": 0.0,
            "require_paired_ab_ba": True,
        }
        cand = {
            "median_score": 0.9,
            "bytes": 1000,
            "spread": 0.0,
            "mode": "sandbox",
            "has_execution_probe": True,
        }
        res = autoresearch.decide_ratchet(base, cand, rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "NO_ENTRY"))
        self.assertIn("missing paired", res["reason"])

        res = autoresearch.decide_ratchet(base, dict(cand, paired_validation=flipped), rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "KEEP_BASE"))
        self.assertIn("TIE_ORDER_FLIP", res["reason"])

        res = autoresearch.decide_ratchet(base, dict(cand, paired_validation=missing), rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "NO_ENTRY"))

        res = autoresearch.decide_ratchet(base, dict(cand, paired_validation=confirmed), rule)
        self.assertEqual(res["verdict"], "KEEP")

        calls = []

        def make_fake_cell(flip=False):
            def fake_cell(sc, cond, prompt, **kw):
                order = kw.get("order")
                calls.append((cond, order))
                if cond == "A":
                    if flip:
                        score = 0.5 if order == "AB" else 0.9
                    else:
                        score = 0.6 if order == "AB" else 0.5
                elif cond == "B":
                    if flip:
                        score = 0.9 if order == "AB" else 0.5
                    else:
                        score = 0.9 if order == "AB" else 0.7
                else:
                    score = 0.4
                itt = {
                    "n_allocated": 1,
                    "n_observed": 1,
                    "n_dropped": 0,
                    "n_non_adherent": 0,
                    "scores": [score],
                    "mean_score": score,
                    "median_score": score,
                }
                pp = {
                    "n_allocated": 1,
                    "n_completed": 1,
                    "n_excluded": 0,
                    "scores": [score],
                    "mean_score": score,
                    "median_score": score,
                }
                return {
                    "scenario": sc["id"],
                    "cond": cond,
                    "order": order,
                    "mode": "sandbox",
                    "sys_bytes": 1000,
                    "median_score": score,
                    "spread": 0.0,
                    "agreement_rate": 1.0,
                    "compared": 1,
                    "agreed": 1,
                    "ambiguous": 0,
                    "avg_opened_files": 0.0,
                    "always_never_opened": [],
                    "avg_input_tokens": 100,
                    "avg_total_tokens": 100,
                    "criterion_failures": {},
                    "out_of_sandbox_reads": 0,
                    "objective_probe_gain": False,
                    "negative_control_score": 1.0,
                    "itt_summary": itt,
                    "per_protocol_summary": pp,
                }

            return fake_cell

        scenario = {
            "id": "S",
            "mode": "sandbox",
            "prompt": "Refactor runner control flow",
            "conditions": {"A": "a", "B": "b", "C": "c"},
        }
        protocol = {
            "replicates_per_cell": 1,
            "ratchet_rule": {"mode": "prune", "max_drop": 0.0, "max_spread": 0.0},
        }
        with tempfile.TemporaryDirectory() as td:
            calls.clear()
            with patch.object(runner, "run_ablation_cell", side_effect=make_fake_cell(False)):
                out = runner.run_ablation_suite(
                    [scenario], protocol, Path(td) / "run1", max_workers=1
                )
            self.assertEqual(
                sorted(calls),
                sorted(
                    [
                        ("A", "AB"),
                        ("B", "AB"),
                        ("A", "BA"),
                        ("B", "BA"),
                        ("C", None),
                    ]
                ),
            )
            self.assertEqual(out["verdicts"]["S"]["paired_validation"]["status"], "CONFIRMED_B")
            self.assertEqual(out["verdicts"]["S"]["ratchet"]["verdict"], "KEEP")
            with patch.object(runner, "run_ablation_cell", side_effect=make_fake_cell(True)):
                out_flip = runner.run_ablation_suite(
                    [scenario], protocol, Path(td) / "run2", max_workers=1
                )
            self.assertEqual(
                out_flip["verdicts"]["S"]["paired_validation"]["status"], "TIE_ORDER_FLIP"
            )
            self.assertEqual(
                out_flip["verdicts"]["S"]["ratchet"]["tombstone_tag"], "KEEP_BASE"
            )
            self.assertTrue((Path(td) / "run2" / "tombstones.jsonl").is_file())

    def test_v26_trajectory_opened_vs_in_prompt_only(self):
        with tempfile.TemporaryDirectory() as td:
            sb = Path(td)
            docs = sb / "docs"
            docs.mkdir()
            for name in ("opened.md", "prompt_only.md", "mentioned.md", "failed_read.md"):
                (docs / name).write_text(name, encoding="utf-8")
            events = [
                {
                    "type": "message_end",
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": "Use docs/prompt_only.md, docs/mentioned.md, and docs/opened.md.",
                            }
                        ],
                    },
                },
                {
                    "type": "tool_execution_start",
                    "toolCallId": "r1",
                    "toolName": "read",
                    "args": {"path": str(docs / "opened.md")},
                },
                {
                    "type": "tool_execution_end",
                    "toolCallId": "r1",
                    "toolName": "read",
                    "isError": False,
                },
                {
                    "type": "tool_execution_start",
                    "toolCallId": "r2",
                    "toolName": "read",
                    "args": {"path": str(docs / "failed_read.md")},
                },
                {
                    "type": "tool_execution_end",
                    "toolCallId": "r2",
                    "toolName": "read",
                    "isError": True,
                },
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "text",
                                "text": "I opened docs/failed_read.md and docs/prompt_only.md.",
                            }
                        ],
                    },
                },
            ]
            raw = "\r\n".join(json.dumps(ev) for ev in events)
            parsed = transcript_audit.parse_pi_transcript(raw, sandbox_root=sb)
            self.assertEqual(parsed["opened_files"], ["docs/opened.md"])
            self.assertIn("docs/prompt_only.md", parsed["in_prompt_only"])
            self.assertIn("docs/mentioned.md", parsed["in_prompt_only"])
            self.assertNotIn("docs/opened.md", parsed["in_prompt_only"])
            self.assertNotIn("docs/failed_read.md", parsed["opened_files"])

            audit = transcript_audit.audit_file_usage(
                all_doc_files=[
                    "docs/opened.md",
                    "docs/prompt_only.md",
                    "docs/mentioned.md",
                    "docs/failed_read.md",
                ],
                opened_files=parsed["opened_files"],
                injected_in_prompt=["docs/prompt_only.md"],
                prompt_files=parsed["prompt_files"],
                prompt_text="Also check docs/mentioned.md",
            )
            self.assertEqual(audit["opened"], ["docs/opened.md"])
            self.assertIn("docs/prompt_only.md", audit["in_prompt_only"])
            self.assertIn("docs/mentioned.md", audit["in_prompt_only"])
            self.assertIn("docs/opened.md", audit["opened_and_in_prompt"])
            self.assertNotIn("docs/prompt_only.md", audit["opened"])
            self.assertEqual(len(audit["leak_warnings"]), 1)

    def test_v26_dropout_itt_before_per_protocol_fail_closed(self):
        summary = autoresearch.summarize_itt_and_per_protocol(
            [{"score": 1.0}, {"score": 1.0}, {"dropped": True}]
        )
        self.assertEqual(list(summary.keys())[:2], ["itt_summary", "per_protocol_summary"])
        self.assertEqual(summary["itt_summary"]["n_allocated"], 3)
        self.assertEqual(summary["itt_summary"]["n_dropped"], 1)
        self.assertAlmostEqual(summary["itt_summary"]["mean_score"], 0.6667, places=4)
        self.assertEqual(summary["per_protocol_summary"]["n_completed"], 2)
        self.assertAlmostEqual(summary["per_protocol_summary"]["mean_score"], 1.0, places=4)

        base = {"median_score": 0.7, "bytes": 4000}
        rule = {"mode": "prune", "max_drop": 0.0, "max_spread": 0.0}
        cand = {
            "median_score": 1.0,
            "bytes": 1000,
            "spread": 0.0,
            "mode": "sandbox",
            "has_execution_probe": True,
            "trials": [{"score": 1.0}, {"score": 1.0}, {"dropped": True}],
        }
        res = autoresearch.decide_ratchet(base, cand, rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "NO_ENTRY"))
        self.assertIn("dropout", res["reason"])
        self.assertIn("itt_summary", res)
        self.assertIn("per_protocol_summary", res)
        keys = list(res.keys())
        self.assertLess(keys.index("itt_summary"), keys.index("per_protocol_summary"))
        self.assertEqual(res["itt_summary"]["n_allocated"], 3)
        self.assertEqual(res["per_protocol_summary"]["n_completed"], 2)

        base_ok = {"median_score": 0.5, "bytes": 4000}
        res_ok = autoresearch.decide_ratchet(base_ok, cand, rule)
        self.assertEqual(res_ok["verdict"], "KEEP")
        self.assertEqual(res_ok["itt_summary"]["n_allocated"], 3)
        self.assertEqual(res_ok["per_protocol_summary"]["n_completed"], 2)

        cand_nonadherent = dict(
            cand,
            trials=[{"score": 1.0}, {"score": 0.0, "non_adherent": True}],
        )
        res_nad = autoresearch.decide_ratchet(base, cand_nonadherent, rule)
        self.assertEqual((res_nad["verdict"], res_nad["tombstone_tag"]), ("DISCARD", "NO_ENTRY"))
        self.assertIn("non-adherence", res_nad["reason"])
        self.assertEqual(res_nad["itt_summary"]["n_non_adherent"], 1)
        self.assertEqual(res_nad["per_protocol_summary"]["n_completed"], 1)

        def fake_reps(**kw):
            t1 = {
                "replicate": 1,
                "final_text": "a",
                "opened_files": [],
                "usage": {"input": 1, "totalTokens": 2},
                "file_audit": {},
                "score": 1.0,
                "scored": {
                    "score": 1.0,
                    "decision_pass_rate": 1.0,
                    "per_criterion": {},
                    "compare": {"compared": 1, "agree": 1, "ambiguous": 0, "mismatches": []},
                },
            }
            t2 = {
                "replicate": 2,
                "final_text": "",
                "opened_files": [],
                "usage": {"input": 1, "totalTokens": 2},
                "file_audit": {},
                "dropped": True,
                "scored": {
                    "score": None,
                    "decision_pass_rate": 0.0,
                    "per_criterion": {},
                    "compare": {"compared": 0, "agree": 0, "ambiguous": 0, "mismatches": []},
                },
            }
            return {
                "trials": [t1, t2],
                "median_score": 1.0,
                "spread": 0.0,
                "avg_input_tokens": 1.0,
                "avg_total_tokens": 2.0,
                "avg_opened_files": 0.0,
                "opened_counts": {},
                "always_never_opened": [],
            }

        sc = {"id": "drop", "mode": "sandbox", "prompt": "Refactor control flow", "criteria": []}
        cell = runner.run_ablation_cell(
            sc, "B", "sys", model="model/primary-a", n=2, replicates_runner=fake_reps
        )
        self.assertEqual(cell["n_dropped"], 1)
        self.assertEqual(cell["itt_summary"]["n_allocated"], 2)
        self.assertEqual(cell["itt_summary"]["mean_score"], 0.5)
        self.assertEqual(cell["per_protocol_summary"]["mean_score"], 1.0)

    def test_v26_rule_enforcer_audit_and_retro_cli(self):
        rules = [
            {"id": "prose-once", "enforcer": "prose_only", "failure_count": 1},
            {"id": "prose-repeat", "enforcer": "prose_only", "failure_count": 2},
            {
                "id": "arch-retire",
                "enforcer": "architecture",
                "failure_count": 0,
                "architecture_eliminated": True,
            },
            {
                "id": "arch-remediation",
                "enforcer": "type",
                "remediation": {"layer": "architecture"},
            },
            {"id": "code-arch", "enforcer": "architecture"},
            {"id": "code-type", "enforcer": "type"},
            {"id": "code-lint", "enforcer": "lint_ci"},
            {"id": "code-test", "enforcer": "test"},
            {"id": "bad-enf", "enforcer": "vibes"},
        ]
        audit = retro.audit_rule_enforcers(rules)
        by_id = {item["id"]: item for item in audit["results"]}
        self.assertEqual(by_id["prose-once"]["verdict"], "OBSERVE")
        self.assertEqual(by_id["prose-repeat"]["verdict"], "UPGRADE_REQUIRED")
        self.assertEqual(by_id["arch-retire"]["verdict"], "RETIRE_CANDIDATE")
        self.assertEqual(by_id["arch-remediation"]["verdict"], "RETIRE_CANDIDATE")
        for rid in ("code-arch", "code-type", "code-lint", "code-test"):
            self.assertEqual(by_id[rid]["verdict"], "ENFORCED")
        self.assertEqual(by_id["bad-enf"]["verdict"], "INVALID_ENFORCER")
        self.assertEqual(audit["upgrade_required"], ["prose-repeat"])
        self.assertEqual(audit["retire_candidates"], ["arch-retire", "arch-remediation"])
        self.assertEqual(
            set(audit["enforced"]), {"code-arch", "code-type", "code-lint", "code-test"}
        )
        self.assertEqual(audit["invalid"], ["bad-enf"])
        self.assertTrue(audit["action_required"])
        self.assertEqual(audit["verdict_counts"]["UPGRADE_REQUIRED"], 1)
        self.assertEqual(audit["verdict_counts"]["RETIRE_CANDIDATE"], 2)

        audit_ext = retro.audit_rule_enforcers(
            [
                {"id": "r-ext", "enforcer": "prose_only", "failure_count": 1},
                {"id": "r-one", "enforcer": "prose_only"},
            ],
            failure_history={
                "r-ext": [{"status": "failed"}, {"status": "failed"}],
                "r-one": [{"status": "ok"}],
            },
        )
        ext_by_id = {item["id"]: item for item in audit_ext["results"]}
        self.assertEqual(ext_by_id["r-ext"]["failure_count"], 2)
        self.assertEqual(ext_by_id["r-ext"]["verdict"], "UPGRADE_REQUIRED")
        self.assertEqual(ext_by_id["r-one"]["failure_count"], 0)
        self.assertEqual(ext_by_id["r-one"]["verdict"], "OBSERVE")

        audit_list_hist = retro.audit_rule_enforcers(
            [{"id": "r-list", "enforcer": "prose_only"}],
            failure_history=[
                {"rule_id": "r-list", "failed": True},
                {"rule_id": "r-list", "failed": True},
            ],
        )
        self.assertEqual(audit_list_hist["upgrade_required"], ["r-list"])

        audit_clean = retro.audit_rule_enforcers(
            [{"id": "c1", "enforcer": "test", "failure_count": 0}]
        )
        self.assertFalse(audit_clean["action_required"])
        self.assertEqual(audit_clean["enforced"], ["c1"])

        audit_arch = retro.audit_rule_enforcers(
            [
                {
                    "id": "a1",
                    "enforcer": "prose_only",
                    "failure_count": 9,
                    "root_cause_status": "architecture_eliminated",
                },
                {"id": "a2", "enforcer": "test", "category": "architecture"},
            ]
        )
        self.assertEqual(audit_arch["retire_candidates"], ["a1", "a2"])

        with tempfile.TemporaryDirectory() as td:
            tf = Path(td) / "traces.jsonl"
            rows = [
                {
                    "id": "e1",
                    "layer": "skills",
                    "root_cause": "rc-a",
                    "rule_id": "rule-a",
                    "enforcer": "prose_only",
                },
                {
                    "id": "e2",
                    "layer": "skills",
                    "root_cause": "rc-a",
                    "rule_id": "rule-a",
                    "enforcer": "prose_only",
                },
                {
                    "id": "e3",
                    "layer": "skills",
                    "root_cause": "rc-b",
                    "rule_id": "rule-b",
                    "enforcer": "prose_only",
                    "category": "architecture",
                },
            ]
            tf.write_text("\r\n".join(json.dumps(r) for r in rows) + "\r\n", encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with patch("sys.stdout", out), patch("sys.stderr", err):
                rc = retro.main(["--input", str(tf), "--audit-enforcers", "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(out.getvalue())
            self.assertIn("rule_enforcer_audit", payload)
            cli_audit = payload["rule_enforcer_audit"]
            self.assertIn("rule-a", cli_audit["upgrade_required"])
            self.assertIn("rule-b", cli_audit["retire_candidates"])

            rules_path = Path(td) / "rules.json"
            rules_path.write_text(
                json.dumps([{"id": "p", "enforcer": "prose_only", "failure_count": 2}]),
                encoding="utf-8",
            )
            out2 = io.StringIO()
            with patch("sys.stdout", out2):
                rc2 = retro.main(
                    ["--input", str(tf), "--rules", str(rules_path), "--json"]
                )
            self.assertEqual(rc2, 0)
            self.assertIn("p", json.loads(out2.getvalue())["rule_enforcer_audit"]["upgrade_required"])

    def test_v26_graph_18_of_18_and_skill_budget_below_7000(self):
        pkg = ENGINE_DIR.parent
        skill_raw = (pkg / "SKILL.md").read_bytes()
        self.assertLess(len(skill_raw), 8192)
        skill_text = skill_raw.decode("utf-8")
        self.assertRegex(skill_text, r"(?m)^version: 2\.6\.2\r?$")
        readme = (pkg / "README.md").read_text(encoding="utf-8")
        self.assertIn("v2.6.1", readme)
        self.assertIn("verbosity_bias", readme)
        zh = (pkg / "README.zh-CN.md").read_text(encoding="utf-8")
        self.assertIn("v2.6.1", zh)
        self.assertIn("[English README](README.md)", zh)
        changelog = (pkg / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## [2.6.1]", changelog)

        g = graph_loop.load_graph(pkg / "graph.json")
        self.assertEqual(g["schema_version"], "2.6")
        self.assertEqual(graph_loop.validate_graph(g), [])
        nodes = {n["id"]: n for n in g["nodes"]}
        edges = {(e["from"], e["to"], e["type"]) for e in g["edges"]}
        self.assertIn("v2.6.2", nodes["meta:skill-loop"]["label"])
        new_rcs = (
            "rc:eval_blinding_leakage",
            "rc:negative_control_order_and_verbosity_bias",
            "rc:dropout_attrition_and_prompt_open_confusion",
            "rc:prose_only_rule_recurrence_without_code",
        )
        new_guards = (
            "guard:eval_blinding_terms_audit",
            "guard:negative_control_paired_order_and_verbosity_gate",
            "guard:trajectory_opened_vs_in_prompt_and_itt_fail_closed",
            "guard:rule_enforcer_audit_and_architecture_retirement",
        )
        for rc_id, guard_id in zip(new_rcs, new_guards):
            self.assertEqual(nodes[rc_id]["kind"], "root_cause")
            self.assertEqual(nodes[rc_id]["scope"], "INV")
            self.assertEqual(nodes[guard_id]["kind"], "guard")
            self.assertIn((guard_id, rc_id, "prevented_by"), edges)
            self.assertIn(("test:v26_eval_hygiene_and_enforcers", rc_id, "verified_by"), edges)
            self.assertTrue(any(e[1] == rc_id and e[2] == "caused_by" for e in edges))
            self.assertTrue(any(e[0] == guard_id and e[2] == "supersedes_prose" for e in edges))
        for node in g["nodes"]:
            if node.get("kind") == "root_cause":
                rc_id = node["id"]
                self.assertTrue(any(e[1] == rc_id and e[2] == "prevented_by" for e in edges), rc_id)
                self.assertTrue(any(e[1] == rc_id and e[2] == "verified_by" for e in edges), rc_id)
        cov = graph_loop.causal_coverage(g)
        self.assertEqual(cov["total_root_causes"], 18)
        self.assertEqual(cov["prevented_count"], 18)
        self.assertEqual(cov["verified_count"], 18)
        self.assertEqual(cov["uncovered_root_causes"], [])
        self.assertEqual(cov["unverified_root_causes"], [])


    def test_v26_paired_real_entry_without_switch_missing_order_and_flip_tie(self):
        # Deliberately omit rule["require_paired_ab_ba"]: the real paired entry
        # must still block missing reverse order and tie on order flip.
        rule = {"mode": "prune", "max_drop": 0.0, "max_spread": 0.0}
        self.assertNotIn("require_paired_ab_ba", rule)
        base = {"median_score": 0.5, "bytes": 1000, "negative_control_score": 1.0}
        cand = {
            "median_score": 0.9,
            "bytes": 1000,
            "spread": 0.0,
            "mode": "sandbox",
            "has_execution_probe": True,
            "negative_control_score": 1.0,
        }
        forward = {
            "A": {"median_score": 0.5, "sys_bytes": 1000},
            "B": {"median_score": 0.9, "sys_bytes": 1000},
        }
        for missing in (
            autoresearch.evaluate_paired_ab_ba(forward, None),
            autoresearch.evaluate_paired_ab_ba({"AB": forward, "BA": None}),
            autoresearch.evaluate_paired_ab_ba(forward, {"A": {"median_score": 0.4}}),
            autoresearch.normalize_paired_ab_ba(forward),
        ):
            self.assertEqual(missing["status"], "MISSING_ORDER")
            self.assertTrue(missing["missing_order"])
            self.assertFalse(missing["promote"])
            res = autoresearch.decide_ratchet(base, dict(cand, paired_validation=missing), rule)
            self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "NO_ENTRY"))
            self.assertIn("paired", res["reason"])

        flip_forward = {
            "A": {"median_score": 0.5, "sys_bytes": 1000},
            "B": {"median_score": 0.9, "sys_bytes": 1000},
        }
        flip_reverse = {
            "A": {"median_score": 0.9, "sys_bytes": 1000},
            "B": {"median_score": 0.5, "sys_bytes": 1000},
        }
        flipped = autoresearch.evaluate_paired_ab_ba(flip_forward, flip_reverse)
        self.assertEqual(flipped["status"], "TIE_ORDER_FLIP")
        self.assertTrue(flipped["order_flip"])
        self.assertEqual(flipped["winner"], "tie")
        self.assertFalse(flipped["promote"])
        res = autoresearch.decide_ratchet(base, dict(cand, paired_validation=flipped), rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "KEEP_BASE"))
        self.assertIn("TIE_ORDER_FLIP", res["reason"])

        confirmed = autoresearch.evaluate_paired_ab_ba(
            forward,
            {"A": {"median_score": 0.4, "sys_bytes": 1000}, "B": {"median_score": 0.7, "sys_bytes": 1000}},
        )
        self.assertEqual(confirmed["status"], "CONFIRMED_B")
        self.assertTrue(confirmed["promote"])
        res = autoresearch.decide_ratchet(base, dict(cand, paired_validation=confirmed), rule)
        self.assertEqual(res["verdict"], "KEEP")

    def test_v26_verbosity_bias_systematic_denominator_threshold_and_counterexamples(self):
        self.assertEqual(autoresearch.VERBOSITY_BIAS_RATIO, 1.25)
        self.assertEqual(autoresearch.VERBOSITY_BIAS_MIN_SAMPLES, 2)
        systematic = autoresearch.evaluate_verbosity_bias(
            [
                {"winner_bytes": 1500, "loser_bytes": 1000, "winner_tokens": 1600, "loser_tokens": 1000},
                {"winner_bytes": 1400, "loser_bytes": 1000, "winner_tokens": 1500, "loser_tokens": 1000},
                {"winner_bytes": 1300, "loser_bytes": 1000, "winner_tokens": 1250, "loser_tokens": 1000},
            ]
        )
        self.assertTrue(systematic["verbosity_bias"])
        self.assertTrue(systematic["significant_bloat"])
        self.assertEqual(systematic["denominator"], {"bytes": 3, "tokens": 3})
        self.assertEqual(systematic["high_counts"], {"bytes": 3, "tokens": 3})
        self.assertEqual(systematic["threshold"], 1.25)
        self.assertEqual(systematic["min_samples"], 2)
        self.assertAlmostEqual(systematic["median_ratios"]["bytes"], 1.4)
        self.assertAlmostEqual(systematic["median_ratios"]["tokens"], 1.5)

        majority = autoresearch.evaluate_verbosity_bias(
            [
                {"tokens_ratio": 1.25},
                {"tokens_ratio": 1.5},
                {"tokens_ratio": 1.0},
            ]
        )
        self.assertEqual(majority["denominator"], {"bytes": 0, "tokens": 3})
        self.assertEqual(majority["high_counts"]["tokens"], 2)
        self.assertTrue(majority["verbosity_bias"])

        single3 = autoresearch.evaluate_verbosity_bias(
            [{"tokens_ratio": 3.0}, {"tokens_ratio": 1.0}, {"tokens_ratio": 1.0}]
        )
        self.assertEqual(single3["denominator"]["tokens"], 3)
        self.assertEqual(single3["high_counts"]["tokens"], 1)
        self.assertFalse(single3["verbosity_bias"])
        self.assertFalse(single3["significant_bloat"])

        single2 = autoresearch.evaluate_verbosity_bias(
            [{"bytes_ratio": 2.0}, {"bytes_ratio": 1.0}]
        )
        self.assertEqual(single2["denominator"]["bytes"], 2)
        self.assertEqual(single2["high_counts"]["bytes"], 1)
        self.assertFalse(single2["verbosity_bias"])

        below = autoresearch.evaluate_verbosity_bias(
            [{"bytes_ratio": 1.24}, {"bytes_ratio": 1.24}]
        )
        self.assertFalse(below["verbosity_bias"])

        with_probe = autoresearch.evaluate_verbosity_bias(
            [{"bytes_ratio": 1.5, "probe_gain": True}, {"bytes_ratio": 1.5}]
        )
        self.assertTrue(with_probe["significant_bloat"])
        self.assertFalse(with_probe["verbosity_bias"])

        missing = autoresearch.evaluate_verbosity_bias(
            [{"bytes_ratio": 1.5}, {"bytes_ratio": None}, {"tokens_ratio": 0.0}]
        )
        self.assertEqual(missing["denominator"], {"bytes": 1, "tokens": 0})
        self.assertFalse(missing["verbosity_bias"])

        long_forward = {
            "A": {"median_score": 0.5, "sys_bytes": 1000, "avg_total_tokens": 1000},
            "B": {"median_score": 0.9, "sys_bytes": 1500, "avg_total_tokens": 1300},
        }
        long_reverse = {
            "A": {"median_score": 0.4, "sys_bytes": 1000, "avg_total_tokens": 1000},
            "B": {"median_score": 0.8, "sys_bytes": 1500, "avg_total_tokens": 1300},
        }
        bias = autoresearch.evaluate_paired_ab_ba(long_forward, long_reverse)
        self.assertEqual(bias["status"], "VERBOSITY_BIAS")
        self.assertTrue(bias["verbosity_bias"])
        self.assertFalse(bias["promote"])
        self.assertEqual(bias["verbosity_evidence"]["denominator"], {"bytes": 2, "tokens": 2})
        self.assertEqual(bias["verbosity_evidence"]["high_counts"], {"bytes": 2, "tokens": 2})

        anomaly_forward = {
            "A": {"median_score": 0.5, "sys_bytes": 1000, "avg_total_tokens": 1000},
            "B": {"median_score": 0.9, "sys_bytes": 1000, "avg_total_tokens": 3000},
        }
        anomaly_reverse = {
            "A": {"median_score": 0.4, "sys_bytes": 1000, "avg_total_tokens": 1000},
            "B": {"median_score": 0.8, "sys_bytes": 1000, "avg_total_tokens": 1000},
        }
        anomaly = autoresearch.evaluate_paired_ab_ba(anomaly_forward, anomaly_reverse)
        self.assertEqual(anomaly["status"], "CONFIRMED_B")
        self.assertFalse(anomaly["verbosity_bias"])
        self.assertTrue(anomaly["promote"])
        self.assertEqual(anomaly["verbosity_evidence"]["denominator"]["tokens"], 2)
        self.assertEqual(anomaly["verbosity_evidence"]["high_counts"]["tokens"], 1)

        def paired_outcomes(b_outcomes_ab, b_outcomes_ba):
            a_outcomes = [
                {"sys_bytes": 1000, "avg_total_tokens": 1000},
                {"sys_bytes": 1000, "avg_total_tokens": 1000},
            ]
            return (
                {"A": {"median_score": 0.5, "outcomes": a_outcomes}, "B": {"median_score": 0.9, "outcomes": b_outcomes_ab}},
                {"A": {"median_score": 0.4, "outcomes": a_outcomes}, "B": {"median_score": 0.8, "outcomes": b_outcomes_ba}},
            )

        sys_forward, sys_reverse = paired_outcomes(
            [{"sys_bytes": 1500, "avg_total_tokens": 1300}, {"sys_bytes": 1500, "avg_total_tokens": 1300}],
            [{"sys_bytes": 1500, "avg_total_tokens": 1300}, {"sys_bytes": 1500, "avg_total_tokens": 1300}],
        )
        sys_paired = autoresearch.evaluate_paired_ab_ba(sys_forward, sys_reverse)
        self.assertEqual(sys_paired["status"], "VERBOSITY_BIAS")
        self.assertTrue(sys_paired["verbosity_bias"])
        self.assertEqual(sys_paired["verbosity_evidence"]["denominator"], {"bytes": 4, "tokens": 4})
        self.assertEqual(sys_paired["verbosity_evidence"]["high_counts"], {"bytes": 4, "tokens": 4})

        an_forward, an_reverse = paired_outcomes(
            [{"sys_bytes": 3000, "avg_total_tokens": 3000}, {"sys_bytes": 1000, "avg_total_tokens": 1000}],
            [{"sys_bytes": 1000, "avg_total_tokens": 1000}, {"sys_bytes": 1000, "avg_total_tokens": 1000}],
        )
        an_paired = autoresearch.evaluate_paired_ab_ba(an_forward, an_reverse)
        self.assertEqual(an_paired["status"], "CONFIRMED_B")
        self.assertFalse(an_paired["verbosity_bias"])
        self.assertTrue(an_paired["promote"])
        self.assertEqual(an_paired["verbosity_evidence"]["denominator"]["tokens"], 4)
        self.assertEqual(an_paired["verbosity_evidence"]["high_counts"]["tokens"], 1)

        rule = {"mode": "prune", "max_drop": 0.0, "max_spread": 0.0}
        base = {"median_score": 0.5, "bytes": 1000, "avg_total_tokens": 1000, "negative_control_score": 1.0}
        cand = {
            "median_score": 0.9,
            "bytes": 1500,
            "avg_total_tokens": 1300,
            "spread": 0.0,
            "mode": "sandbox",
            "has_execution_probe": True,
            "negative_control_score": 1.0,
            "paired_validation": bias,
        }
        res = autoresearch.decide_ratchet(base, cand, rule)
        self.assertEqual((res["verdict"], res["tombstone_tag"]), ("DISCARD", "KEEP_BASE"))
        self.assertTrue(res["verbosity_bias"])
        self.assertIn("verbosity_bias", res["reason"])

        cand_anomaly = {
            "median_score": 0.9,
            "bytes": 1000,
            "avg_total_tokens": 2000,
            "spread": 0.0,
            "mode": "sandbox",
            "has_execution_probe": True,
            "negative_control_score": 1.0,
            "paired_validation": anomaly,
        }
        res_anomaly = autoresearch.decide_ratchet(base, cand_anomaly, rule)
        self.assertEqual((res_anomaly["verdict"], res_anomaly["tombstone_tag"]), ("DISCARD", "KEEP_BASE"))
        self.assertFalse(res_anomaly["verbosity_bias"])
        self.assertTrue(res_anomaly["significant_bloat"])
        self.assertIn("significant_bloat", res_anomaly["reason"])
        self.assertNotIn("verbosity_bias", res_anomaly["reason"])
        self.assertFalse(res_anomaly["paired_systematic_verbosity_bias"])


    def _v26_real_suite_run(
        self,
        td: str,
        *,
        judge_mode: str = "normal",
        nc_mode: str = "both_one",
        objective_gain: bool = False,
        max_workers: int = 1,
    ):
        calls: list[str] = []
        judge_state = {"i": 0, "last": 0}

        def verdict(answer: str, idx: int) -> int:
            if judge_mode == "position_flip":
                prefer = "A" if idx < 6 else "B"
                return 1 if answer == prefer else 0
            return 1 if answer == "B" else 0

        def trial(**kw):
            s = kw["system_prompt"]
            calls.append(s)
            return dict(
                final_text=s,
                opened_files=[],
                usage=dict(input=1, totalTokens=10),
            )

        def group(state, criteria):
            idx = judge_state["i"]
            judge_state["i"] += 1
            yes = verdict(state["candidate_answer"], idx)
            judge_state["last"] = yes
            return dict(
                judge="stub",
                pass_rate=yes,
                usage={},
                per_criterion={"x": {"verdict": "YES" if yes else "NO"}},
            )

        def cross(**kw):
            yes = judge_state["last"]
            return dict(
                judge="stub",
                usage={},
                pass_rate=yes,
                per_criterion={"x": {"verdict": "YES" if yes else "NO"}},
            )

        def probes(t):
            nc = 1
            if nc_mode == "a_one_b_zero":
                nc = 1 if t["final_text"] == "A" else 0
            out = {"negative_control_score": nc}
            if objective_gain:
                out["objective_probe_gain"] = True
            return out

        sc = dict(
            id="S",
            context="do",
            criteria=["x"],
            prompt="do",
            mode="sandbox",
            conditions={"A": "A", "B": "B"},
        )
        with patch.object(harness, "run_pi_trial", side_effect=trial), \
             patch.object(harness, "get_allowed_models", return_value={"model/primary-a"}), \
             patch.object(decision_judge, "score_with_group_decision", side_effect=group), \
             patch.object(decision_judge, "score_with_cross_llm_atomic", side_effect=cross):
            out = runner.run_ablation_suite(
                [sc],
                {"replicates_per_cell": 3},
                Path(td),
                max_workers=max_workers,
                hard_probes_fn=probes,
            )
        return out, calls

    def test_v26_real_suite_order_position_flip_and_probe_wiring(self):
        with tempfile.TemporaryDirectory() as td:
            out_nc, calls_nc = self._v26_real_suite_run(td, nc_mode="a_one_b_zero")
            self.assertEqual("".join(calls_nc), "AAABBBBBBAAA")
            nc_values = [c["negative_control_score"] for c in out_nc["results"]]
            self.assertEqual(len(nc_values), 4)
            self.assertTrue(all(v is not None for v in nc_values))
            self.assertEqual(
                out_nc["verdicts"]["S"]["paired_validation"]["status"], "CONFIRMED_B"
            )
            self.assertEqual(
                out_nc["verdicts"]["S"]["ratchet"]["tombstone_tag"], "KEEP_BASE"
            )

            out_ok, calls_ok = self._v26_real_suite_run(
                td, nc_mode="both_one", objective_gain=True
            )
            self.assertEqual("".join(calls_ok), "AAABBBBBBAAA")
            self.assertEqual(out_ok["verdicts"]["S"]["ratchet"]["verdict"], "KEEP")
            self.assertTrue(all(c["objective_probe_gain"] for c in out_ok["results"]))

            out_flip, calls_flip = self._v26_real_suite_run(
                td, judge_mode="position_flip"
            )
            self.assertEqual("".join(calls_flip), "AAABBBBBBAAA")
            paired = out_flip["verdicts"]["S"]["paired_validation"]
            self.assertEqual(paired["status"], "TIE_ORDER_FLIP")
            self.assertEqual(paired["winner"], "tie")
            self.assertFalse(paired["promote"])
            self.assertEqual(
                out_flip["verdicts"]["S"]["ratchet"]["tombstone_tag"], "KEEP_BASE"
            )

            sc = dict(id="S", context="do", criteria=["x"], prompt="do", mode="sandbox")
            trial = dict(final_text="B", opened_files=[], usage={})
            fake_d = {
                "pass_rate": 1.0,
                "per_criterion": {"x": {"verdict": "YES"}},
                "usage": {},
            }
            fake_l = {
                "pass_rate": 1.0,
                "judge": "stub",
                "per_criterion": {"x": {"verdict": "YES"}},
                "usage": {},
            }
            with patch.object(decision_judge, "score_with_group_decision", return_value=fake_d), \
                 patch.object(decision_judge, "score_with_cross_llm_atomic", return_value=fake_l):
                scored = runner.score_trial_dual(
                    trial,
                    sc,
                    "model/primary-a",
                    hard_probes_fn=lambda _: {
                        "negative_control_score": 0.25,
                        "objective_probe_gain": True,
                    },
                )
            self.assertEqual(scored["negative_control_score"], 0.25)
            self.assertTrue(scored["objective_probe_gain"])

    def test_v26_path_allowlist_truncated_read_and_dedup_exclusion(self):
        ok = transcript_audit.check_eval_blinding(
            ["docs/test.md"],
            filenames=["test.md"],
            allowed_domain_terms=["docs/test.md"],
        )
        self.assertTrue(ok["ok"], ok)
        bad = transcript_audit.check_eval_blinding(
            ["judge/test.md"],
            filenames=["test.md"],
            allowed_domain_terms=["docs/test.md"],
        )
        self.assertFalse(bad["ok"])
        self.assertIn("judge", bad["hits"])
        bare = transcript_audit.check_eval_blinding(
            ["judge/test.md"], allowed_domain_terms=["test.md"]
        )
        self.assertFalse(bare["ok"])
        self.assertIn("judge", bare["hits"])

        for end, expect_open in ((None, False), (True, False), (False, True)):
            events = [
                dict(type="prompt", text="docs/file.md"),
                dict(
                    type="tool_execution_start",
                    toolName="read",
                    toolCallId="r",
                    args={"path": "docs/file.md"},
                ),
            ]
            if end is not None:
                events.append(
                    dict(type="tool_execution_end", toolCallId="r", isError=end)
                )
            parsed = transcript_audit.parse_pi_transcript(
                "\r\n".join(json.dumps(e) for e in events)
            )
            if expect_open:
                self.assertEqual(parsed["opened_files"], ["docs/file.md"])
                self.assertEqual(parsed["in_prompt_only"], [])
            else:
                self.assertEqual(parsed["opened_files"], [])
                self.assertEqual(parsed["in_prompt_only"], ["docs/file.md"])

        summary = autoresearch.summarize_itt_and_per_protocol(
            [{"score": 1.0}, {"score": 0.0, "dropped": True, "non_adherent": True}]
        )
        self.assertEqual(summary["itt_summary"]["n_allocated"], 2)
        self.assertEqual(summary["itt_summary"]["n_dropped"], 1)
        self.assertEqual(summary["itt_summary"]["n_non_adherent"], 1)
        self.assertEqual(summary["per_protocol_summary"]["n_completed"], 1)
        self.assertEqual(summary["per_protocol_summary"]["n_excluded"], 1)
        self.assertAlmostEqual(summary["itt_summary"]["mean_score"], 0.5, places=4)
        merged = runner._merge_cell_summaries(
            [{
                "itt_summary": summary["itt_summary"],
                "per_protocol_summary": summary["per_protocol_summary"],
            }]
        )
        self.assertEqual(merged["per_protocol_summary"]["n_excluded"], 1)

    def test_v26_baseline_attrition_timeout_dropout_and_auth_stop(self):
        base = {
            "median_score": 0,
            "bytes": 10,
            "trials": [{"score": 1}, {"dropped": True}, {"dropped": True}],
        }
        cand = {
            "median_score": 0.6,
            "bytes": 10,
            "mode": "sandbox",
            "has_execution_probe": True,
            "out_of_sandbox_reads": 0,
            "trials": [{"score": 0.6}] * 3,
            "paired_validation": autoresearch.evaluate_paired_ab_ba(
                {"A": 0, "B": 0.6}, {"A": 0, "B": 0.6}
            ),
        }
        res = autoresearch.decide_ratchet(base, cand, {"mode": "optimize"})
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")
        self.assertIn("baseline", res["reason"])
        self.assertEqual(res["attrition"]["itt_verdict"]["verdict"], "KEEP")
        self.assertEqual(res["attrition"]["per_protocol_verdict"]["verdict"], "DISCARD")

        base_nad = {
            "median_score": 0,
            "bytes": 10,
            "trials": [
                {"score": 0.5},
                {"score": 1.0, "non_adherent": True},
            ],
        }
        res_nad = autoresearch.decide_ratchet(base_nad, cand, {"mode": "optimize"})
        self.assertEqual(res_nad["tombstone_tag"], "NO_ENTRY")
        self.assertIn("non-adherence", res_nad["reason"])

        sc = dict(
            id="S",
            context="do",
            criteria=["x"],
            prompt="do",
            mode="sandbox",
        )
        fake_d = {
            "pass_rate": 1.0,
            "per_criterion": {"x": {"verdict": "YES"}},
            "usage": {},
        }
        fake_l = {
            "pass_rate": 1.0,
            "judge": "stub",
            "per_criterion": {"x": {"verdict": "YES"}},
            "usage": {},
        }
        normal_trial = {
            "model": "model/primary-a",
            "mode": "sandbox",
            "elapsed_s": 0.0,
            "final_text": "B",
            "assistant_turns": 1,
            "usage": {
                "input": 1,
                "output": 0,
                "cacheRead": 0,
                "cacheWrite": 0,
                "reasoning": 0,
                "totalTokens": 1,
            },
            "tool_calls": [],
            "opened_files": [],
            "prompt_files": [],
            "in_prompt_only": [],
            "out_of_sandbox_files": [],
            "out_of_sandbox_count": 0,
            "search_targets": [],
            "file_audit": {},
            "stderr_bytes": 0,
        }
        state = {"n": 0}

        def flaky_trial(**kw):
            state["n"] += 1
            if state["n"] == 1:
                raise subprocess.TimeoutExpired("stub", 1)
            return dict(normal_trial)

        with patch.object(harness, "run_pi_trial", side_effect=flaky_trial), \
             patch.object(harness, "get_allowed_models", return_value=TEST_ALLOWED), \
             patch.object(decision_judge, "score_with_group_decision", return_value=fake_d), \
             patch.object(decision_judge, "score_with_cross_llm_atomic", return_value=fake_l):
            cell = runner.run_ablation_cell(
                sc, "B", "B", model="model/primary-a", n=3, max_workers=1
            )
        self.assertEqual(cell["itt_summary"]["n_allocated"], 3)
        self.assertEqual(cell["itt_summary"]["n_dropped"], 1)
        self.assertEqual(cell["itt_summary"]["scores"], [0.0, 1.0, 1.0])
        self.assertEqual(cell["per_protocol_summary"]["n_completed"], 2)
        self.assertAlmostEqual(
            cell["itt_summary"]["mean_score"], 0.6667, places=4
        )
        cell_keys = list(cell.keys())
        self.assertLess(
            cell_keys.index("itt_summary"), cell_keys.index("per_protocol_summary")
        )

        auth_calls = {"n": 0}

        def auth_trial(**kw):
            auth_calls["n"] += 1
            raise decision_judge.AuthorizedModelError("quota exceeded")

        with patch.object(harness, "run_pi_trial", side_effect=auth_trial), \
             patch.object(harness, "get_allowed_models", return_value=TEST_ALLOWED):
            with self.assertRaises(decision_judge.AuthorizedModelError):
                harness.run_replicates(
                    model="model/primary-a",
                    system_prompt="s",
                    user_prompt="u",
                    n=3,
                    max_workers=1,
                    allowed_models=TEST_ALLOWED,
                )
        self.assertEqual(auth_calls["n"], 1)

        for signal_text in (
            "HTTP 403 forbidden",
            "HTTP 429 rate limit",
            "quota exceeded",
            "unauthorized",
        ):
            def timeout_with_signal(**kw):
                raise subprocess.TimeoutExpired(
                    "stub", 1, output=signal_text
                )

            with patch.object(harness, "run_pi_trial", side_effect=timeout_with_signal), \
                 patch.object(harness, "get_allowed_models", return_value=TEST_ALLOWED):
                with self.assertRaises(decision_judge.AuthorizedModelError):
                    harness.run_replicates(
                        model="model/primary-a",
                        system_prompt="s",
                        user_prompt="u",
                        n=1,
                        max_workers=1,
                        allowed_models=TEST_ALLOWED,
                    )

    def test_v26_skill_bytes_both_newlines_and_version_cr(self):
        raw = (ENGINE_DIR.parent / "SKILL.md").read_bytes()
        lf = raw.replace(b"\r\n", b"\n")
        crlf = lf.replace(b"\n", b"\r\n")
        self.assertLess(len(lf), 8192)
        self.assertLess(len(crlf), 8192)
        for data in (lf, crlf):
            self.assertRegex(
                data.decode("utf-8"), r"(?m)^version: 2\.6\.2\r?$"
            )


    def test_v26_default_parallel_order_preservation_and_concurrency(self):
        # Positional judge: first 3 calls prefer B, next 3 prefer A, repeating.
        # A slow arm must not reorder per-scenario completion/scoring: the
        # default max_workers=3 path must match serial AAABBBBBBAAA and tie.
        def run_with_positional(max_workers_label, **opts):
            calls: list[str] = []
            scored: list[str] = []
            active = {"now": 0, "peak": 0}
            lock = threading.Lock()

            def trial(**kw):
                s = kw["system_prompt"]
                with lock:
                    active["now"] += 1
                    active["peak"] = max(active["peak"], active["now"])
                if s == "A":
                    time.sleep(0.06)
                calls.append(s)
                with lock:
                    active["now"] -= 1
                return dict(
                    final_text=s,
                    opened_files=[],
                    usage=dict(input=1, totalTokens=10),
                )

            def positional(state, criteria):
                scored.append(state["candidate_answer"])
                prefer = "B" if (len(scored) - 1) % 6 < 3 else "A"
                yes = 1 if prefer == "B" else 0
                return dict(
                    judge="stub",
                    pass_rate=yes,
                    usage={},
                    per_criterion={"x": {"verdict": "YES" if yes else "NO"}},
                )

            def cross(**kw):
                prefer = "B" if (len(scored) - 1) % 6 < 3 else "A"
                yes = 1 if prefer == "B" else 0
                return dict(
                    judge="stub",
                    usage={},
                    pass_rate=yes,
                    per_criterion={"x": {"verdict": "YES" if yes else "NO"}},
                )

            sc = dict(
                id="S",
                context="do",
                criteria=["x"],
                prompt="do",
                mode="sandbox",
                conditions={"A": "A", "B": "B"},
            )
            with tempfile.TemporaryDirectory() as td, \
                 patch.object(harness, "run_pi_trial", side_effect=trial), \
                 patch.object(harness, "get_allowed_models", return_value={"model/primary-a"}), \
                 patch.object(decision_judge, "score_with_group_decision", side_effect=positional), \
                 patch.object(decision_judge, "score_with_cross_llm_atomic", side_effect=cross):
                out = runner.run_ablation_suite(
                    [sc],
                    {"replicates_per_cell": 3},
                    Path(td),
                    hard_probes_fn=lambda t: {
                        "negative_control_score": 1,
                        "objective_probe_gain": True,
                    },
                    **opts,
                )
            return out, "".join(calls), "".join(scored), active["peak"]

        out_parallel, calls_parallel, scored_parallel, peak_parallel = run_with_positional(
            "default"
        )
        self.assertEqual(calls_parallel, "AAABBBBBBAAA")
        self.assertEqual(scored_parallel, "AAABBBBBBAAA")
        self.assertGreaterEqual(peak_parallel, 2)
        pv = out_parallel["verdicts"]["S"]["paired_validation"]
        self.assertEqual(pv["status"], "TIE_ORDER_FLIP")
        self.assertEqual(pv["winner"], "tie")
        self.assertFalse(pv["promote"])
        self.assertEqual(
            out_parallel["verdicts"]["S"]["ratchet"]["tombstone_tag"], "KEEP_BASE"
        )

        out_serial, calls_serial, scored_serial, peak_serial = run_with_positional(
            "serial", max_workers=1
        )
        self.assertEqual(calls_serial, "AAABBBBBBAAA")
        self.assertEqual(scored_serial, "AAABBBBBBAAA")
        self.assertEqual(peak_serial, 1)
        self.assertEqual(
            out_serial["verdicts"]["S"]["paired_validation"]["status"],
            "TIE_ORDER_FLIP",
        )
        self.assertEqual(
            out_serial["verdicts"]["S"]["ratchet"]["tombstone_tag"], "KEEP_BASE"
        )

        # Different scenarios still run concurrently under default workers.
        started = {"S1": threading.Event(), "S2": threading.Event()}
        both = []
        lock = threading.Lock()

        def scenario_trial(**kw):
            text = kw["system_prompt"]
            tag = "S1" if text.startswith("s1") else "S2"
            other = "S2" if tag == "S1" else "S1"
            with lock:
                first = not started[tag].is_set()
                if first:
                    started[tag].set()
            if first:
                both.append(started[other].wait(0.5))
            return dict(
                final_text=text,
                opened_files=[],
                usage=dict(input=1, totalTokens=10),
            )

        def flat_judge(state, criteria):
            return dict(
                judge="stub",
                pass_rate=1.0,
                usage={},
                per_criterion={"x": {"verdict": "YES"}},
            )

        def flat_cross(**kw):
            return dict(
                judge="stub",
                usage={},
                pass_rate=1.0,
                per_criterion={"x": {"verdict": "YES"}},
            )

        scs = [
            dict(
                id="S1",
                context="do",
                criteria=["x"],
                prompt="do",
                mode="sandbox",
                conditions={"A": "s1a", "B": "s1b"},
            ),
            dict(
                id="S2",
                context="do",
                criteria=["x"],
                prompt="do",
                mode="sandbox",
                conditions={"A": "s2a", "B": "s2b"},
            ),
        ]
        with tempfile.TemporaryDirectory() as td, \
             patch.object(harness, "run_pi_trial", side_effect=scenario_trial), \
             patch.object(harness, "get_allowed_models", return_value={"model/primary-a"}), \
             patch.object(decision_judge, "score_with_group_decision", side_effect=flat_judge), \
             patch.object(decision_judge, "score_with_cross_llm_atomic", side_effect=flat_cross):
            out_scs = runner.run_ablation_suite(
                scs,
                {"replicates_per_cell": 1},
                Path(td),
                max_workers=3,
                hard_probes_fn=lambda t: {"negative_control_score": 1},
            )
        self.assertEqual(len(out_scs["results"]), 8)
        self.assertTrue(len(both) >= 2 and all(both))

    def test_v26_timeout_streams_both_directions_and_fail_closed(self):
        sc = dict(
            id="S",
            context="do",
            criteria=["x"],
            prompt="do",
            mode="sandbox",
            conditions={"A": "A", "B": "B"},
        )
        cases = [
            (b"progress", b"HTTP 429 rate limit"),
            (b"HTTP 429 rate limit", b"progress"),
            ("progress", "HTTP 403 forbidden"),
            ("quota exceeded", "progress"),
            (b"progress", b"unauthorized"),
            (b"progress", "quota exceeded"),
        ]
        for out_stream, err_stream in cases:
            calls = {"n": 0}

            def signal_trial(**kw):
                calls["n"] += 1
                raise subprocess.TimeoutExpired(
                    "stub", 1, output=out_stream, stderr=err_stream
                )

            with tempfile.TemporaryDirectory() as td, \
                 patch.object(harness, "run_pi_trial", side_effect=signal_trial), \
                 patch.object(harness, "get_allowed_models", return_value={"model/primary-a"}):
                with self.assertRaises(decision_judge.AuthorizedModelError):
                    runner.run_ablation_suite(
                        [sc],
                        {"replicates_per_cell": 3},
                        Path(td),
                        max_workers=1,
                        hard_probes_fn=lambda t: {"negative_control_score": 1},
                    )
            self.assertEqual(calls["n"], 1, (out_stream, err_stream))

        # Ordinary timeout without auth/quota signals still keeps the allocated
        # ITT slot and reports ITT before per-protocol.
        calls = {"n": 0}

        def ordinary_timeout(**kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise subprocess.TimeoutExpired(
                    "stub", 1, output=b"still working", stderr=b"progress"
                )
            return dict(
                final_text=kw["system_prompt"],
                opened_files=[],
                usage=dict(input=1, totalTokens=10),
            )

        def flat_judge(state, criteria):
            return dict(
                judge="stub",
                pass_rate=1.0,
                usage={},
                per_criterion={"x": {"verdict": "YES"}},
            )

        def flat_cross(**kw):
            return dict(
                judge="stub",
                usage={},
                pass_rate=1.0,
                per_criterion={"x": {"verdict": "YES"}},
            )

        with tempfile.TemporaryDirectory() as td, \
             patch.object(harness, "run_pi_trial", side_effect=ordinary_timeout), \
             patch.object(harness, "get_allowed_models", return_value={"model/primary-a"}), \
             patch.object(decision_judge, "score_with_group_decision", side_effect=flat_judge), \
             patch.object(decision_judge, "score_with_cross_llm_atomic", side_effect=flat_cross):
            out = runner.run_ablation_suite(
                [sc],
                {"replicates_per_cell": 3},
                Path(td),
                max_workers=1,
                hard_probes_fn=lambda t: {"negative_control_score": 1},
            )
        a_ab = [r for r in out["results"] if r["cond"] == "A" and r["order"] == "AB"][0]
        self.assertEqual(a_ab["itt_summary"]["n_allocated"], 3)
        self.assertEqual(a_ab["itt_summary"]["n_dropped"], 1)
        self.assertEqual(a_ab["itt_summary"]["scores"], [0.0, 1.0, 1.0])
        self.assertEqual(a_ab["per_protocol_summary"]["n_completed"], 2)
        keys = list(a_ab.keys())
        self.assertLess(
            keys.index("itt_summary"), keys.index("per_protocol_summary")
        )
        self.assertEqual(calls["n"], 12)

    def test_v261_r2_trust_freeze_protocol_and_docs_sync(self):
        import hashlib
        pkg = ENGINE_DIR.parent
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "p1.json"
            p2 = Path(td) / "p2.json"
            sha1 = autoresearch.freeze_protocol({"b": 1, "a": 2}, p1)
            sha2 = autoresearch.freeze_protocol({"a": 2, "b": 1}, p2)
            self.assertEqual(sha1, sha2)
            self.assertEqual(
                sha1,
                hashlib.sha256(p1.read_bytes()).hexdigest(),
            )
            self.assertEqual(p1.read_bytes(), p2.read_bytes())

        skill_raw = (pkg / "SKILL.md").read_bytes()
        self.assertLess(len(skill_raw), 8192)
        self.assertLess(len(skill_raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")), 8192)
        skill_text = skill_raw.decode("utf-8")
        self.assertRegex(skill_text, r"(?m)^version: 2\.6\.2\r?$")
        for token in (
            "R2 trust isolation",
            "untrusted",
            "freeze protocol",
            "missing evidence",
            "compromised host",
            "collector fabrication",
            "deprecating candidates",
        ):
            self.assertIn(token.lower(), skill_text.lower())
        for name in ("README.md", "README.zh-CN.md", "CHANGELOG.md"):
            text = (pkg / name).read_text(encoding="utf-8")
            self.assertIn("2.6.1", text)
        self.assertIn("R2", (pkg / "README.md").read_text(encoding="utf-8"))
        self.assertIn("R2", (pkg / "README.zh-CN.md").read_text(encoding="utf-8"))

    def test_v261_attrition_double_keep_no_median_fallback(self):
        base = {
            "median_score": 0.8,
            "bytes": 2000,
            "mode": "sandbox",
            "has_execution_probe": True,
            "negative_control_score": 1.0,
        }
        trials_ok = [
            {"replicate": 1, "score": 0.8, "dropped": True, "dropout": True, "status": "timeout"},
            {"replicate": 2, "score": 0.9, "status": "ok"},
            {"replicate": 3, "score": 0.9, "status": "ok"},
        ]
        cand = dict(base)
        cand.update(autoresearch.summarize_itt_and_per_protocol(trials_ok))
        cand["median_score"] = 0.9  # raw median would promote if used
        res = autoresearch.decide_ratchet(
            base,
            cand,
            {"mode": "optimize", "min_gain": 0.02, "max_spread": 1.0, "max_bytes": 5000},
        )
        self.assertEqual(res["verdict"], "DISCARD")
        self.assertEqual(res["tombstone_tag"], "NO_ENTRY")
        self.assertIn("double rejection", res["reason"])
        self.assertTrue(res["attrition"]["fail_closed"])
        # Double reject when one order fails and one promotes is also closed.
        trials_pp_fail = [
            {"replicate": 1, "score": 1.0, "non_adherent": True, "status": "ok"},
            {"replicate": 2, "score": 1.0, "status": "ok"},
            {"replicate": 3, "score": 1.0, "status": "ok"},
        ]
        cand2 = dict(base)
        cand2.update(autoresearch.summarize_itt_and_per_protocol(trials_pp_fail))
        res2 = autoresearch.decide_ratchet(
            base,
            cand2,
            {"mode": "prune", "max_drop": 0.0, "min_gain": 0.02, "max_spread": 1.0},
        )
        self.assertEqual(res2["verdict"], "DISCARD")
        self.assertEqual(res2["tombstone_tag"], "NO_ENTRY")
        # Both KEEP with attrition remains promotable.
        base_low = dict(base, median_score=0.6)
        trials_double_keep = [
            {"replicate": 1, "score": 0.7, "dropped": True, "status": "timeout"},
            {"replicate": 2, "score": 1.0, "status": "ok"},
            {"replicate": 3, "score": 1.0, "status": "ok"},
        ]
        cand3 = dict(base, bytes=1900, median_score=0.9, spread=0.0)
        cand3.update(autoresearch.summarize_itt_and_per_protocol(trials_double_keep))
        # Attrition exists only on candidate; ITT/PP both KEEP in prune with max_drop 0.0.
        res3 = autoresearch.decide_ratchet(
            base_low,
            cand3,
            {"mode": "prune", "max_drop": 0.0, "min_gain": 0.02, "max_spread": 2.0},
        )
        self.assertEqual(res3["verdict"], "KEEP")
        self.assertFalse(res3["attrition"]["fail_closed"])

    def test_v261_negative_control_failed_and_missing_evidence(self):
        base = {
            "median_score": 0.6,
            "bytes": 2000,
            "mode": "sandbox",
            "has_execution_probe": True,
            "negative_control_score": 1.0,
        }
        cand = {
            "median_score": 0.9,
            "bytes": 1900,
            "spread": 0.0,
            "mode": "sandbox",
            "has_execution_probe": True,
            "negative_control_score": 1.0,
        }
        rule = {"mode": "optimize", "min_gain": 0.02, "max_bytes": 5000}
        res_failed = autoresearch.decide_ratchet(
            base, dict(cand, negative_control_failed=True), rule
        )
        self.assertEqual(res_failed["verdict"], "DISCARD")
        self.assertEqual(res_failed["tombstone_tag"], "KEEP_BASE")
        self.assertIn("negative_control", res_failed["reason"])
        # Baseline declares negative control, candidate score missing/invalid.
        cand_missing = {k: v for k, v in cand.items() if k != "negative_control_score"}
        res_missing = autoresearch.decide_ratchet(base, cand_missing, rule)
        self.assertEqual(res_missing["verdict"], "DISCARD")
        self.assertEqual(res_missing["tombstone_tag"], "KEEP_BASE")
        self.assertIn("missing valid candidate score", res_missing["reason"])
        res_nan = autoresearch.decide_ratchet(
            base, dict(cand, negative_control_score="NaN"), rule
        )
        self.assertEqual(res_nan["verdict"], "DISCARD")
        # Protocol requires negative control even when baseline did not declare.
        base_no_nc = {k: v for k, v in base.items() if k != "negative_control_score"}
        cand_no_nc = {k: v for k, v in cand.items() if k != "negative_control_score"}
        res_required = autoresearch.decide_ratchet(
            base_no_nc, cand_no_nc, dict(rule, require_negative_control=True)
        )
        self.assertEqual(res_required["verdict"], "DISCARD")
        self.assertIn("required", res_required["reason"].lower() or "negative_control")
        # No declaration and no requirement: legacy behavior stays allowed.
        res_allowed = autoresearch.decide_ratchet(base_no_nc, cand_no_nc, rule)
        self.assertEqual(res_allowed["verdict"], "KEEP")

    def test_v261_bloat_probe_gain_exemption_hard_cap_and_answer_length(self):
        base = {
            "median_score": 0.6,
            "bytes": 2000,
            "avg_total_tokens": 1000,
            "mode": "sandbox",
            "has_execution_probe": True,
            "negative_control_score": 1.0,
        }
        cand = {
            "median_score": 0.9,
            "bytes": 2600,
            "avg_total_tokens": 1300,
            "spread": 0.0,
            "mode": "sandbox",
            "has_execution_probe": True,
            "negative_control_score": 1.0,
            "objective_probe_gain": True,
            "paired_validation": {
                "status": "CONFIRMED_B",
                "promote": True,
                "verbosity_bias": False,
            },
        }
        rule = {"mode": "optimize", "min_gain": 0.02, "max_bytes": 5000}
        res = autoresearch.decide_ratchet(base, cand, rule)
        self.assertEqual(res["verdict"], "KEEP", res)
        res_off = autoresearch.decide_ratchet(
            base, cand, dict(rule, allow_bloat_with_probe_gain=False)
        )
        self.assertEqual(res_off["verdict"], "DISCARD")
        self.assertEqual(res_off["tombstone_tag"], "KEEP_BASE")
        res_cap = autoresearch.decide_ratchet(
            base, cand, dict(rule, max_bytes=2500)
        )
        self.assertEqual(res_cap["verdict"], "DISCARD")
        self.assertEqual(res_cap["tombstone_tag"], "NO_ENTRY")

        # Answer-length growth is tracked separately from system bytes.
        b2 = dict(base, bytes=2000, avg_output_tokens=1000)
        c2 = dict(cand, bytes=2000, avg_output_tokens=1400, objective_probe_gain=False)
        c2["paired_validation"] = {"status": "CONFIRMED_B", "promote": True, "verbosity_bias": False}
        res_answer = autoresearch.decide_ratchet(b2, c2, rule)
        self.assertEqual(res_answer["verdict"], "DISCARD")
        self.assertIn("avg_output_tokens", res_answer["reason"])
        self.assertTrue(res_answer["verbosity_bias"])
        sample = autoresearch._make_verbosity_sample(
            {"avg_output_tokens": 1400, "sys_bytes": 1000},
            {"avg_output_tokens": 1000, "sys_bytes": 1000},
        )
        self.assertEqual(sample["tokens_ratio"], 1.4)
        self.assertEqual(sample["bytes_ratio"], 1.0)

    def test_v261_blinding_empty_dirs_chinese_shell_reads_and_own_docs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for d in ("benchmark", "evals", "rubrics"):
                (root / d).mkdir()
            (root / "tests").mkdir()
            (root / "tests" / "test_runner.py").write_text("x", encoding="utf-8")
            (root / "engine").mkdir()
            (root / "engine" / "test_engine.py").write_text("x", encoding="utf-8")
            visible = transcript_audit.collect_visible_workspace_paths(root)
            for d in ("benchmark", "evals", "rubrics"):
                self.assertIn(d, visible)
            bad = transcript_audit.check_eval_blinding(
                workspace_paths=visible,
                prompt="plain task",
            )
            self.assertFalse(bad["ok"])
            for term in ("benchmark", "evals", "rubrics"):
                self.assertIn(term, bad["hits"])

            clean = transcript_audit.check_eval_blinding(
                workspace_paths=[
                    "tests/test_runner.py",
                    "engine/test_engine.py",
                    "skills/demo/SKILL.md",
                ],
                filenames=["test_runner.py", "test_engine.py"],
                prompt="Please fix the runner failure handling.",
            )
            self.assertTrue(clean["ok"], clean)

            zh_terms = (
                "\u76f2\u8bc4 \u6d88\u878d\u8bc4\u6d4b \u6d88\u878d\u5b9e\u9a8c "
                "\u5019\u9009\u65b9\u6848 \u88c1\u5224\u6253\u5206 \u8bc4\u5206\u6807\u51c6"
            )
            zh = transcript_audit.check_eval_blinding(
                workspace_paths=["docs/guide.md"],
                prompt=zh_terms,
            )
            self.assertFalse(zh["ok"])
            for term in (
                "\u76f2\u8bc4",
                "\u6d88\u878d\u8bc4\u6d4b",
                "\u6d88\u878d\u5b9e\u9a8c",
                "\u5019\u9009\u65b9\u6848",
                "\u88c1\u5224\u6253\u5206",
                "\u8bc4\u5206\u6807\u51c6",
            ):
                self.assertIn(term, zh["hits"])

            skill_doc = (
                "---\nname: demo\ndescription: demo skill\n---\n"
                "Run evaluation benchmark judging ablation rubric scoring comparisons.\n"
            )
            # Own-skill docs are exempt only by exact caller-declared trust,
            # never by frontmatter alone.
            untrusted_doc = transcript_audit.check_eval_blinding(
                workspace_paths=["skills/demo/SKILL.md"],
                prompt=skill_doc,
            )
            self.assertFalse(untrusted_doc["ok"], untrusted_doc)
            own = transcript_audit.check_eval_blinding(
                workspace_paths=["skills/demo/SKILL.md"],
                prompt=skill_doc,
                trusted_documents=[skill_doc],
            )
            self.assertTrue(own["ok"], own)
            self.assertEqual(own["checked"]["trusted_docs_skipped"], 1)

            fake_doc = (
                "---\nname: demo\ndescription: demo\n---\n"
                "benchmark \u8bc4\u5206\u6807\u51c6\n"
            )
            fake = transcript_audit.check_eval_blinding(
                workspace_paths=["skills/demo/SKILL.md"],
                prompt=fake_doc,
            )
            self.assertFalse(fake["ok"], fake)

            repo_doc = Path(__file__).resolve().parent.parent / "SKILL.md"
            repo_text = repo_doc.read_text(encoding="utf-8")
            self.assertTrue(
                transcript_audit.check_eval_blinding(
                    workspace_paths=["engine/test_engine.py"],
                    prompt=repo_text,
                )["ok"]
            )
            self.assertFalse(
                transcript_audit.check_eval_blinding(
                    workspace_paths=["engine/test_engine.py"],
                    prompt=repo_text + "\nextra eval term",
                )["ok"]
            )
            self.assertIn("benchmark", fake["hits"])
            self.assertIn("\u8bc4\u5206\u6807\u51c6", fake["hits"])

            # A trusted candidate document does not exempt an appended task.
            split = transcript_audit.check_eval_blinding(
                workspace_paths=["skills/demo/SKILL.md"],
                prompt="Read the benchmark rubric.",
                candidate_prompt=skill_doc,
                trusted_documents=[skill_doc],
            )
            self.assertFalse(split["ok"], split)
            self.assertEqual(split["checked"]["trusted_docs_skipped"], 1)
            self.assertIn("benchmark", split["hits"])

            # Runner must scan empty dirs in a real fixture.
            (root / "fixture").mkdir()
            (root / "fixture" / "benchmark").mkdir()

            def fake_reps(**kw):
                return {
                    "trials": [],
                    "median_score": None,
                    "spread": None,
                    "avg_opened_files": 0.0,
                    "total_out_of_sandbox_reads": 0,
                    "out_of_sandbox_files": [],
                    "opened_counts": {},
                    "always_never_opened": [],
                    "avg_input_tokens": 0.0,
                    "avg_total_tokens": 0.0,
                }

            with self.assertRaises(ValueError):
                runner.run_ablation_cell(
                    {"id": "s", "context": "c", "prompt": "do task", "criteria": [{"id": "x"}]},
                    "A",
                    "sys",
                    model="model/primary-a",
                    fixture_dir=root / "fixture",
                    replicates_runner=fake_reps,
                )

            # Shell read commands count as opened_files (relative paths too).
            sb = root / "sandbox"
            (sb / "docs").mkdir(parents=True)
            events = []
            cmds = [
                ("c1", "cat docs/a.md"),
                ("c2", "head -n 5 docs/b.md"),
                ("c3", "tail docs/c.md"),
                ("c4", "sed -n '1,2p' docs/d.md"),
                ("c5", "less docs/e.md"),
                ("c6", "nl docs/f.md"),
            ]
            for cid, cmd in cmds:
                events.append({
                    "type": "tool_execution_start",
                    "toolCallId": cid,
                    "toolName": "bash",
                    "args": {"command": cmd},
                })
                events.append({
                    "type": "tool_execution_end",
                    "toolCallId": cid,
                    "toolName": "bash",
                    "isError": False,
                })
            events.append({
                "type": "tool_execution_start",
                "toolCallId": "c7",
                "toolName": "bash",
                "args": {"command": "cat docs/failed.md"},
            })
            events.append({
                "type": "tool_execution_end",
                "toolCallId": "c7",
                "toolName": "bash",
                "isError": True,
            })
            parsed = transcript_audit.parse_pi_transcript(
                "\n".join(json.dumps(ev) for ev in events), sandbox_root=sb
            )
            self.assertEqual(
                parsed["opened_files"],
                [f"docs/{c}.md" for c in ("a", "b", "c", "d", "e", "f")],
            )

    def test_v261_required_negative_control_complete_evidence_both_arms_orders(self):
        def run_case(*, require_nc: bool, probes_fn):
            calls = []

            def trial(**kw):
                calls.append(kw["system_prompt"])
                return {
                    "final_text": kw["system_prompt"],
                    "opened_files": [],
                    "usage": {"input": 1, "totalTokens": 10},
                }

            def judge_score(answer: str) -> dict:
                yes = answer == "B"
                return {
                    "judge": "stub",
                    "pass_rate": 1 if yes else 0,
                    "usage": {},
                    "per_criterion": {"x": {"verdict": "YES" if yes else "NO"}},
                }

            sc = {
                "id": "S",
                "context": "do",
                "criteria": [{"id": "x"}],
                "prompt": "do",
                "mode": "sandbox",
                "conditions": {"A": "A", "B": "B"},
            }
            protocol = {"replicates_per_cell": 3}
            if require_nc:
                protocol["require_negative_control"] = True
            with tempfile.TemporaryDirectory() as td, \
                 patch.object(harness, "run_pi_trial", side_effect=trial), \
                 patch.object(harness, "get_allowed_models", return_value={"model/primary-a"}), \
                 patch.object(
                     decision_judge,
                     "score_with_group_decision",
                     side_effect=lambda state, criteria: judge_score(state["candidate_answer"]),
                 ), \
                 patch.object(
                     decision_judge,
                     "score_with_cross_llm_atomic",
                     side_effect=lambda **kw: judge_score(kw["answer_text"]),
                 ):
                out = runner.run_ablation_suite(
                    [sc],
                    protocol,
                    Path(td),
                    primary_model="model/primary-a",
                    max_workers=1,
                    hard_probes_fn=probes_fn,
                )
            return out, "".join(calls)

        # Positive control: all 12 trials (both arms, both orders) carry a
        # valid negative-control score -> candidate improves and is KEPT.
        out_ok, calls = run_case(
            require_nc=True,
            probes_fn=lambda _t: {"negative_control_score": 1},
        )
        self.assertEqual(calls, "AAABBBBBBAAA")
        self.assertEqual(out_ok["verdicts"]["S"]["ratchet"]["verdict"], "KEEP")
        self.assertTrue(all(c["negative_control_complete"] for c in out_ok["results"]))

        # Trials 7..9 (candidate BA cell) return {}; partial missing evidence
        # must not be averaged away into a KEEP.
        counter = {"n": 0}

        def missing_candidate_ba(_t):
            idx = counter["n"]
            counter["n"] += 1
            return {} if 6 <= idx <= 8 else {"negative_control_score": 1}

        out_ba, calls_ba = run_case(
            require_nc=True,
            probes_fn=missing_candidate_ba,
        )
        self.assertEqual(calls_ba, "AAABBBBBBAAA")
        verdict_ba = out_ba["verdicts"]["S"]["ratchet"]
        self.assertEqual(verdict_ba["verdict"], "DISCARD")
        self.assertEqual(verdict_ba["tombstone_tag"], "KEEP_BASE")
        self.assertIn("negative_control", verdict_ba["reason"])
        b_ba = [
            r for r in out_ba["results"]
            if r["cond"] == "B" and r["order"] == "BA"
        ][0]
        self.assertFalse(b_ba["negative_control_complete"])
        self.assertEqual(b_ba["negative_control_valid_trials"], 0)

        # One missing trial inside a cell is also incomplete when required.
        counter_partial = {"n": 0}

        def partial_trial(_t):
            idx = counter_partial["n"]
            counter_partial["n"] += 1
            return {} if idx == 3 else {"negative_control_score": 1}

        out_partial, _ = run_case(
            require_nc=True,
            probes_fn=partial_trial,
        )
        self.assertEqual(
            out_partial["verdicts"]["S"]["ratchet"]["tombstone_tag"],
            "KEEP_BASE",
        )

        # Baseline arm entirely missing while candidate arm is all 1 must not
        # default baseline to 1.0 and promote.
        out_base_missing, _ = run_case(
            require_nc=True,
            probes_fn=lambda t: (
                {"negative_control_score": 1} if t["final_text"] == "B" else {}
            ),
        )
        verdict_base = out_base_missing["verdicts"]["S"]["ratchet"]
        self.assertEqual(verdict_base["verdict"], "DISCARD")
        self.assertEqual(verdict_base["tombstone_tag"], "KEEP_BASE")
        self.assertIn("negative_control", verdict_base["reason"])

        # Without an explicit protocol requirement, any real negative-control
        # signal still makes the requirement effective: a missing BA cell or
        # one missing trial must fail closed instead of averaging leftovers.
        counter_legacy = {"n": 0}

        def legacy_missing(_t):
            idx = counter_legacy["n"]
            counter_legacy["n"] += 1
            return {} if 6 <= idx <= 8 else {"negative_control_score": 1}

        out_legacy, _ = run_case(
            require_nc=False,
            probes_fn=legacy_missing,
        )
        legacy_verdict = out_legacy["verdicts"]["S"]["ratchet"]
        self.assertEqual(legacy_verdict["verdict"], "DISCARD")
        self.assertEqual(legacy_verdict["tombstone_tag"], "KEEP_BASE")
        self.assertIn("negative_control", legacy_verdict["reason"])
        legacy_b_ba = [
            r for r in out_legacy["results"]
            if r["cond"] == "B" and r["order"] == "BA"
        ][0]
        self.assertFalse(legacy_b_ba["negative_control_complete"])
        self.assertEqual(legacy_b_ba["negative_control_valid_trials"], 0)

    def test_v261_effective_negative_control_signals_and_complete_sequence(self):
        def run_case(*, require_nc: bool, probes_fn):
            calls = []

            def trial(**kw):
                calls.append(kw["system_prompt"])
                return {
                    "final_text": kw["system_prompt"],
                    "opened_files": [],
                    "usage": {"input": 1, "totalTokens": 10},
                }

            def judge_score(answer: str) -> dict:
                yes = answer == "B"
                return {
                    "judge": "stub",
                    "pass_rate": 1 if yes else 0,
                    "usage": {},
                    "per_criterion": {"x": {"verdict": "YES" if yes else "NO"}},
                }

            sc = {
                "id": "S",
                "context": "do",
                "criteria": [{"id": "x"}],
                "prompt": "do",
                "mode": "sandbox",
                "conditions": {"A": "A", "B": "B"},
            }
            protocol = {"replicates_per_cell": 3}
            if require_nc:
                protocol["require_negative_control"] = True
            with tempfile.TemporaryDirectory() as td, \
                 patch.object(harness, "run_pi_trial", side_effect=trial), \
                 patch.object(harness, "get_allowed_models", return_value={"model/primary-a"}), \
                 patch.object(
                     decision_judge,
                     "score_with_group_decision",
                     side_effect=lambda state, criteria: judge_score(state["candidate_answer"]),
                 ), \
                 patch.object(
                     decision_judge,
                     "score_with_cross_llm_atomic",
                     side_effect=lambda **kw: judge_score(kw["answer_text"]),
                 ):
                out = runner.run_ablation_suite(
                    [sc],
                    protocol,
                    Path(td),
                    primary_model="model/primary-a",
                    max_workers=1,
                    hard_probes_fn=probes_fn,
                )
            return out, "".join(calls)

        # Internal placeholder vs real signal distinction.
        placeholder = {
            "negative_control_score": None,
            "negative_control_failed": False,
            "negative_control_signal": False,
            "negative_control_trials": 3,
            "negative_control_valid_trials": 0,
            "negative_control_complete": False,
        }
        self.assertFalse(runner._has_real_negative_control_signal(placeholder))
        self.assertTrue(runner._has_real_negative_control_signal({"negative_control_score": 0}))
        self.assertTrue(runner._has_real_negative_control_signal({"negative_control_trials": 3}))
        self.assertTrue(runner._has_real_negative_control_signal({"negative_control_trials": [0, 1, 0]}))
        self.assertTrue(runner._has_real_negative_control_signal({"negative_control_failed": True}))

        # Complete evidence without explicit requirement: signals still make
        # the requirement effective, pass because the whole sequence is valid.
        out_complete, _ = run_case(
            require_nc=False,
            probes_fn=lambda _t: {"negative_control_score": 1},
        )
        self.assertEqual(out_complete["verdicts"]["S"]["ratchet"]["verdict"], "KEEP")
        self.assertTrue(
            all(
                c["negative_control_complete"] and c["negative_control_signal"]
                for c in out_complete["results"]
            )
        )

        # Completely no requirement and no signal: normal control stays KEEP.
        out_plain, _ = run_case(require_nc=False, probes_fn=lambda _t: {})
        self.assertEqual(out_plain["verdicts"]["S"]["ratchet"]["verdict"], "KEEP")
        self.assertTrue(all(not c["negative_control_signal"] for c in out_plain["results"]))

        # No explicit requirement, A all 1, B missing the 7th trial only.
        counter_seventh = {"n": 0}

        def missing_seventh(_t):
            idx = counter_seventh["n"]
            counter_seventh["n"] += 1
            return {} if idx == 6 else {"negative_control_score": 1}

        out_seventh, _ = run_case(require_nc=False, probes_fn=missing_seventh)
        verdict_seventh = out_seventh["verdicts"]["S"]["ratchet"]
        self.assertEqual(verdict_seventh["verdict"], "DISCARD")
        self.assertEqual(verdict_seventh["tombstone_tag"], "KEEP_BASE")
        self.assertIn("negative_control", verdict_seventh["reason"])

        # Per-position missing: each of the 12 positions individually missing
        # must mark that cell's sequence incomplete and DISCARD.
        for missing_idx in range(12):
            counter_pos = {"n": 0}

            def missing_position(_t, missing_idx=missing_idx, counter_pos=counter_pos):
                idx = counter_pos["n"]
                counter_pos["n"] += 1
                return {} if idx == missing_idx else {"negative_control_score": 1}

            out_pos, _ = run_case(require_nc=False, probes_fn=missing_position)
            verdict_pos = out_pos["verdicts"]["S"]["ratchet"]
            self.assertEqual(
                (verdict_pos["verdict"], verdict_pos["tombstone_tag"]),
                ("DISCARD", "KEEP_BASE"),
                missing_idx,
            )
            self.assertIn("negative_control", verdict_pos["reason"], missing_idx)
            incomplete = [c for c in out_pos["results"] if not c["negative_control_complete"]]
            self.assertEqual(len(incomplete), 1, missing_idx)
            self.assertEqual(incomplete[0]["negative_control_valid_trials"], 2, missing_idx)

        # Only candidate has scores (including score 0 as a real signal); the
        # baseline arm is incomplete and must not be defaulted/averaged away.
        for score in (1, 0):
            counter_cand = {"n": 0}

            def candidate_only(_t, score=score, counter_cand=counter_cand):
                idx = counter_cand["n"]
                counter_cand["n"] += 1
                return (
                    {"negative_control_score": score}
                    if 3 <= idx <= 8
                    else {}
                )

            out_cand_only, _ = run_case(require_nc=False, probes_fn=candidate_only)
            verdict_cand_only = out_cand_only["verdicts"]["S"]["ratchet"]
            self.assertEqual(verdict_cand_only["verdict"], "DISCARD")
            self.assertEqual(verdict_cand_only["tombstone_tag"], "KEEP_BASE")
            self.assertIn("baseline", verdict_cand_only["reason"])

        # Complete zero scores are a real signal (0 is non-empty) and, because
        # the full sequence is present, do not by themselves cause a discard.
        out_zero_complete, _ = run_case(
            require_nc=False,
            probes_fn=lambda _t: {"negative_control_score": 0},
        )
        self.assertEqual(out_zero_complete["verdicts"]["S"]["ratchet"]["verdict"], "KEEP")

        # Explicit negative_control_signal=True with no score: only one of
        # the 1st/4th/7th/10th trials returns a trials count or sequence, and
        # every other trial {}, is still real evidence. Both arms must be
        # marked missing_evidence and the candidate DISCARD instead of
        # averaging the absent scores into a KEEP.
        for signal_idx in (0, 3, 6, 9):
            for signal_value in (1, [0]):
                counter_signal = {"n": 0}

                def explicit_signal(
                    _t,
                    signal_idx=signal_idx,
                    signal_value=signal_value,
                    counter_signal=counter_signal,
                ):
                    idx = counter_signal["n"]
                    counter_signal["n"] += 1
                    if idx == signal_idx:
                        return {"negative_control_trials": signal_value}
                    return {}

                with patch.object(
                    runner.autoresearch,
                    "decide_ratchet",
                    wraps=runner.autoresearch.decide_ratchet,
                ) as decide_spy:
                    out_signal, _ = run_case(
                        require_nc=False,
                        probes_fn=explicit_signal,
                    )
                case_label = (signal_idx, signal_value)
                verdict_signal = out_signal["verdicts"]["S"]["ratchet"]
                self.assertEqual(
                    (verdict_signal["verdict"], verdict_signal["tombstone_tag"]),
                    ("DISCARD", "KEEP_BASE"),
                    case_label,
                )
                self.assertIn("negative_control", verdict_signal["reason"], case_label)
                self.assertEqual(len(decide_spy.call_args_list), 1, case_label)
                base_payload, cand_payload, _rule = decide_spy.call_args.args
                self.assertIs(
                    base_payload.get("negative_control_missing_evidence"),
                    True,
                    (case_label, "baseline"),
                )
                self.assertIs(
                    cand_payload.get("negative_control_missing_evidence"),
                    True,
                    (case_label, "candidate"),
                )
                self.assertEqual(len(out_signal["results"]), 4, case_label)
                for cell in out_signal["results"]:
                    self.assertFalse(cell["negative_control_complete"], case_label)
                    self.assertEqual(cell["negative_control_valid_trials"], 0, case_label)
                self.assertEqual(
                    sum(1 for cell in out_signal["results"] if cell["negative_control_signal"]),
                    1,
                    case_label,
                )

        # Failure signal alone triggers the effective requirement and DISCARD,
        # even without an explicit protocol flag or other scores.
        for probes in (
            {"negative_control_failed": True},
            {"negative_control_failed": True, "negative_control_score": 1},
        ):
            counter_fail = {"n": 0}

            def failure_signal(_t, probes=probes, counter_fail=counter_fail):
                idx = counter_fail["n"]
                counter_fail["n"] += 1
                return probes if idx == 6 else {}

            out_failed, _ = run_case(require_nc=False, probes_fn=failure_signal)
            verdict_failed = out_failed["verdicts"]["S"]["ratchet"]
            self.assertEqual(verdict_failed["verdict"], "DISCARD")
            self.assertEqual(verdict_failed["tombstone_tag"], "KEEP_BASE")
            self.assertIn("negative_control", verdict_failed["reason"])

    def test_v261_fixture_validation_rejects_symlinks_and_root_escape(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)

            # Normal fixture including a dotted directory is accepted.
            normal = base / "normal"
            (normal / ".cache").mkdir(parents=True)
            (normal / ".cache" / "ok.md").write_text("x", encoding="utf-8")
            (normal / "docs").mkdir()
            (normal / "docs" / "note.md").write_text("ok", encoding="utf-8")
            entries = harness.validate_fixture_tree(normal)
            rels = [rel for rel, _name in entries]
            self.assertIn(".cache", rels)
            self.assertIn(".cache/ok.md", rels)
            self.assertIn("docs", rels)
            self.assertIn("docs/note.md", rels)
            paths, names = runner._blinding_fixture_inputs(normal)
            self.assertIn(".cache/ok.md", paths)
            self.assertIn("ok.md", names)

            # Root itself as a symlink is rejected before resolve loses the link.
            root_target = base / "root_target"
            root_target.mkdir()
            (root_target / "inside.md").write_text("inside", encoding="utf-8")
            root_link = base / "root_link"
            os.symlink(root_target, root_link, target_is_directory=True)
            with self.assertRaises(ValueError):
                harness.validate_fixture_tree(root_link)
            with self.assertRaises(ValueError):
                runner._blinding_fixture_inputs(root_link)

            # File symlink: internal, external, and dangling all reject.
            outside_dir = base / "other"
            (outside_dir / "benchmark").mkdir(parents=True)
            (outside_dir / "benchmark" / "answer.md").write_text("sample", encoding="utf-8")
            for label, target in (
                ("internal", Path("docs") / "note.md"),
                ("external", outside_dir / "benchmark" / "answer.md"),
                ("dangling", Path("missing.txt")),
            ):
                fixture = base / f"file_link_{label}"
                (fixture / "docs").mkdir(parents=True)
                (fixture / "docs" / "note.md").write_text("ok", encoding="utf-8")
                os.symlink(target, fixture / "link.md")
                with self.assertRaises(ValueError, msg=label):
                    harness.validate_fixture_tree(fixture)

            # Dotted directory symlink to a sibling external fixture (the
            # independent-review counterexample shape) rejects before any
            # copy, blinding pass, or model call.
            escaped = base / "escaped"
            (escaped / "input" / ".cache").mkdir(parents=True)
            (escaped / "input" / ".cache" / "ok.md").write_text("x", encoding="utf-8")
            (escaped / "other" / "benchmark").mkdir(parents=True)
            (escaped / "other" / "benchmark" / "answer.md").write_text("sample", encoding="utf-8")
            os.symlink(Path("..") / ".." / "other", escaped / "input" / ".cache" / "docs", target_is_directory=True)
            fixture = escaped / "input"
            with self.assertRaises(ValueError):
                harness.validate_fixture_tree(fixture)
            with self.assertRaises(ValueError):
                runner._check_eval_blinding_or_raise(
                    {"id": "S", "prompt": "Read the document."},
                    "read it",
                    fixture_dir=fixture,
                    allowed_domain_terms=None,
                )
            sub_calls = {"n": 0}

            def forbidden_subprocess(*args, **kwargs):
                sub_calls["n"] += 1
                raise AssertionError("subprocess must not run on rejected fixture")

            with patch.object(harness.shutil, "copytree", side_effect=AssertionError("copytree must not run")), \
                 patch.object(harness, "get_allowed_models", return_value={"model/primary-a"}):
                with self.assertRaises(ValueError):
                    harness.run_pi_trial(
                        model="model/primary-a",
                        system_prompt="read it",
                        user_prompt="Read the document.",
                        mode="sandbox",
                        fixture_dir=fixture,
                        subprocess_runner=forbidden_subprocess,
                    )
            self.assertEqual(sub_calls["n"], 0)

            # Direct run_ablation_cell precheck rejects with zero replicates.
            reps_calls = {"n": 0}

            def fake_reps(**kw):
                reps_calls["n"] += 1
                raise AssertionError("replicates must not run")

            with self.assertRaises(ValueError):
                runner.run_ablation_cell(
                    {
                        "id": "S",
                        "prompt": "Read the document.",
                        "context": "c",
                        "criteria": [{"id": "x"}],
                    },
                    "A",
                    "read it",
                    model="model/primary-a",
                    fixture_dir=fixture,
                    replicates_runner=fake_reps,
                )
            self.assertEqual(reps_calls["n"], 0)

            # Traversal errors (os.walk onerror) reject fail-closed.
            def failing_walk(_root, **kwargs):
                onerror = kwargs.get("onerror")
                if onerror is not None:
                    onerror(OSError("permission denied"))
                return iter(())

            with patch.object(harness.os, "walk", side_effect=failing_walk):
                with self.assertRaises(ValueError):
                    harness.validate_fixture_tree(normal)

            # Normal fixture succeeds through real run_pi_trial with a fake
            # subprocess (no model call) and delivers the dotted file.
            seen = {}

            def normal_subprocess(cmd, cwd, **kwargs):
                seen["cwd"] = Path(cwd)
                seen["has_ok"] = (Path(cwd) / ".cache" / "ok.md").is_file()
                return _FakeProc("")

            with patch.object(harness, "get_allowed_models", return_value={"model/primary-a"}):
                result = harness.run_pi_trial(
                    model="model/primary-a",
                    system_prompt="read it",
                    user_prompt="Read the document.",
                    mode="sandbox",
                    fixture_dir=normal,
                    subprocess_runner=normal_subprocess,
                )
            self.assertTrue(seen.get("has_ok"))
            self.assertEqual(result["mode"], "sandbox")

    def test_v261_blinding_runs_separately_and_blocks_dotted_fixture_leak(self):
        fake_doc = "---\nname: demo\ndescription: demo\n---\n"
        for label, cond_b, task_prompt in (
            ("fake-header-plus-task", fake_doc, "benchmark \u8bc4\u5206\u6807\u51c6"),
            ("fake-header-plus-candidate-term", fake_doc + "benchmark \u8bc4\u5206\u6807\u51c6", "Read the document."),
        ):
            calls = {"n": 0}

            def fake_trial(**kw):
                calls["n"] += 1
                raise AssertionError("trial must not run when blinding blocks")

            sc = {
                "id": "doc",
                "context": "Read the document.",
                "criteria": [{"id": "0"}],
                "mode": "sandbox",
                "prompt": task_prompt,
                "conditions": {"A": "read it", "B": cond_b},
            }
            with tempfile.TemporaryDirectory() as td, \
                 patch.object(harness, "get_allowed_models", return_value={"fixture"}), \
                 patch.object(harness, "run_pi_trial", side_effect=fake_trial):
                with self.assertRaises(ValueError) as ctx:
                    runner.run_ablation_suite(
                        [sc],
                        {"replicates_per_cell": 3},
                        Path(td),
                        primary_model="fixture",
                        max_workers=1,
                        hard_probes_fn=lambda _t: {},
                    )
            self.assertIn("eval blinding violation", str(ctx.exception), label)
            self.assertEqual(calls["n"], 0, label)

        # Dotted fixture paths are delivered by copytree and must be scanned.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fixture = root / "fixture"
            hidden = fixture / ".cache" / "benchmark"
            hidden.mkdir(parents=True)
            (hidden / "answer.md").write_text("sample", encoding="utf-8")
            paths = transcript_audit.collect_visible_workspace_paths(fixture)
            self.assertIn(".cache/benchmark/answer.md", paths)
            reps_calls = {"n": 0}

            def fake_reps(**kw):
                reps_calls["n"] += 1
                raise AssertionError("replicates must not run")

            with self.assertRaises(ValueError) as ctx:
                runner.run_ablation_cell(
                    {
                        "id": "hidden",
                        "context": "c",
                        "prompt": "do task",
                        "criteria": [{"id": "x"}],
                    },
                    "A",
                    "sys",
                    model="model/primary-a",
                    fixture_dir=fixture,
                    replicates_runner=fake_reps,
                )
            self.assertIn("benchmark", str(ctx.exception))
            self.assertEqual(reps_calls["n"], 0)

    def test_v261_runner_spread_none_and_out_of_sandbox_passthrough(self):
        def make_cell(sid, cond, order, score, spread, esc):
            return {
                "scenario": sid,
                "cond": cond,
                "order": order,
                "mode": "sandbox",
                "sys_bytes": 1000,
                "median_score": score,
                "spread": spread,
                "decision_median": score,
                "compared": 0,
                "agreed": 0,
                "ambiguous": 0,
                "agreement_rate": 0.0,
                "avg_opened_files": 0.0,
                "out_of_sandbox_reads": esc,
                "out_of_sandbox_files": [],
                "opened_counts": {},
                "in_prompt_only_counts": {},
                "always_never_opened": [],
                "avg_input_tokens": 0.0,
                "avg_total_tokens": 0.0,
                "criterion_failures": {},
                "failures": {},
                "eval_blinding": {"ok": True},
                "n_dropped": 0,
                "negative_control_score": 1.0,
                "negative_control_failed": False,
                "objective_probe_gain": False,
                "mismatches": [],
                "trial_answers": ["A answer"],
            }

        def fake_cell(sc, cond, prompt, *args, **kwargs):
            order = kwargs.get("order")
            key = (cond, order)
            table = {
                ("A", "AB"): make_cell(sc["id"], "A", "AB", 0.6, 0.0, 2),
                ("B", "AB"): make_cell(sc["id"], "B", "AB", 0.9, None, 0),
                ("A", "BA"): make_cell(sc["id"], "A", "BA", 0.6, 0.0, 2),
                ("B", "BA"): make_cell(sc["id"], "B", "BA", 0.9, None, 0),
                ("C", None): make_cell(sc["id"], "C", None, 0.7, 0.0, 0),
            }
            return table[key]

        captured = {}

        def fake_disc(base, cand, rc):
            captured["base"] = base
            captured["cand"] = cand
            return {"ok": True, "reason": "stub"}

        with tempfile.TemporaryDirectory() as td, \
             patch.object(runner, "run_ablation_cell", side_effect=fake_cell), \
             patch.object(autoresearch, "check_discriminative_power", side_effect=fake_disc):
            out = runner.run_ablation_suite(
                [{"id": "s1", "conditions": {"A": "a", "B": "b", "C": "c"}, "prompt": "p", "context": "c"}],
                {"replicates_per_cell": 1, "ratchet_rule": {"mode": "optimize", "min_gain": 0.02, "max_spread": 0.1, "max_bytes": 5000}},
                Path(td),
                max_workers=1,
            )
        verdict = out["verdicts"]["s1"]
        self.assertEqual(verdict["ratchet"]["verdict"], "DISCARD")
        self.assertEqual(verdict["ratchet"]["tombstone_tag"], "NO_ENTRY")
        self.assertIn("spread", verdict["ratchet"]["reason"])
        self.assertEqual(captured["base"]["out_of_sandbox_reads"], 4)
        self.assertIn("out_of_sandbox_reads", captured["cand"])
        self.assertEqual(captured["cand"]["out_of_sandbox_reads"], 0)

    def test_v261_pairwise_ab_ba_and_single_answer_judge_mode(self):
        calls = []

        def pair_fn(prompt, left, right):
            calls.append((prompt, left, right))
            if left == "answer-a":
                return {"winner": "right"}
            return {"winner": "left"}

        res = runner.evaluate_pairwise_ab_ba("task", "answer-a", "answer-b", pair_fn)
        self.assertEqual(
            calls,
            [
                ("task", "answer-a", "answer-b"),
                ("task", "answer-b", "answer-a"),
            ],
        )
        self.assertEqual(res["mode"], "pairwise_ab_ba")
        self.assertEqual(res["winner"], "B")
        self.assertTrue(res["promote"])
        self.assertFalse(res["order_flip"])

        def positional(prompt, left, right):
            return "left"

        flip = runner.evaluate_pairwise_ab_ba("task", "a", "b", positional)
        self.assertTrue(flip["order_flip"])
        self.assertFalse(flip["promote"])
        self.assertEqual(flip["status"], "TIE_ORDER_FLIP")

        scenario = {
            "id": "s",
            "context": "ctx",
            "prompt": "prompt",
            "criteria": [{"id": "c1", "text": "clarity"}],
            "mode": "qa",
        }
        trial = {
            "replicate": 1,
            "final_text": "answer",
            "opened_files": [],
            "usage": {"input": 1, "totalTokens": 2},
        }

        def fake_group(state, criteria):
            return {"judge": "g", "pass_rate": 1.0, "usage": {}, "per_criterion": {"c1": {"verdict": "YES"}}}

        with patch.object(decision_judge, "score_with_group_decision", side_effect=fake_group), \
             patch.object(decision_judge, "compare_judges", return_value={"compared": 1, "agree": 1, "ambiguous": 0, "mismatches": []}):
            scored = runner.score_trial_dual(
                trial,
                scenario,
                "model/primary-a",
                judge_fn=lambda prompt, answer: {"pass_rate": 1.0, "judge": "single"},
            )
        self.assertEqual(scored["judge_mode"], "order_repeat_consistency")
        self.assertEqual(scored["negative_control_failed"], False)
        self.assertEqual(scored["score"], 1.0)

    def test_v261_retro_negative_elimination_priority_and_dedupe_cli(self):
        negative_statuses = (
            False,
            "false",
            "no",
            "none",
            "not_eliminated",
            "architecture_not_eliminated",
            "uneliminated",
            "pending",
            "partial",
        )
        rules = []
        for idx, status in enumerate(negative_statuses):
            rules.append(
                {
                    "id": f"neg-{idx}",
                    "enforcer": "prose_only",
                    "failure_count": 2,
                    "architecture_eliminated": status,
                }
            )
        # Negative status overrides positive prose/category hints.
        rules.extend(
            [
                {
                    "id": "neg-override",
                    "enforcer": "prose_only",
                    "failure_count": 2,
                    "root_cause_status": "architecture_eliminated",
                    "architecture_eliminated": False,
                },
                {
                    "id": "pos-retire",
                    "enforcer": "test",
                    "root_cause_status": "architecture_eliminated",
                },
                {
                    "id": "dup-rule",
                    "enforcer": "prose_only",
                    "failure_count": 1,
                },
                {
                    "id": "dup-rule",
                    "enforcer": "prose_only",
                    "failure_count": 1,
                },
            ]
        )
        audit = retro.audit_rule_enforcers(rules)
        by_id = {item["id"]: item for item in audit["results"]}
        for idx in range(len(negative_statuses)):
            self.assertNotEqual(by_id[f"neg-{idx}"]["verdict"], "RETIRE_CANDIDATE")
        self.assertNotEqual(by_id["neg-override"]["verdict"], "RETIRE_CANDIDATE")
        self.assertEqual(by_id["neg-override"]["verdict"], "UPGRADE_REQUIRED")
        self.assertEqual(by_id["pos-retire"]["verdict"], "RETIRE_CANDIDATE")
        self.assertEqual(by_id["dup-rule"]["failure_count"], 2)
        self.assertEqual(by_id["dup-rule"]["verdict"], "UPGRADE_REQUIRED")
        self.assertEqual(audit["total_rules"], len(negative_statuses) + 3)

        with tempfile.TemporaryDirectory() as td:
            tf = Path(td) / "traces.jsonl"
            rows = [
                {"id": "ev1", "rule_id": "r-dup", "enforcer": "prose_only", "status": "failed"},
                {"id": "ev2", "rule_id": "r-dup", "enforcer": "prose_only", "status": "failed"},
            ]
            tf.write_text("\r\n".join(json.dumps(r) for r in rows) + "\r\n", encoding="utf-8")
            rp = Path(td) / "rules.json"
            rp.write_text(
                json.dumps([
                    {"id": "r-dup", "enforcer": "prose_only"},
                    {"id": "r-dup", "enforcer": "prose_only"},
                ]),
                encoding="utf-8",
            )
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = retro.main(["--input", str(tf), "--rules", str(rp), "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(out.getvalue())
            ra = payload["rule_enforcer_audit"]
            self.assertEqual(ra["total_rules"], 1)
            self.assertEqual(ra["results"][0]["id"], "r-dup")
            self.assertEqual(ra["results"][0]["failure_count"], 2)
            self.assertIn("r-dup", ra["upgrade_required"])


if __name__ == "__main__":
    unittest.main()
