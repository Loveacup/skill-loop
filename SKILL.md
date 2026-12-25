---
name: skill-loop
description: Design, author, govern, audit, and evolve Agent Skills and instructions (AGENTS.md, SOUL, memory, prompts, specs) via durability filters, failure-trace retro, code-first guards, causal graphs, and execution-backed AutoResearch.
type: routine
version: 2.2.0
license: MIT
---

# Skill Loop (`skill-loop`)

Build durable, compounding agent capabilities and prune dead prose: supply only non-inferable expertise, enforce checkable rules in code/types/lints/probes first, and prove empirically what earns its context window.

## Mode A — Author, Revise, or Govern Skills
1. **Durability filter**: Separate short-lived `model-crutch` workarounds (keep minimal, retire early) from `compounding` assets (taste/domain contracts, external deterministic verifiers, hard safety boundaries).
2. **Discoverable & co-located design**: Lead `description` with concrete operation + trigger moment so it survives truncation. Keep mandatory flags and **hard bans co-located in the entrypoint** — never hide active prohibitions behind misleading narrow labels (e.g. "port details") where agents will not open them.
3. **Experience loop & attribution**: Keep raw evidence, candidate experience, and adopted guidance separate; tag `INV` (cross-domain) vs `DOM` (domain-local); isolate held-out rubrics/answers at intake; attribute atomic logical units as `helped / hurt / no_observed_effect / confounded`.
- Load: [authoring-and-collection](references/authoring-and-collection.md) | [experience-evolution](references/experience-evolution.md)

## Mode B — Audit, Code-Replace & Execution-Backed Ablation
1. **Retro from real traces (`engine/retro.py`)**: Cluster recurring incidents, rollbacks, and reworks by `(root_cause, scope[INV|DOM])`. Never add reactive prose for a failure class code can prevent.
2. **Code first & net subtraction**: Classify claims into `restates_code` (delete), `enforceable_as_code` (encode as native primitives, typed schemas, remediation-injecting lints, cross-layer contract checks, bidirectional multi-agent/host-parser parity guards, live post-cutover probes, or tests FIRST, then delete prose), and `irreducible_judgment` (keep concisely). Every pass must leave net lower complexity.
3. **Execution-backed AutoResearch (`engine/runner.py`, `engine/autoresearch.py`)**:
   - **Eligibility gate**: Skip LLM ablations on routine `<8 KB` docs or bugfixes — use deterministic tests and live probes. Reserve AutoResearch for heavy (`>=8 KB`) skills, code repos with real test suites, or data-backed decision modules.
   - **Anti-essay-illusion gate**: Single-turn essay QA without tool execution or deterministic probes is rejected (`NO_ENTRY`). Require isolated sandboxes, frozen protocol SHA-256, `n=3` replicates, `out_of_sandbox_reads == 0`, `max_spread == 0` on `hard_safety_criteria`, and dual non-self judges.
4. **Causal failure graph (`graph.json`, `engine/graph_loop.py`)**: Track `caused_by`, `prevented_by`, `verified_by`, `supersedes_prose`, and `feeds_back_to`; verify zero uncovered root causes via `graph_loop.py coverage`.

## Non-Negotiable Boundaries
- **Named-action gate**: Authoring, audit, or review never authorizes `git push`, deployment, repointing, or retirement (`push_policy=never`).
- **Privacy boundary**: Scan ALL crossing files (prose, code, fixtures, configs) for secrets, host paths, emails, private IPs, and tenant markers; re-scan after every edit.
- **Layered reporting**: Report `Prepared`, `Canonical applied`, `Runtime deployed` (fresh loader + live probe), `Published`, and `Retired` independently.
- **Ownership**: Keep hard boundaries in the owning entrypoint; never touch unrelated dirty files or active writers.

## References
- Surface modules: [soul](modules/soul.md) | [automation](modules/automation.md) | [memory](modules/memory.md) | [skill](modules/skill.md) | [repo](modules/repo.md)
- Playbooks: [authoring-and-collection](references/authoring-and-collection.md) | [experience-evolution](references/experience-evolution.md) | [methodology-loop](references/methodology-loop.md) | [privacy-and-boundaries](references/privacy-and-boundaries.md) | [lifecycle-import-release](references/lifecycle-import-release.md) | [local-skillhub](references/local-skillhub.md)
- Checks: `python3 scripts/check.py --portable` and `python3 -m unittest discover -s engine -p 'test_*.py'`
