# Methodology: Causal Graph + Execution-Backed Loop (v2.5)

## 1. Why Both Retro and Ablation Are Needed
- **Root-cause retro alone** grows defensive prose walls until instructions contradict each other and drown the context window.
- **Blind pruning alone** cuts text detached from real production incidents, or optimizes for synthetic quiz scores while leaving real runtime bugs untouched.
- **v2.0 Loop** unifies them: **Real Failure Traces -> Code/Native Enforcement -> Execution-Backed Ablation (only when warranted) -> Causal Failure Graph**.

## 2. Four-Stage Architecture
1. **Retro (`engine/retro.py`)**: Cluster real incidents, rollbacks, and reworks by `(layer, root_cause/plugin)` with per-bucket dedupe (`scope` marks `INV` = cross-domain invariant vs `DOM` = domain-specific). Rank by impact and emit code-first remediation targets; `--check-source-completeness` warns when traces lack `attempt`/`round` or high-revision records look all-green (suspected terminal-state overwrite).
2. **Code-First Enforcement & Net Subtraction**:
   - Prefer native runtime primitives over custom wrapper scripts.
   - Put checkable rules into types, schema validators, live post-cutover probes, and linters whose failure output includes **Remediation Injection** (exact fix instructions at failure time, zero tokens when healthy).
   - Apply the **Net Subtraction Principle**: every change should leave fewer total rules/scripts/schedules or strictly tighter machine enforcement than before.
3. **Execution-Backed AutoResearch (`engine/runner.py`, `engine/autoresearch.py`)**:
   - **Eligibility Gate**: Skip LLM ablations on `<8 KB` routine text or straightforward bugfixes; reserve AutoResearch for heavy (`>=8 KB`) skills, code repos with real tests, or data-backed decision modules.
   - **Anti-Essay-Illusion Gate**: `decide_ratchet()` enforces strict execution-mode allowlist (`sandbox`, `exec`, `repo`, `tool`) + strict `has_execution_probe is True`, rejects missing/non-finite `spread` when `max_spread` is enabled (`NO_ENTRY`), and rejects non-finite (`NaN`/`Inf`) scores or thresholds.
   - **Zero-Variance Hard-Safety Ratchet**: Freeze protocol SHA-256; run `n=3` isolated replicates; block `out_of_sandbox_reads > 0` (including `~`/`~user` and shell command/redirection paths), `spread > max_spread`, or any miss on `hard_safety_criteria`; verify across a distinct model family; log every trial in `results.tsv` and every discard in `tombstones.jsonl` (`KEEP_BASE` / `NO_ENTRY`).
   - **Contrary-Case & Loss Ratchet Gates**: `max_losses` (with strict non-negative int `paired_losses`) and `require_contrary_case is True` (strict positive int `contrary_cases_total`, strict `contrary_cases_passed` in `0..total`) fail closed as `NO_ENTRY` on malformed or missing fields, distinct from valid `passed < total`.
   - Exceeded `max_losses` or `passed < total` returns `KEEP_BASE` even when median score rises; the latter records `legitimate-exception over-blocking`.
   - **Zero-Byte Shadow Trials**: `evaluate_shadow_trial()` consumes caller-supplied event records directly (the suite does not forward counts) with collector-provided boolean flags, marking malformed thresholds, non-dict events, or non-exact-int-`0` `injected_bytes` as `TAINTED`/`NO_ENTRY`, then counting only would-fire events.
   - Priority is taint, insufficient samples (`HOLD_SILENT`), false-positive breach (`DROP_FALSE_POSITIVE`/`KEEP_BASE`), self-recovery breach (`DROP_SELF_RECOVERED`/`KEEP_BASE`), else `PROMOTE_TO_ACTIVE`.
4. **Causal Failure Graph (`graph.json`, `engine/graph_loop.py`)**:
   - Models `caused_by`, `prevented_by`, `verified_by`, `supersedes_prose`, `depends_on` (strictly acyclic via iterative 3-color DFS), `invalidates_on_change`, and `feeds_back_to` (explicitly cyclic for outer meta-evolution).
   - Concurrent metric updates serialize via an exclusive `<graph>.lock` file lock; `engine/retro.py` skips malformed JSONL trace lines with line-numbered warnings unless `strict=True`.
   - Use `graph_loop.py coverage` to verify every recurring root cause has both a guard and a regression test edge — structural graph coverage only, never evidence that runtime approval, TTL, orphan-lock, or host `0444` execution checks were executed — and never turn `graph.json` into a hand-maintained progress diary.
- **v2.5 failure classes & paired verification**: Schema `2.5` adds four `INV` root causes — compiled-entrypoint/audience/context/channel drift, damped-preference overreach with L1 ceiling pinning, cross-seat direct dispatch / fail-open IPC / state replay, and mounted-vs-catalog scope confusion with stale supersession — each mapped by `prevented_by` to a dedicated guard and by `verified_by` to the offline v2.5 contract tests in `engine/test_engine.py`. `coverage` reports `14/14` structural root-cause mapping; the tests actually assert the module clauses, `SKILL.md` byte/version budget, and graph edges, while still making no runtime claim about live host locks or agent behavior.

## 3. Calibrated Dual Judging (When Ablation Is Eligible)
1. **Deterministic Probes (highest priority)**: Test exit codes, JSON schemas, byte manifests (`emit_workspace_manifest`), file-open lists (`opened` vs `never_opened`), and sandbox-escape counts (`out_of_sandbox_reads`). Probes override LLM judges on objective facts.
2. **Calibrated Binary Decision Model (optional)**: Single batched `noul` request (`>=0.70 YES`, `<=0.30 NO`, middle `AMBIGUOUS`; retry once on HTTP 502/503, fail closed on 401/403/429).
3. **Cross-Family Atomic Judge**: Strict distinct model family (no self-judging); atomic `YES/NO + verbatim quote` per criterion (holistic 0–100 scores banned).

## 4. Portable Configuration
Keep all private endpoints, model IDs, and runtime extensions OUTSIDE the skill package via environment variables (`SKILL_LOOP_ALLOWED_MODELS`, `SKILL_LOOP_MODEL_FAMILIES`, `SKILL_LOOP_CROSS_JUDGES`, `SKILL_LOOP_DECISION_URL`, `SKILL_LOOP_DECISION_KEY_FILE`, `SKILL_LOOP_PI_EXTENSION`) or user-local `<HOME>/.config/skill-loop/config.json`.
