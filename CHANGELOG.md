# Changelog

All notable changes to `skill-loop` are documented in this file.

## [2.6.2] - 2026-12-30

- Fixed a Windows newline mismatch in `freeze_protocol()`. The SHA-256 digest now covers the exact UTF-8 bytes written to disk, including LF line endings.

## [2.6.1] - 2026-12-30

### R2 trust isolation and fail-closed gates
- **Trust boundary**: Candidate inputs and trajectories are untrusted; freeze protocol manifests by SHA-256, reject missing evidence, prevent false promotion/blinding leakage/privacy exfiltration, roll back by deprecating candidates, and explicitly state the baseline does not defend against a compromised host or wholesale collector fabrication.
- `engine/autoresearch.py`: any-arm dropout/timeout/non-adherence now requires BOTH ITT and per-protocol `KEEP`; double rejection never falls back to median; `negative_control_failed` booleans and missing valid negative-control scores when declared/required return `DISCARD`; bloat separates answer length from system-byte growth with `allow_bloat_with_probe_gain=True` default exemption only for probe gain + paired `promote=True` + `verbosity_bias=False`, preserving hard `max_bytes`.
- `engine/runner.py`: preserves `spread=None` rejection, passes `out_of_sandbox_reads` to discriminative-power checks, wires probe/trial `negative_control_failed` booleans, adds true AB/BA `pairwise_judge_fn(prompt,left,right)`, marks single-answer `judge_fn` as `order_repeat_consistency`, and scans all delivered fixture paths including empty and dotted dirs before any trial. Required negative controls require complete valid per-trial evidence across both arms/orders before aggregation, fail-closed on partial/arm/order gaps, and precheck every condition prompt before the suite starts.
- `engine/transcript_audit.py`: scans all delivered files/dirs for expanded English/plural and Chinese eval terms without false-killing conventional `tests/`/`test_*.py` names; candidate and appended-task prompts are checked separately; fake frontmatter never exempts and only exact caller-declared trusted-document digests skip; shell `cat/head/tail/sed/less/nl` reads count as `opened_files`.
- `engine/retro.py`: negative elimination states (`False`/false/no/none/not_eliminated/architecture_not_eliminated/uneliminated/pending/partial) veto `RETIRE_CANDIDATE` with priority; only explicit root-cause elimination retires; CLI `--input` + `--rules` deduplicates stable rule IDs and accumulates `failure_history`.
- `SKILL.md`, `README.md`, `README.zh-CN.md`, `CHANGELOG.md`, `graph.json` synchronized to `2.6.1`; `SKILL.md` `<8192 B` LF/CRLF; Python 3.9/3.14, `check.py --portable`, CRLF copies, gitleaks, and private-path/tenant scans verified.

## [2.6.0] - 2026-12-29

### Eval hygiene and experiment gates
- `engine/transcript_audit.py`: add `check_eval_blinding()` with whole-token scanning (`EVAL_BLINDING_TERMS`: eval/test/judge/experiment/rubric/score/compare/benchmark/candidate/arena) over candidate workspace paths, filenames, and prompts; `allowed_domain_terms` exempts only exact tokens or path/basename entries (fixing test-runner domain false positives); raw `parse_pi_transcript()` now tracks `prompt_files` and `in_prompt_only`; `audit_file_usage()` exposes `opened` vs `in_prompt_only`.
- `engine/autoresearch.py`: negative-control regression and significant bloat (`SIGNIFICANT_BLOAT_RATIO=1.25` on bytes or tokens) return `DISCARD`/`KEEP_BASE`; explicit `verbosity_bias` when a significantly longer winner has no objective probe gain; mandatory paired `evaluate_paired_ab_ba()` normalizes averaged A/B then B/A deltas, treats order flip as tie (`TIE_ORDER_FLIP`), and blocks promotion on missing order (`NO_ENTRY`); `evaluate_verbosity_bias()` requires `>=2` valid paired outcomes (denominator excludes missing metrics), strict-majority ratios `>=1.25x` plus median `>=1.25x`, and no probe gain, so one outlier cannot trigger `verbosity_bias`; `summarize_itt_and_per_protocol()` computes full-allocation `itt_summary` first (missing dropped outcomes conservatively `0`) then per-protocol, and `decide_ratchet()` fails closed `NO_ENTRY` if dropout/non-adherence can flip promotion.
- `engine/runner.py`: `run_ablation_cell()` runs eval-blinding audit before replicates and records ITT/per-protocol, negative-control, and probe fields; `run_ablation_suite()` runs mandatory AB/BA order cells, merges normalized metrics/summaries, enforces paired validation, and writes full result rows.
- `engine/harness.py`: raw-trajectory open audit passes prompt file metadata and aggregates `in_prompt_only_counts` without counting prompt mentions as opened.
- `engine/retro.py`: add `audit_rule_enforcers()` for `architecture`/`type`/`lint_ci`/`test`/`prose_only` enforcers against failure history; `prose_only` count `>=2` -> `UPGRADE_REQUIRED`; architecture-eliminated root causes -> `RETIRE_CANDIDATE`; CLI `--rules` and `--audit-enforcers`, plus trace metadata auto-extraction.
- `graph.json`: schema `2.6` adds four `INV` root causes, four guards, and `test:v26_eval_hygiene_and_enforcers`, reaching `18/18` structural root-cause coverage (prevented_by + verified_by; structural mapping only, not runtime proof).
- `SKILL.md`: version `2.6.0`, `6946 B` LF / `6986 B` CRLF (both `<7000 B`); `references/methodology-loop.md`, `README.md`, and `README.zh-CN.md` updated for v2.6.0; `engine/test_engine.py` adds positive/negative tests for all four groups and CRLF/stdlib Python 3.9/3.12/3.14 compatibility.

