# skill-loop

[简体中文](README.zh-CN.md)

Portable kernel for authoring, auditing, pruning, and evolving Agent Skills and agent instructions (`SKILL.md`, `AGENTS.md`, `SOUL.md`, automations, layered memory, and code repositories).

Repository: [https://github.com/Loveacup/skill-loop](https://github.com/Loveacup/skill-loop) · [Changelog](CHANGELOG.md)

## Evolution from `skill-authoring`

`skill-loop` (`v2.6.3`) evolves from `Loveacup/skill-authoring` (`v6.3.2`) into a leaner, code-first, self-verifying dual-wing package with full Git history preserved. Obsolete prose-only guides and assets from `v6.3.2` were replaced by compact surface modules, a zero-dependency Python 3.9+ validation/evaluation engine, and a machine-readable causal failure graph ([graph.json](graph.json)).

## Dual-Wing Architecture

See [SKILL.md](SKILL.md) for the entrypoint specification.

- **Mode A — Build**: Durability filter (`model-crutch` vs `compounding`), truncation-surviving discovery and co-located prohibitions, and attribution-backed experience evolution ([references/authoring-and-collection.md](references/authoring-and-collection.md), [references/experience-evolution.md](references/experience-evolution.md)).
- **Mode B — Prune & Harden**: Failure-trace retro clustering (`engine/retro.py`), code-first net subtraction, execution-backed AutoResearch with hardened anti-essay-illusion gates (`engine/runner.py`, `engine/autoresearch.py`), and causal failure graph coverage ([graph.json](graph.json), [engine/graph_loop.py](engine/graph_loop.py)).

### What's New in `v2.6.2`

`freeze_protocol()` now writes and hashes the same UTF-8 bytes with LF line endings on Windows, macOS, and Linux.

### What's New in `v2.6.1`

- **R2 trust isolation and freeze protocol**: Candidate inputs and trajectories are untrusted; protocols are frozen with a SHA-256 manifest, missing evidence is rejected, blinding/privacy exfiltration is blocked, rollback deprecates candidates (`KEEP_BASE`), and the guarantee explicitly does not cover a compromised host or wholesale collector fabrication.
- **Fail-closed gates** ([engine/autoresearch.py](engine/autoresearch.py), [engine/runner.py](engine/runner.py), [engine/harness.py](engine/harness.py)): any-arm dropout/timeout/non-adherence requires double `KEEP` across ITT and per-protocol (double rejection never falls back to the median); `negative_control_failed` booleans flow from probes/trials and a failed or missing valid negative-control score when declared/required returns `DISCARD`; required negative controls must pass complete valid per-trial evidence for both arms and both orders before aggregation; `spread=None` is preserved and rejected; `out_of_sandbox_reads` is passed to discriminative-power checks; answer length is distinguished from system-byte growth, and `_bloat_gate` exempts bloat only for probe gain + paired `promote=True` + `verbosity_bias=False` when `allow_bloat_with_probe_gain=True` (default), keeping hard `max_bytes`. Pairwise judging uses true AB then BA via `pairwise_judge_fn(prompt,left,right)`; single-answer `judge_fn` is marked `order_repeat_consistency`.
- **Eval-blinding and trajectory hardening** ([engine/transcript_audit.py](engine/transcript_audit.py)): scans all delivered files and directories (including dotted dirs and empty `benchmark`, `evals`, `rubrics`), checks candidate prompt and appended task separately, and matches expanded English/Chinese evaluation/rubric/ablation terms while never flagging conventional `tests/`/`test_*.py` names; frontmatter never exempts, and only exact caller-declared trusted document digests are skipped; shell `cat/head/tail/sed/less/nl` reads count as `opened_files`.
- **Rule-enforcer audit hardening** ([engine/retro.py](engine/retro.py)): `False`/false/no/none/not_eliminated/architecture_not_eliminated/uneliminated/pending/partial vetoes `RETIRE_CANDIDATE` with priority; only explicit architecture elimination retires; CLI `--input` + `--rules` deduplicates stable rule IDs and accumulates `failure_history`.

### What's New in `v2.5.0`

- **Entrypoint, preference & channel modules** ([modules/soul.md](modules/soul.md), [modules/memory.md](modules/memory.md), [modules/automation.md](modules/automation.md), [modules/skill.md](modules/skill.md)): atomic `0444` compiled-entrypoint lock overrides host self-edit prompts; audience-typed adult-decision vs teen-companionship separation; three-tier context and channel thin-shells with history readability, attachment caps, auto-delivery eligibility, and multi-app clarification; weekly `(trigger_context, calibrated_proportion, stop_boundary)` preference distillation with zero-model absolute-term lint plus safety counterexamples and `>=10%` L1 headroom; layered cross-seat routing, closed-consume self-heal, fail-closed IPC, and Decimal incremental state anchors; `--mounted` vs `--all-catalog` scoping plus Same-Doc Supersession Sweep.
- **Causal graph `2.5`** ([graph.json](graph.json)): 4 new `INV` root causes and 4 guards reach `14/14` structural root-cause coverage (guard/test edges only; not runtime proof of host locks, approval, TTL, or orphan-lock behavior) with paired v2.5 offline contract tests in [engine/test_engine.py](engine/test_engine.py).
- **Bilingual root README, portable English elsewhere** ([README.md](README.md), [README.zh-CN.md](README.zh-CN.md), [SKILL.md](SKILL.md), [CHANGELOG.md](CHANGELOG.md)): the root README pair is bilingual (English primary and Chinese mirror); all other public docs are portable English with no host paths or tenant identifiers; `SKILL.md` shipped at version `2.5.0` and `<=6000 B` in that release.

### v2.4.0 Foundations

- **Engine hardening II** ([engine/transcript_audit.py](engine/transcript_audit.py), [engine/autoresearch.py](engine/autoresearch.py), [engine/harness.py](engine/harness.py), [engine/retro.py](engine/retro.py)): quote-aware shell token state machine catches bare `..`, `$HOME`, and nested `bash -c`/`sh -c` while exempting `awk`/`sed`/`grep` regex args; strict `has_execution_probe is True` and missing-`spread` `NO_ENTRY`; configurable `DOC_SUFFIXES` (e.g. `.id`) for `opened_counts`; `--check-source-completeness` and `(layer, root_cause/plugin)` bucketed dedupe.
- **Observability, state bounding & anti-self-attestation modules** ([modules/repo.md](modules/repo.md), [modules/automation.md](modules/automation.md), [modules/skill.md](modules/skill.md)): no terminal-state overwrite, unit-consistent single-hop deltas, TTL/orphan-lock GC, narrow `--ensure`/fail-closed IPC, annual cron vs fixed windows, human-approved non-self-attested rule changes, FP/FN fixtures, and three-tier crutch pruning.
- **Causal graph `2.4`** ([graph.json](graph.json)): 3 new `INV` root causes and 3 guards reach `10/10` structural root-cause coverage (guard/test edges only; this does not assert that runtime human approval, TTL, or orphan-lock behavior checks were executed or signed off) with full edge types.
- **Changelog** ([CHANGELOG.md](CHANGELOG.md)): versioned record of changes.

### v2.3.0 Foundations

- **Dynamic agent-following, schedule expiry & L1→L2 weekly inbox routing** ([modules/automation.md](modules/automation.md)): Keep launch overrides empty with silent owning-agent parity checks, detect expired `once` / `UNTIL=` / fixed-window cron schedules, and funnel non-urgent escalations into a weekly L2 approvals inbox via `handoff` instead of orphan `--chat new --type question` side-chats (with idempotent `--ensure`).
- **Dual-mode tenant wrappers, lifecycle audits & single-source addressing** ([modules/soul.md](modules/soul.md)): Enforce `.tenant-bin/` wrapper isolation on both `--tenant` and environment tenant IDs, codify N-point bot lifecycle audits (`audit`, `show`, `plan-add`, `plan-pause`), and keep cross-chat addressing, same-agent nesting bans, and `<=1`-hop allowlists in one authoritative root constitution.
- **Memory schema guards, elastic ratchets & wait-queue hygiene** ([modules/memory.md](modules/memory.md)): Enforce standard headers, leading `YYYY-MM-DD` dates, retired-architecture bans, expanded ephemeral-report regexes (with `<=180`-char pointer exemptions), tightening fleet byte ratchets, and detection of stale `waiting` items (>48h without active trigger) and dead `waitsOn` dependencies.
- **Full non-binary privacy scanning & CLI equals-form lints** ([modules/skill.md](modules/skill.md), [scripts/check.py](scripts/check.py)): Scan EVERY non-binary file (`b"\x00"`-free) instead of a narrow extension allowlist, and match `--to=bot:` alongside `--to bot:`.
- **Engine stress-hardening** ([modules/repo.md](modules/repo.md), [engine/](engine/transcript_audit.py)): Expand `~`/`~user` and parse `bash`/`sh` commands and redirections for sandbox escapes; reject `NaN`/`Inf` scores and non-allowlist execution modes in `decide_ratchet()`; switch `validate_graph()` to iterative 3-color explicit-stack DFS (tested on 5,000-node chains/cycles) with exclusive `<graph>.lock` file locking on `update_node_metrics()`; skip malformed JSONL trace lines with line-numbered warnings by default (`strict=True` raises).
- **Expanded causal graph & tests** ([graph.json](graph.json), [engine/test_engine.py](engine/test_engine.py)): Schema `2.3` maps 7/7 root causes to guard/test nodes (graph structural coverage).

## Quick Verification (Zero-Dependency Python 3.9+)

```sh
python3 scripts/check.py --portable --standalone
python3 -m unittest discover -s engine -p 'test_*.py'
python3 engine/graph_loop.py validate graph.json
python3 engine/graph_loop.py coverage graph.json
```

## Surface Modules & References

- **Surface modules**: [soul](modules/soul.md) · [automation](modules/automation.md) · [memory](modules/memory.md) · [skill](modules/skill.md) · [repo](modules/repo.md)
- **Playbooks**: [authoring-and-collection](references/authoring-and-collection.md) · [experience-evolution](references/experience-evolution.md) · [methodology-loop](references/methodology-loop.md) · [privacy-and-boundaries](references/privacy-and-boundaries.md) · [lifecycle-import-release](references/lifecycle-import-release.md) · [local-skillhub](references/local-skillhub.md)
- **Validation & engine**: [scripts/check.py](scripts/check.py) · [engine/graph_loop.py](engine/graph_loop.py) · [engine/test_engine.py](engine/test_engine.py)

## Security & Trust Boundaries

- **Zero network calls by default**: All validation, graph checks, and offline unit tests run locally using the Python 3.9+ standard library only.
- **No installer or background daemon**: This repository is a static skill and CLI toolkit; it does not install hooks, modify host configs, or run resident services.
- **Named-action gate (`push_policy=never`)**: Authoring, auditing, or reviewing never authorizes `git push`, deployment, repointing, or retirement.
- **Portable privacy boundary**: Run `scripts/check.py --portable --standalone` before sharing to scan all non-binary files for host paths, email addresses, and private IPs; see [references/privacy-and-boundaries.md](references/privacy-and-boundaries.md).
- **License**: Released under the MIT License — see [LICENSE](LICENSE).
