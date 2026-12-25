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