## [2.5.0] - 2026-12-29

### Module contracts
- `modules/soul.md`: new §6 — atomic `0444` compiled-entrypoint lock core overriding host self-modification prompts, single-sentence emotion no-rewrite sovereignty, audience-typed adult-decision vs teen-companionship separation, three-tier context switching, background wakeup vs entry-face one-sentence clarification, and asymmetric channel thin-shells (history readability, attachment caps, auto-delivery eligibility, fail-closed multi-app targeting).
- `modules/memory.md`: new §4 — weekly `(trigger_context, calibrated_proportion, stop_boundary)` damped preference distillation, zero-model extreme-absolute term lint paired with safety-isolation/compliance hard-line counterexamples at zero false positives, and L1 `MEMORY.md` headroom `>=10%` to prevent 99% ceiling pinning.
- `modules/automation.md` §6: layered routing for cross-seat cron/webhook dispatch with no specialist direct owner card and return-to-source, L1 ops noise suppression for own automations, closed-consume self-healing, fail-closed unknown IPC/network state, exact `Decimal` incremental state anchors, same-day announcement suppression with static footer, and `analyzed` only after downstream success.
- `modules/skill.md` §3: `--mounted` active self-managed `0` hard violations vs `--all-catalog` cold/frozen prompt, plus Same-Doc Supersession Sweep clearing old templates/counts in the same round.

### Causal graph, docs and tests
- `graph.json`: schema `2.5` adds four `INV` root causes and four guards (`14/14` structural coverage via `prevented_by`/`verified_by` edges, structural mapping only, not runtime proof of host locks or agent behavior), paired with real offline contract tests in `engine/test_engine.py`.
- `references/methodology-loop.md`: documents the v2.5 failure classes and paired structural-vs-runtime verification boundary.
- `SKILL.md`: version `2.5.0`, `<=6000 B`; `engine/test_engine.py`: v2.5 module-contract, graph-edge, and byte-budget regression tests.
- `README.md`: root README pair refreshed for `v2.5.0` as bilingual docs (`README.md` English with `README.zh-CN.md` Chinese mirror); all other public docs remain portable English.

## [2.4.2] - 2026-12-29

### Windows portability fixes
- `engine/graph_loop.py`: serialize same-process lock users with a reentrant per-path lock, open the lock file in binary read/write mode with a one-byte lock range at offset 0, and poll `msvcrt.locking` with `LK_NBLCK` instead of the ten-retry blocking `LK_LOCK` call. Exclusive interprocess locking and unlock semantics are preserved.
- `engine/test_engine.py`: write the workspace manifest fixture in binary mode so Windows CRLF translation cannot change the asserted 12-byte/6-byte counts, and add a cross-platform regression for reentrant Windows locking at a stable offset.
- `scripts/check.py`: parse frontmatter with line-ending-neutral `splitlines()` so CRLF skill files validate on Windows, with a CRLF regression fixture.

## [2.4.0] - 2026-12-27

### Engine hardening
- `engine/transcript_audit.py`: quote-aware shell token state machine detects bare `..`, `$HOME`/`${HOME}`, and nested `bash -c`/`sh -c` payloads while exempting non-path regex/script arguments of `awk`/`sed`/`grep`.
- `engine/autoresearch.py`: `has_execution_probe` must be strictly boolean `True`; enabling `max_spread` with missing/non-finite `spread` returns `NO_ENTRY`.
- `engine/harness.py`: `DOC_SUFFIXES` can be extended via explicit parameter, `SKILL_LOOP_DOC_SUFFIXES`, or `doc_suffixes` in local `config.json` (so `.id` files enter `opened_counts`).
- `engine/retro.py`: `--check-source-completeness` warns on missing `attempt`/`round` metadata or all-green high-revision traces (suspected terminal-state overwrite); clustering buckets by `(layer, root_cause/plugin)` with per-bucket dedupe.

### Modules
- `modules/repo.md`: append-only observability (no terminal-state overwrite, per-hop deltas, unified time units), bounded directories/queues/locks with TTL and orphan `.lock` reclamation, and zero-echo structured diagnostics.
- `modules/automation.md`: narrow `--ensure` rebuild rules with fail-closed IPC timeouts, annual 5-field cron vs expired fixed windows, informational links vs blocking dependencies, and stale cutover/rollback directory TTL sweeps.
- `modules/skill.md`: ban empty `runs=[]`/unsigned-owner self-attested live-rule mutation (human approval required), require paired FP/FN fixtures plus single-source enums, and tier crutch pruning into delete / offline replay proof / `n=3` cross-family blind review.

### Causal graph and tests
- `graph.json`: schema `2.4` adds 3 `INV` root causes and 3 guards (`10/10` root-cause graph coverage via `prevented_by`/`verified_by` edges — structural mapping only, not evidence that runtime human approval, TTL, or orphan-lock checks were executed or signed off) with `caused_by`, `prevented_by`, `verified_by`, and `supersedes_prose` edges.
- `engine/test_engine.py`: offline positive/negative fixtures for shell escapes (including explicit empty quoted grep patterns) and grep/awk exemptions, strict probe/spread gates, suffix extension, source completeness (status-aware) and bucketing, and graph `2.4` structural coverage assertions.

## [2.3.0] - 2025-12-25

- Added dynamic agent-following, expired schedule sweeps, L1/L2 weekly inbox routing, dual-mode tenant wrappers, lifecycle audits, memory schema guards, full non-binary privacy scanning, `NaN`/exec-mode ratchet hardening, iterative DFS with file locking, tolerant JSONL parsing, and schema `2.3` graph coverage.
