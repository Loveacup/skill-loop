# Module: `automation` (Scheduled & Event-Driven Automations)

Applies to recurring prompts, webhook handlers, watch tasks, and operational crons.

## 1. Zero-Token Prechecks First
Before waking an LLM on a recurring schedule, push every deterministic gate into a zero-token precheck script:
- Date/timezone window math and empty-day silence.
- Idempotency checks (skip if today's complete artifact already exists; never let a partial stub suppress a real run).
- Lock/busy checks and safe skip on sleeping peers.
- Live runtime verification after cutovers (daemon running state, binary signature, TCP/HTTP listener, filesystem volume parity).

## 2. Subtraction & Native Primitives
- Periodically audit for zombie, disabled, or overlapping schedules; delete or merge before tuning prompt wording.
- Use native platform CLI commands directly; avoid thin custom wrapper scripts that drift from upstream behavior.
- Never hardcode volatile model IDs inside automation definitions if the host supports inheriting the owning agent's current model.

## 3. Prompt Discipline & Validation
- Keep operational prompts concise (target `<4 KB`); move long checklists into on-demand runbooks and verify with sandbox tool-open logs that agents actually open them.
- Verify immutable invariants (schedule, target session mode, event filter, precheck exit semantics) before and after every edit.
- Do NOT run essay-only LLM ablations on small operational prompt tweaks; validate with precheck unit tests and a live dry-run smoke test.

## 4. Cross-Layer Path, State & Outbound Alert Contracts
- **Executable path verification**: Mechanically verify that every local script or precheck path referenced by an automation exists on disk and has executable permissions before activation.
- **Pure managed skill directories**: Never place unregistered ad-hoc scripts or mutable `state/` directories inside managed `skills/` trees; keep managed skills pure and canonical, and store mutable runtime state in external state directories.
- **Explicit outbound exit for fresh-session crons**: Require every isolated fresh-session (`new`-session) recurring automation to declare and verify an explicit outbound alert, ticket, or notification exit path so failures and findings never vanish into a silent black hole.

## 5. Dynamic Following, Expiry & Two-Tier Weekly Inbox Routing (v2.3)
- **Dynamic agent-following parity**: Keep automation launch overrides (`launchSetup` / explicit model pins) empty so jobs dynamically follow the owning agent's current runtime; verify resolved runtime parity silently against the owning agent without hardcoding volatile model IDs.
- **Expired schedule sweeps**: Automatically flag enabled one-shot (`once`) automations past `by + grace`, expired `UNTIL=` rules, and fixed calendar-window cron schedules whose end date has elapsed.
- **L1→L2 two-tier weekly inbox routing**: Route routine operational triage through a weekly L1 ops inbox that silences healthy noise and forwards non-urgent escalations into a single weekly L2 approvals inbox via `handoff` (rather than spawning orphan `--chat new --type question` side-chats on every alert). Provide an idempotent `--ensure` mode (create only missing/closed pointers) alongside scheduled `--rotate` and dual-pointer `--check`.

## 6. `--ensure` Boundaries, Layered Dispatch & Incremental State Anchors (v2.4–v2.5)
- **`--ensure` rebuilds only confirmed absence/closure**: Recreate a pointer/thread only when the target is explicitly missing or closed; fail closed (abort, never duplicate-create) on IPC timeout, network error, or unknown state.
- **Annual 5-field cron vs fixed windows**: Parse 5-field cron correctly for annual/rare schedules, and evaluate date-bounded fixed windows separately so expired fixed-window jobs are flagged while annual schedules are not.
- **Informational links vs blocking dependencies**: Separate informational references (e.g. item links) from blocking `waitsOn` dependencies; only blocking dependencies fail when the target item is closed.
- **Stale cutover/rollback directory TTL sweeps**: Periodically inspect cutover/rollback directories with TTL and prune unreferenced stale snapshots so disk space does not rot silently.
- **Layered routing for cross-seat dispatch**: Cross-seat dispatch triggers from cron, webhook, or handoff all traverse the layered routing path; specialists never attach directly to the owner card or hang an owner/needs-you card on the human owner. Dispatch results return to their originating source, and a seat's own automations route through L1 ops for noise suppression.
- **Closed-consume self-healing & fail-closed IPC**: Consuming a `closed` item/pointer must ensure idempotent self-healing from confirmed terminal state; on IPC timeout, network error, or unknown remote state, fail closed and abort instead of guessing or duplicate-creating.
- **Incremental Decimal state anchors**: High-frequency state anchors store pure per-tick increments, compare thresholds with exact `Decimal` arithmetic (no binary-float drift), suppress re-broadcast of already-reported same-day announcements, and attach only a static footer instead of replaying old announcements. Mark `analyzed` only after the downstream step succeeds; failure leaves it unmarked for retry.
