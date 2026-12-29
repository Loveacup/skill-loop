# Module: `skill` (Agent Skills Catalog & Governance)

Applies to reusable Agent Skill packages (`SKILL.md`, `references/`, `modules/`, `scripts/`, `engine/`).

## 1. Static Contract Checks (Zero-Token)
Every skill package must pass deterministic checks before review or release:
1. **Frontmatter & budgets**: Valid `name` and concise `description` (`<=400 B`), lean `SKILL.md` entrypoint (`<=12 KB`, target `2–4 KB` for routine skills).
2. **Link & anchor integrity**: All relative Markdown links and heading anchors resolve (fenced-code aware).
3. **Zero orphan docs**: Every Markdown file under `references/`, `modules/`, or `adapters/` is reachable via BFS from `SKILL.md`.
4. **Symlink hygiene**: Zero broken symlinks or symlinks escaping the skill root.
5. **Portable privacy scan (all non-binary files)**: Skills marked portable or public-facing must have 0 host paths, 0 emails, 0 private/RFC1918 IPs, and 0 private tenant/user markers across EVERY non-binary file (`b"\x00"` absent from the first 8 KB) — never rely on a narrow extension allowlist that skips `.txt`, `.csv`, `.toml`, or extensionless files.
6. **Code-backing & CLI flag-variant audit**: Prefer `code_and_tests` over `prose_only` wherever a rule is mechanically enforceable, and match both space-separated (`--to bot:`) and equals-form (`--to=bot:`) flag syntax in static routing lints.

## 2. Execution-Backed Ablation & Multi-Surface `opened` Audits
- Apply the **eligibility gate**: skip LLM ablations for routine `<8 KB` skills or trivial fixes; run execution-backed A/B/C ablations ONLY for heavy (`>=8 KB`) or high-impact skills using real tool sandboxes.
- **Audit `opened` vs `never_opened` across ALL target surfaces**: A reference file unopened on Surface A may be opened 3/3 on Surface B. Test every intended surface before pruning shared references.
- **Block sandbox escape**: Any trial reading files outside its isolated fixture (`out_of_sandbox_reads > 0`) invalidates promotion (`NO_ENTRY`) and taints discriminative power (`LEAK_TAINTED`).
- When moving prose out of `SKILL.md`, keep standard `[label](references/file.md)` links so progressive disclosure stays discoverable and verifiable.

## 3. Anti-Self-Attestation, Fixtures & Crutch Pruning (v2.4–v2.5)
- **No black-box/long-feedback self-attested mutations**: Reject empty `runs=[]` integer self-reports and unsigned `owner` bypasses; changes to live rules require explicit human approval with evidence-bound receipts.
- **Positive/negative FP/FN fixtures & single-source enums**: Every gate, regex, or enum change ships paired true-positive and true-negative regression fixtures (including honest-gap disclosure contexts), and all state enums live in one shared source constant.
- **Three-tier crutch pruning**: Route each crutch by tier — negative-benefit crutches are deleted, replay-provable crutches require an offline replay proof/test, and process crutches require `n=3` cross-family blind review before removal.
- **Mounted active scope vs catalog inventory**: `--mounted` audits only active, self-managed mounted skills and must report `0` hard violations; `--all-catalog` includes cold/frozen upstream skills and emits a frozen prompt rather than treating them as active failures. Never conflate mounted active compliance with catalog-wide inventory.
- **Same-Doc Supersession Sweep**: When a template, count, or rule is superseded, sweep the same document and all generated copies in the same round to clear old templates and recompute old counts. Ship the replacement with no stale template or stale count left in place.
