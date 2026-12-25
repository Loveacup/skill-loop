# Local SkillHub & Catalog Adapter

Load only when changing skill placement, provenance, runtime exposure, generated entrypoints, or targeted consumer sync on a local skill hub.

## 1. Directory Meaning & Single Source
- **Canonical catalog**: keep one canonical directory per skill (e.g. `<HUB_ROOT>/catalog/<skill>/`) and deploy to consumers via hardlinks where supported (verify `nlink` / inode parity).
- **Staging/intake**: temporary intake directories are NOT stable runtime load targets.
- **Generated entrypoint stubs**: never hand-edit generated files; update the canonical generator config and run its check mode.
- **Cold archive**: history only, never an active load surface.

## 2. Targeted Deployment (Avoid Destructive Global Sync)
- When updating or mounting a single skill for specific consumers, **do NOT run global full-fleet rematerialization** that could overwrite or disturb unrelated isolated consumers.
- Instead: back up the target consumer's copy, materialize ONLY the authorized skill directory for the named consumer(s), verify inode/hash parity, verify `registry.json` parity across devices, and run read-only health checks.
- Always check `umask` (restrictive session umasks like `077` can write unreadable files); set `umask 022` when shared readability is required.

## 3. Authority Records & Policy
- Default release policy: **`push_policy=never`** (explicit human approval required before any `git commit` or `git push`).
- Updating authority records (catalog registries, lockfiles, runtime manifests) requires explicit scope covering the named record and row. Record only observed post-verification state — never pre-mark intended state as done.
- Companion CLI + skill installs: verify CLI version, bundled helpers/licenses, native loader discovery, and clean/invalid fixture smoke separately. Never initialize global project config inside `$HOME`.
