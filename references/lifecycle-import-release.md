# Lifecycle: Import, Reconcile, Release, Rename & Retire

## 1. Establish Identity & Classify Deltas
Record the exact planes present: proposed source + revision, maintained workspace, canonical catalog, loaded runtime copy, and remote. Do not rely on matching names, timestamps, or hashes alone to prove ownership or permission to sync.

Classify every added, missing, or changed path:
- **Portable skill behavior** -> merge into portable artifact.
- **Host / runtime binding** -> keep in owning host layer or thin user-local config.
- **Local safety extension** -> preserve unless explicitly superseded.
- **Private / runtime state, caches, vendor, evidence** -> exclude from portable source (see [Privacy & Boundaries](privacy-and-boundaries.md)).
- **Unrelated pre-existing drift** -> leave untouched and report separately.

To upgrade a maintained upstream without forking: compare the complete package (code, references, templates, licenses), back up affected targets, test representative real behavior in a task-owned scratch dir (isolated `HOME`/`TMPDIR`, no auto-open/update), copy reviewed upstream files byte-for-byte, and verify native loading before updating provenance records.

## 2. Independent Release States & Authorization
Never use one state as proof of another:
1. **Prepared**: reviewed artifact, explicit path allowlist, backups, rollback command, and checks exist.
2. **Canonical applied**: reviewed bytes exist in the named canonical target.
3. **Runtime deployed**: reviewed bytes exist at the named consumer AND a fresh native loader + live post-cutover verification succeeded.
4. **Published**: explicit paths pushed to named remote/branch, verified by `git ls-remote` + clean-clone blob parity.
5. **Retired**: obsolete entries removed under explicit scope with rollback + non-resurrection check.

Resolve authorization per named action and target. Never infer commit, push, remote branch changes, deletion, retirement, broad global sync, or deployment to unlisted devices/profiles from preparation, review, or single-target approval.

## 3. Freeze Scope, Deploy & Verify
- Record exact path allowlist, unrelated dirty paths (leave unstaged/untouched), active writers (require affirmative exit/lock release before replacing a writer — timeout is not exit), and reversible backup.
- Before atomic swaps, verify source staging file and destination live on the same filesystem (`st_dev`) to avoid cross-volume `EXDEV` failures.
- For dirty source repos, publish from an isolated clone (`git clone --single-branch --branch <branch> <remote> <dir>`), stage explicit paths only, and verify the original working tree stays unchanged.
- On failure at any target, stop that target immediately, inspect hashes, and roll back when continuing would leave an unsafe consumer.

## 4. Rename, Replace & Retire
Classify every old-name hit as active consumer, inbound reference, mapping, generated output, compatibility surface, historical record, or unrelated text. Update only authorized active references (preserve labeled history). Remove the old entry only after replacement observations pass and forward/reverse sync mappings cannot resurrect it.
