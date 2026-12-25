# Module: `skill` (Agent Skills Catalog & Governance)

Applies to reusable Agent Skill packages (`SKILL.md`, `references/`, `modules/`, `scripts/`, `engine/`).

## 1. Static Contract Checks (Zero-Token)
Every skill package must pass deterministic checks before review or release:
1. **Frontmatter & budgets**: Valid `name` and concise `description` (`<=400 B`), lean `SKILL.md` entrypoint (`<=12 KB`, target `2–4 KB` for routine skills).
2. **Link & anchor integrity**: All relative Markdown links and heading anchors resolve (fenced-code aware).
3. **Zero orphan docs**: Every Markdown file under `references/`, `modules/`, or `adapters/` is reachable via BFS from `SKILL.md`.
4. **Symlink hygiene**: Zero broken symlinks or symlinks escaping the skill root.
5. **Portable privacy scan**: Skills marked portable or public-facing have 0 host paths, 0 emails, 0 private/RFC1918 IPs, and 0 private tenant/user markers across ALL files (docs, code, JSON, fixtures).
6. **Code-backing audit**: Prefer `code_and_tests` over `prose_only` wherever a rule is mechanically enforceable.

## 2. Execution-Backed Ablation & Multi-Surface `opened` Audits
- Apply the **eligibility gate**: skip LLM ablations for routine `<8 KB` skills or trivial fixes; run execution-backed A/B/C ablations ONLY for heavy (`>=8 KB`) or high-impact skills using real tool sandboxes.
- **Audit `opened` vs `never_opened` across ALL target surfaces**: A reference file unopened on Surface A may be opened 3/3 on Surface B. Test every intended surface before pruning shared references.
- **Block sandbox escape**: Any trial reading files outside its isolated fixture (`out_of_sandbox_reads > 0`) invalidates promotion (`NO_ENTRY`) and taints discriminative power (`LEAK_TAINTED`).
- When moving prose out of `SKILL.md`, keep standard `[label](references/file.md)` links so progressive disclosure stays discoverable and verifiable.
