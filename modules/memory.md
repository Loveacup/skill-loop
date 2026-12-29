# Module: `memory` (Layered Memory & Hygiene Guards)

Applies to persistent agent memory (`MEMORY.md`, topic archives, semantic memory stores, and knowledge bases).

## 1. Four-Layer Boundary Contract
| Layer | Role | Forbidden | Executable Guard |
|---|---|---|---|
| L1 Hot Memory (`MEMORY.md`) | Durable preferences, hard boundaries, active routes, short pointers to L2 | One-off closure diaries, commit SHAs, backup paths, retired flows, copies of entrypoint prose | Role-tiered char/line/fact budgets (measured on body text after stripping auto-injected provenance), broken-pointer check (Unicode/brace-safe), near-duplicate detector, ephemeral-report detector (exempting short archive pointers), tenant-leak scanner |
| L2 Topic Notes (`memory/*.md`) | Deep runbooks, lossless archives, structured references | Unindexed orphan dumps | Orphan check requiring an explicit link from L1, entrypoint, or `00-index.md` / `README.md` |
| L3 Semantic Store | Cross-session retrieval & synthesized pages | Unlisted stray collections/banks | Read-only allowlist check alerting on unexpected collections |
| L4 Source-of-Truth KB | Evergreen curated documentation | Transient runtime logs | Index health & drift checks |

- **Zero resident memory on shared multi-tenant hubs**: Shared multi-tenant processing hubs serving isolated tenants must bind zero resident single-subject memory services (pass sanitized task context per request only), backed by a static configuration guard that blocks accidental binding of personal or single-tenant memory credentials.
- **L2 archive & journal exemptions**: L2 orphan checks explicitly exempt cold-backup snapshot directories (`backups/`, `archive-pre-slim-*`) and chronological `journal/` logs so lossless archives are not flagged as active-topic orphans.

## 2. Empirical Rules
- **Stale memory actively degrades accuracy**: Bloated outdated facts cause hallucinations on current state; a concise pointer index improves both accuracy and token cost (often 3x–5x cheaper than unindexed search).
- **Code guards beat prose redlines**: Explicit "always pass collection X" prose fails silently under routine load; enforce collection allowlists in code.
- **Keep platform-specific memory CLI syntax once in the host entrypoint**: Agents cannot guess proprietary memory-removal commands from a bare header; document once at the root rather than duplicating across agents.
- **Verify cleanup mechanically**: After an agent compacts its own memory, run the duplicate, broken-pointer, and byte-budget linter to catch missed deletions.

## 3. Structural Guards, Elastic Ratchets & Wait-Queue Hygiene (v2.3)
- **Strict L1 schema & retired-architecture checks**: Enforce standard header lines, leading `YYYY-MM-DD` dates on every bullet fact, expanded ephemeral-report regexes (with short `<=180`-char pointer exemptions pointing to L2 topic notes), and active-ban scans catching claims that reference retired single-store architectures.
- **Elastic fleet ratchets**: Pair per-role character/fact/line budgets with tightening fleet-wide byte ceilings across instructions, memory, and automation prompts so regressions surface immediately as byte creep.
- **Stale wait-queue & dead-dependency checks**: Flag `waiting` work items idle beyond `48h` with neither an active worker dispatch nor a linked enabled trigger automation, and hard-fail dependency references (`waitsOn`) targeting already closed (`done` / `canceled`) items.

## 4. Damped Preference Loop & Ratchet Headroom Law (v2.5)
- **Weekly damped preference distillation**: Every week distill accumulated preference feedback into `(trigger_context, calibrated_proportion, stop_boundary)` tuples — the triggering situation, the calibrated degree of adjustment, and where the adjustment must stop — instead of one-way absolute persona rules. A single-sentence remark or emotional message adjusts only the matching tuple and never rewrites a permanent blanket rule.
- **Zero-model extreme-absolute term lint with safety counterexamples**: Run a zero-token deterministic lexicon/regex lint over preference and persona memory for unbounded extreme absolute communication rules (such as "always cold", "never praise", or "must every time"). Pair the lint with safety-isolation and compliance hard-line counterexamples (for example "never cross tenant", "never leak", "never place orders", "never push") and assert zero false positives on those hard lines; safety and compliance hard lines remain absolute and are exempt from damped rewriting.
- **L1 `MEMORY.md` ratchet headroom**: Apply every periodic L1 `MEMORY.md` write against a total cap that reserves at least `>=10%` headroom, never pinning at 99% or hugging the ceiling. Prune, deduplicate, and push details to L2 before the next write so burst updates cannot overflow the cap.
