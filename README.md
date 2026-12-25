# skill-loop

[中文文档](README.zh-CN.md)

Portable kernel for authoring, auditing, pruning, and evolving Agent Skills and agent instructions (`SKILL.md`, `AGENTS.md`, `SOUL.md`, automations, layered memory, and code repositories).

Repository: [https://github.com/Loveacup/skill-loop](https://github.com/Loveacup/skill-loop)

## Evolution from `skill-authoring`

`skill-loop` (`v2.2.0`) evolves from `Loveacup/skill-authoring` (`v6.3.2`) into a leaner, code-first, self-verifying dual-wing package with full Git history preserved. Obsolete prose-only guides and assets from `v6.3.2` were replaced by compact surface modules, a zero-dependency Python 3.9+ validation/evaluation engine, and a machine-readable causal failure graph ([graph.json](graph.json)).

## Dual-Wing Architecture

See [SKILL.md](SKILL.md) for the entrypoint specification.

- **Mode A — Build (立)**: Durability filter (`model-crutch` vs `compounding`), truncation-surviving discovery and co-located prohibitions, and attribution-backed experience evolution ([references/authoring-and-collection.md](references/authoring-and-collection.md), [references/experience-evolution.md](references/experience-evolution.md)).
- **Mode B — Prune & Harden (破)**: Failure-trace retro clustering (`engine/retro.py`), code-first net subtraction, execution-backed AutoResearch with anti-essay-illusion gates (`engine/runner.py`, `engine/autoresearch.py`), and causal failure graph coverage ([graph.json](graph.json), [engine/graph_loop.py](engine/graph_loop.py)).

### What's New in `v2.2.0`

- **Role & multi-agent collaboration contracts** ([modules/soul.md](modules/soul.md)): Host catalog-parser preamble format, explicit overrides for conflicting default coordinator prompts, deterministic instruction-to-mounted-skills parity checks, and bidirectional dispatch closure (`<=1` direct hop hub-and-spoke convergence).
- **Automation path, state & outbound alert contracts** ([modules/automation.md](modules/automation.md)): Executable local script/precheck verification, pure managed `skills/` trees (no ad-hoc scripts or mutable `state/` inside managed directories), and mandatory outbound alert/ticket exits for fresh-session recurring automations.
- **Memory tenant & archive contracts** ([modules/memory.md](modules/memory.md)): Zero resident single-subject memory bindings on shared multi-tenant hubs, plus explicit L2 orphan exemptions for cold-backup snapshots and chronological `journal/` logs.
- **Expanded causal graph & tests** ([graph.json](graph.json), [engine/test_engine.py](engine/test_engine.py)): Schema `2.2` adds `rc:cross_layer_contract_drift` and `rc:one_way_dispatch_and_host_parser_blindness` paired with dedicated guards and verified 5/5 root-cause coverage.

## Quick Verification (Zero-Dependency Python 3.9+)

```sh
python3 scripts/check.py --portable --standalone
python3 -m unittest discover -s engine -p 'test_*.py'
python3 engine/graph_loop.py validate graph.json
python3 engine/graph_loop.py coverage graph.json
```

## Surface Modules & References

- **Surface modules**: [soul](modules/soul.md) · [automation](modules/automation.md) · [memory](modules/memory.md) · [skill](modules/skill.md) · [repo](modules/repo.md)
- **Playbooks**: [authoring-and-collection](references/authoring-and-collection.md) · [experience-evolution](references/experience-evolution.md) · [methodology-loop](references/methodology-loop.md) · [privacy-and-boundaries](references/privacy-and-boundaries.md) · [lifecycle-import-release](references/lifecycle-import-release.md) · [local-skillhub](references/local-skillhub.md)
- **Validation & engine**: [scripts/check.py](scripts/check.py) · [engine/graph_loop.py](engine/graph_loop.py) · [engine/test_engine.py](engine/test_engine.py)

## Security & Trust Boundaries

- **Zero network calls by default**: All validation, graph checks, and offline unit tests run locally using the Python 3.9+ standard library only.
- **No installer or background daemon**: This repository is a static skill and CLI toolkit; it does not install hooks, modify host configs, or run resident services.
- **Named-action gate (`push_policy=never`)**: Authoring, auditing, or reviewing never authorizes `git push`, deployment, repointing, or retirement.
- **Portable privacy boundary**: Run `scripts/check.py --portable --standalone` before sharing to block host paths, email addresses, and private IPs; see [references/privacy-and-boundaries.md](references/privacy-and-boundaries.md).
- **License**: Released under the MIT License — see [LICENSE](LICENSE).
