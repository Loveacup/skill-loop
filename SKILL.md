---
name: skill-loop
description: Design, author, govern, audit, and evolve Agent Skills and instructions (AGENTS.md, SOUL, memory, prompts, specs) via durability filters, failure-trace retro, code-first guards, causal graphs, and execution-backed AutoResearch.
type: routine
version: 2.6.0
license: MIT
---

# Skill Loop (`skill-loop`)

Build durable, compounding agent capabilities and prune dead prose: supply only non-inferable expertise, enforce checkable rules in code/types/lints/probes first, and prove empirically what earns its context window.

## Mode A — Author, Revise, or Govern Skills
1. **Durability filter**: Separate short-lived `model-crutch` workarounds (keep minimal, retire early) from `compounding` assets (taste/domain contracts, external deterministic verifiers, hard safety boundaries).
2. **Discoverable & co-located design**: Lead `description` with concrete operation + trigger moment so it survives truncation. Keep mandatory flags and **hard bans co-located in the entrypoint** — never hide active prohibitions behind narrow reference labels; verify reference archives only store passive IDs/history.
3. **Experience loop & attribution**: Keep raw evidence, candidate experience, and adopted guidance separate; tag `INV` (cross-domain) vs `DOM` (domain-local); isolate held-out rubrics/answers at intake; attribute atomic logical units as `helped / hurt / no_observed_effect / confounded`.
- Load: [authoring-and-collection](references/authoring-and-collection.md) | [experience-evolution](references/experience-evolution.md)
4. **Sovereign entrypoints & damped preferences**: Compile entrypoints as atomic `0444` artifacts overriding host self-edit prompts; separate adult-decision and teen-companionship audience archetypes, three-tier context, and channel thin-shells (readability, attachment caps, delivery eligibility, multi-app fail-closed clarification). Distill preferences weekly as `(trigger_context, calibrated_proportion, stop_boundary)` with zero-model absolute-term lint plus safety counterexamples and `>=10%` L1 headroom.

## Mode B — Audit, Code-Replace & Execution-Backed Ablation
1. **Retro from real traces (`engine/retro.py`)**: Cluster by `(layer, root_cause/plugin)` with per-bucket dedupe (malformed JSONL warns & skips unless `strict=True`); `--check-source-completeness` flags missing `attempt`/`round` or all-green high-revision traces as suspected final-state overwrite. Never add reactive prose for a failure class code can prevent.
2. **Code first & net subtraction**: Classify claims into `restates_code` (delete), `enforceable_as_code` (native dynamic agent-following, L1→L2 weekly inbox routing, dual-mode tenant-bin isolation, N-point lifecycle checks, header/date/retired-arch/ephemeral memory guards, stale wait/expiry checks, equals-form CLI lints, `--mounted` vs `--all-catalog` scope maps, and tests FIRST, then delete prose), and `irreducible_judgment` (keep concisely).
3. **Execution-backed AutoResearch (`engine/runner.py`, `engine/autoresearch.py`)**:
   - **Eligibility gate**: Skip LLM ablations on routine `<8 KB` docs or bugfixes — use deterministic tests and live probes. Reserve AutoResearch for heavy (`>=8 KB`) skills, code repos with tests, or data-backed decision modules.
   - **Hardened anti-essay gate**: Reject single-turn/non-allowlist modes (`sandbox|exec|repo|tool` + strict `has_execution_probe is True`), non-finite scores (`NaN/Inf`), shell/tilde/`$HOME`/`..`/`bash -c` sandbox escapes (`out_of_sandbox_reads > 0`), missing/non-finite `spread` when `max_spread` is set (`NO_ENTRY`), `spread > max_spread`, or any miss on `hard_safety_criteria`. Require frozen protocol SHA-256, `n=3`, and dual non-self judges.
   - **Contrary-case & shadow-trial guards**: Optional `max_losses`/`require_contrary_case` gates fail closed (`NO_ENTRY` for malformed or missing fields; `KEEP_BASE` when paired losses exceed the limit or valid strict-int `contrary_cases_passed < contrary_cases_total`, the latter recording `legitimate-exception over-blocking`), while zero-byte `evaluate_shadow_trial()` consumes caller-supplied events (the suite does not forward counts) whose flags are collector-provided booleans, gating promotion on taint, minimum would-fire samples, false-positive, and self-recovery rates.
   - **v2.6 eval hygiene gates**: `check_eval_blinding()` word-boundary scans candidate workspace paths, filenames, and prompt for `eval/test/judge/experiment/rubric/score/compare/benchmark/candidate/arena`, with exact `allowed_domain_terms` exemptions (e.g. test-runner fixes). Negative-control regression or significant bloat (`>=1.25x` bytes/tokens) returns `KEEP_BASE`; mandatory paired A/B then B/A normalized validation ties on order flip, blocks promotion when an order is missing, and flags `verbosity_bias` for a `>=1.25x` longer winner with no objective probe gain. Transcript parsing separates tool-opened `opened` from `in_prompt_only`; on dropout/non-adherence compute full-allocation `itt_summary` (missing outcomes 0) before per-protocol, and fail closed (`NO_ENTRY`) if dropout can flip promotion.
4. **Causal failure graph (`graph.json`, `engine/graph_loop.py`)**: Model `caused_by`, `prevented_by`, `verified_by`, `supersedes_prose`, and `feeds_back_to`; validate via iterative 3-color DFS with file-locked concurrent updates and check `graph_loop.py coverage`. v2.6 adds four `INV` root causes (`18/18` coverage).
5. **Rule-enforcer audit (`engine/retro.py`)**: `audit_rule_enforcers()` checks `architecture`/`type`/`lint_ci`/`test`/`prose_only` enforcers against failure history: `prose_only` with count `>=2` is `UPGRADE_REQUIRED`; a root cause eliminated by architecture is `RETIRE_CANDIDATE`.

## Non-Negotiable Boundaries
- **Named-action gate**: Authoring, audit, or review never authorizes `git push`, deployment, repointing, or retirement (`push_policy=never`).
- **Privacy boundary**: Scan ALL non-binary crossing files (`b"\x00"`-free) for secrets, host paths, emails, private IPs, and tenant markers; re-scan after every edit.
- **Layered reporting**: Report `Prepared`, `Canonical applied`, `Runtime deployed` (fresh loader + live probe), `Published`, and `Retired` independently.
- **Ownership**: Keep hard boundaries in the owning entrypoint; never touch unrelated dirty files or active writers.

## References
- Surface modules: [soul](modules/soul.md) | [automation](modules/automation.md) | [memory](modules/memory.md) | [skill](modules/skill.md) | [repo](modules/repo.md)
- Playbooks: [authoring-and-collection](references/authoring-and-collection.md) | [experience-evolution](references/experience-evolution.md) | [methodology-loop](references/methodology-loop.md) | [privacy-and-boundaries](references/privacy-and-boundaries.md) | [lifecycle-import-release](references/lifecycle-import-release.md) | [local-skillhub](references/local-skillhub.md)
- Checks: `python3 scripts/check.py --portable` and `python3 -m unittest discover -s engine -p 'test_*.py'`
