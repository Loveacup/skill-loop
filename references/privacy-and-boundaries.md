# Privacy & Trust-Boundary Review

Load whenever files, generated outputs, or git history cross a trust boundary (public repository, external organization, or runtime-to-source import).

## 1. Exact Review Set
Cover every byte intended to cross: `SKILL.md`, references, modules, scripts, templates, fixtures, configs, manifests, assets/metadata, logs, and symlink targets. Reject unresolved symlinks, nested archives, or opaque blobs. For git pushes, scan commits and objects newly reachable from the target ref compared with what the remote already exposes.

## 2. Consequence Classes
- **Credentials & authority**: API keys, tokens, passwords, cookies, signed URLs, connection strings, live assignments.
- **Personal & private**: personal names/contacts, absolute host paths (e.g. `<HOME>/<user>/...`, `<VOLUME>/...`, `<DRIVE>:\<user_profile>\...`), private vault notes, raw conversations, embedded metadata.
- **Internal environment**: private IPs (RFC1918 or loopback literals), internal hosts/ports/VPS names/topology, private model route aliases, account/tenant/device/job IDs, rollout notes.
- **Unapproved payloads**: customer, third-party, or licensed files lacking publication rights.
- **Operational residue**: caches, locks, debug dumps, backups, temp evidence.

## 3. Scan, Transform & Re-Scan
- Run automated scanners (`python3 scripts/check.py --portable`, secret scanners such as `gitleaks --redact`) AND semantically review every match.
- Allowlist benign lookalikes (reserved examples, hashes, versions) per exact path + literal + reason — never exclude whole directories or file extensions.
- Prefer deleting unnecessary internal data. When examples are needed, substitute syntax-valid placeholders (`localhost`, `<HOME>`, `model/primary-a`), rebuild generated outputs from sanitized inputs, re-run syntax/unit checks, and re-scan the final crossing artifact.

## 4. Blocking Rules
- Plausibly live credentials, unresolved private payloads, missing publication rights, or unavailable required scanners -> **`BLOCKED`** for that transfer.
- A prompt saying "do not leak secrets" is guidance, never a security boundary; enforce in code, artifact allowlists, and automated scanners.
