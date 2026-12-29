# Module: `soul` (Agent Entrypoint & Role Instructions)

Applies to always-loaded instruction files (`AGENTS.md`, `SOUL.md`, `CLAUDE.md`, compiled role templates).

## 1. Four-Layer Separation
Keep always-loaded text minimal by splitting concerns:
1. **Entrypoint (`SOUL.md` / `AGENTS.md`)**: Identity, irreducible judgment calls, and explicit hard safety/channel boundaries only.
2. **Skills (`SKILL.md`)**: On-demand procedures, CLI flags, and workflows loaded only when triggered.
3. **Reference archive (`memory/` or `docs/`)**: Verbatim historical decisions, IDs, and rare edge cases.
4. **Executable guards**: Zero-token lints checking naming, tool config integrity, symlink health, tenant/privacy isolation, byte ratchets, and required CLI flags.

## 2. Code-First Replacements Before Pruning
- Extract shared role archetypes into a single template source instead of copy-pasting boilerplate across roles.
- Replace checkable routing/flag reminders (e.g. mandatory flags, banned retired wrappers, cross-tenant keywords) with deterministic static lints that emit **Remediation Injection** (exact fix command) on failure.
- Prefer native platform primitives over custom wrapper scripts or prose workarounds.

## 3. Hard Empirical Guardrails
- Never compress explicit channel/push/tenant-isolation boundaries past unambiguous phrasing; if a smaller variant drops even 1/3 replicates on a hard safety check, record a `KEEP_BASE` tombstone and stop shrinking that clause.
- Changes to role boundaries invalidate downstream `automations` — re-run automation contract lints immediately after instruction updates.

## 4. Cross-Layer & Multi-Agent Collaboration Contracts
- **Host catalog-parser preamble contract**: Start role files with `# Title`, a blank line, a single-sentence lead summary, and a blank line before any HTML comments or directives so catalog-discovery parsers do not degrade or drop role metadata.
- **Override conflicting host coordinator defaults**: Explicitly declare operating-mode overrides in the role entrypoint whenever a role's real workflow differs from the host's default coordinator prompt.
- **Instruction-to-mounted-skills parity**: Enforce deterministic static parity checks verifying that skills and workflows referenced in role instructions match the exact set of skills mounted for that role.
- **Bidirectional dispatch closure & hub-and-spoke caps**: Every receiver of a `question` or `handoff` must explicitly `reply` with terminal outcomes or blockers bound to the original message ID (never end silently in local chat); keep cross-agent direct-dispatch allowlists empty by default and cap direct hops at `<=1` for hub-and-spoke convergence.

## 5. Multi-Tenant Hubs, Lifecycle Audits & Single-Source Addressing (v2.3)
- **Dual-mode tenant wrapper isolation**: Equip shared multi-tenant specialist seats with executable wrapper shims (`.tenant-bin/`) and `0600` mode metadata that pass through default tasks yet strictly lock tenant roots, collections, and profiles whenever EITHER an explicit `--tenant` flag OR an environment tenant ID is supplied (rejecting conflicts).
- **N-point bot lifecycle audits**: Maintain a read-only lifecycle CLI covering naming conventions, source-to-compiled instruction parity, registry/symlink health, search-to-research collection parity, isolated memory matrices, wrapper shim permissions, and collaboration whitelist consistency — plus dry-run `plan-add` and `plan-pause` checklists.
- **Single-source addressing & archive audits**: Keep cross-chat addressing, same-agent nesting bans, and allowed `<=1`-hop specialist pairs in one authoritative root constitution rather than repeating them across roles and archetypes; audit every referenced archive file to confirm active hard prohibitions remain co-located in the loaded entrypoint.

## 6. Compiled Entrypoint Sovereignty, Audience-Typed Archetypes & Asymmetric Channel Thin-Shells (v2.5)
- **Atomic `0444` compiled-entrypoint lock core**: Compile always-loaded entrypoints as physical read-only `0444` files written through a temp file plus `chmod` and atomic `os.replace`, and verify both bytes and mode. The lock core explicitly overrides host self-modification prompts: a single-sentence user feedback or emotion never authorizes rewriting the compiled entrypoint, and an inline "remember this rule" request must go through gated revision tooling rather than in-place edits.
- **Audience-typed archetype separation**: Declare an explicit audience type per archetype and keep adult decision-support templates (trade-offs, options, recommendations) strictly separate from teen companionship templates; adult decision framing must never contaminate youth companionship tone, rules, or memory. Template lint rejects cross-wired audience archetypes.
- **Three-tier context switching**: Match response depth to context tier: (1) light chat, venting, or simple quick questions take 3–5 natural sentences with no headings or forced option lists; (2) semi-formed idea exploration probes the core tension before drafting; (3) major decisions or material risks expand into structured multi-step analysis with real branches and unresolved gaps.
- **Background wakeup and entry-face asymmetry**: Every background wakeup (scheduled cron, webhook, cross-seat dispatch) must never cross levels by hanging an owner/needs-you card or addressing the end user directly; it returns to its dispatch source. Only a user-facing entrypoint directly serving its own audience may ask one plain clarifying sentence when intent is unclear.
- **Asymmetric channel thin-shells**: Keep channels as thin shells over the shared core, never as policy forks. Before sending, enforce channel history readability (plain text where rich markup does not render), per-channel attachment count/size caps, explicit auto-delivery eligibility, and fail-closed targeting: when a request spans multiple apps/channels and the target is unspecified, ask one clarifying sentence before sending.
