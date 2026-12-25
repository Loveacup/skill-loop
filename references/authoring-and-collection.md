# Authoring & Collection Governance

Load when designing a new skill from scratch, revising an existing skill's structure or trigger, or deduplicating a multi-skill catalog.

## 1. Find the Non-Inferable Contribution
- Supply only what a capable model cannot reliably infer from the request or code alone: domain contracts, non-obvious tool flags/dialects, silent failure modes, and authorial taste boundaries. Leave standard connective reasoning to the model.
- Start from observed friction or real errors rather than imagined checklists. Prefer improving an existing capability owner over creating a competing skill.
- Write for the task across models: place workarounds that patch a single model's quirk inside a host/model config or adapter rather than over-constraining every model in the shared skill.

## 2. Anti-Depreciation Durability Filter (`model-crutch` vs `compounding`)
Classify every skill and rule before investing in or keeping it:
1. **Short-lived `model-crutch` guidance** (micro-procedures patching current model weaknesses): write the thinnest version that works, avoid heavy scaffolding, and retire once newer models pass unaided.
2. **Compounding taste & domain contracts** (authorial preferences, proprietary CLI/API dialects, real environment topology): durable across model upgrades because stronger models still cannot guess local contracts.
3. **Compounding external verifiers** (deterministic linters, typed schemas, live post-cutover probes, unit tests independent of LLM self-grading): keep permanent value across all model generations.
4. **Compounding hard boundaries** (privacy, trust-boundary isolation, human authorization gates, irreversible-action locks): never waived by higher model capability.

## 3. Truncation-Surviving Discovery (`name` & `description`)
- Consumers with large catalogs truncate `description`; lead with the **concrete operation and trigger moment** in ordinary user language so the deciding clause survives truncation.
- Add a brief adjacent non-trigger exclusion (`Not for ...`) when a real routing collision exists. Avoid workflow summaries, synonym piles, and marketing hype.

## 4. Co-Located Constraints (No Misleading Pointer Graveyards)
- Keep common direction, mandatory CLI flags/switches, and **all hard modification/safety bans** directly in `SKILL.md` (or the owning entrypoint) co-located with the action they guard.
- Put specialist depth and rare recovery behind explicit `[label](references/file.md)` links whose link text honestly states *what rules or cases live inside* and *when to open*. Never hide active prohibitions behind a narrow label such as "port details" or "historical archive" — agents will not open that file during routine execution.
- Define what finished looks like (target artifact, deterministic checks that count, and where to stop).

## 5. Collection Governance (Compare by Work, Not Vocabulary)
- **Distinguish planes**: inspect both on-disk directories and what each runtime selector actually exposes; distinguish aliases sharing one canonical path, upstream forks, and local adaptations before consolidating.
- **Compare by work**: screen overlaps by *outcomes, target objects, authorization boundaries, and stopping points* — shared nouns do not prove a collision, and different verbs do not prove separation.
- **Boundary probe**: test disputed pairs on realistic natural requests (core trigger, paraphrase, adjacent non-trigger, and explicit opt-out) with skill bodies and answer keys withheld from the selector test.
