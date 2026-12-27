# Module: `repo` (Owned Code Repositories & Specs)

Applies to `AGENTS.md`, `CLAUDE.md`, Cursor rules, `README.md`, and architecture/spec Markdown inside code repositories.

## 1. Inventory & Code-First Replacement
1. Measure exact UTF-8 byte sizes of every agent-facing instruction and architecture doc.
2. Mine recent git history, PR review comments, and incident/rollback logs (`engine/retro.py`) to locate recurring failure modes.
3. Classify every claim:
   - `restates_code` (types, schemas, directory trees already visible in code) -> **delete**.
   - `enforceable_as_code` (import boundaries, layering rules, naming conventions, config invariants, API contracts) -> **encode as linter, type constraint, or CI contract test FIRST**, with Remediation Injection in error messages, then delete the prose.
   - `irreducible_judgment` (trade-offs, non-obvious invariants, release/security gates) -> **keep concisely**.

## 2. Execution-Backed Diff Ablation
- Test only with real repository tasks that produce code diffs and run the real build/test suite (never single-turn essay QA).
- Use clean isolated clones differing ONLY in the instruction text under test (A: current full docs, B: pruned docs + code guards, C: minimal root instructions).
- Grade **blinded diffs + test/probe exit results** (strip branch names, commit SHAs, and variant labels) and audit which docs were actually opened vs `never_opened`.
- Convert every recurring trial failure into a new CI check or unit test rather than adding prose back.

## 3. Evaluation & Engine Stress-Hardening Invariants (v2.3)
- **Shell & tilde sandbox escape auditing**: Expand `~` (treating unexpanded `~user` as out-of-sandbox) and parse `bash`/`sh` commands and redirections for absolute, tilde, or parent-traversal paths so shell calls cannot silently read outside the fixture.
- **Non-finite & strict exec-mode ratchets**: Reject `NaN`/`Inf` in every score, spread, and threshold field, and gate promotion on an explicit execution-mode allowlist (`sandbox`, `exec`, `repo`, `tool`) plus a verified probe flag.
- **Scale & concurrency safety**: Validate dependency DAGs with iterative 3-color explicit-stack DFS (no recursion limits on 5,000+ node chains), serialize graph read-modify-write updates with an exclusive file lock, and skip malformed JSONL trace lines with line-numbered warnings by default (`strict=True` raises).

## 4. Observability, Units & Bounded State (v2.4)
- **No terminal-state overwrite**: Never let a final success snapshot erase retries, fallbacks, trips, or degraded attempts; persist append-only attempt/fallback traces and clear queues only after explicit ACK.
- **Single-hop deltas & unified units**: Compute per-hop/per-attempt deltas instead of accumulating lifetime counters, and suffix every timing field with one consistent unit (`*_ms` or `*_s`) without mixing them.
- **Bounded directories, queues & locks**: Every persisted directory/queue declares an active consumer plus TTL/rotation and orphan `.lock` reclamation; check stale state on a schedule.
- **Structured diagnostics with zero echo**: Emit machine-readable, redacted diagnostic codes/reasons without echoing secrets, raw payloads, or full logs.
