#!/usr/bin/env python3
"""Self-contained zero-dependency contract validator for skill-loop packages.

Works on any machine with Python 3.9+ stdlib (no host linter required). When a local
orca-skill-lint.py is also present, runs it as an additional cross-check unless
--standalone is specified.
"""
from __future__ import annotations

import argparse
from collections import deque
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))

import graph_loop  # noqa: E402

SKIP_PARTS = frozenset({".git", "__pycache__", "node_modules", ".pytest_cache"})
ORPHAN_DIRS = frozenset({"references", "modules"})
PRIVATE_PATH_RE = re.compile(r"(?:/Users/[A-Za-z0-9._-]+/|/Volumes/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/|[A-Za-z]:\\Users\\)")
PRIVATE_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
RFC1918_IP_RE = re.compile(
    r"(?<![\d.])(?:(?:10|127)\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|169\.254)\.\d{1,3}\.\d{1,3}(?![\d.])"
)


def _strip_fences(text: str) -> str:
    out: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        m = re.match(r"^\s*(`{3,}|~{3,})", line)
        if m:
            tok = m.group(1)
            if fence is None:
                fence = tok
            elif tok[0] == fence[0] and len(tok) >= len(fence):
                fence = None
            continue
        if fence is None:
            out.append(line)
    return "\n".join(out)


def _extract_links(text: str) -> list[str]:
    prose = re.sub(r"`[^`\n]*`", "", _strip_fences(text))
    return [m.group(1).strip() for m in re.finditer(r"!?\[[^\]\n]*\]\(([^)\n]+)\)", prose)]


def _parse_frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        return {}
    meta: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line and not line[0].isspace():
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip("'\"")
    return meta


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def validate_package(
    target: Path,
    *,
    portable: bool = False,
    max_skill_bytes: int = 12288,
    max_desc_bytes: int = 400,
) -> list[str]:
    target = Path(target).resolve()
    errors: list[str] = []
    skill_md = target / "SKILL.md"
    if skill_md.is_symlink():
        try:
            resolved_skill = skill_md.resolve(strict=True)
        except (OSError, RuntimeError):
            return ["broken symlink: SKILL.md"]
        if not _is_within(resolved_skill, target):
            return ["symlink escapes skill root: SKILL.md"]
    if not skill_md.is_file():
        return [f"missing SKILL.md under {target}"]

    raw = skill_md.read_bytes()
    txt = raw.decode("utf-8", errors="replace")
    meta = _parse_frontmatter(txt)
    if not meta.get("name"):
        errors.append("SKILL.md missing frontmatter 'name'")
    desc = meta.get("description", "")
    if not desc:
        errors.append("SKILL.md missing frontmatter 'description'")
    if len(raw) > max_skill_bytes:
        errors.append(f"SKILL.md {len(raw)}B > {max_skill_bytes}B")
    if len(desc.encode("utf-8")) > max_desc_bytes:
        errors.append(f"description {len(desc.encode('utf-8'))}B > {max_desc_bytes}B")

    # Full-tree symlink check before link BFS, orphan, graph, and privacy scans
    bad_symlinks: set[Path] = set()
    for p in sorted(target.rglob("*")):
        rel = p.relative_to(target)
        if any(part in SKIP_PARTS for part in rel.parts):
            continue
        if p.is_symlink():
            try:
                resolved_sym = p.resolve(strict=True)
            except (OSError, RuntimeError):
                errors.append(f"broken symlink: {rel.as_posix()}")
                bad_symlinks.add(p)
                continue
            if not _is_within(resolved_sym, target):
                errors.append(f"symlink escapes skill root: {rel.as_posix()}")
                bad_symlinks.add(p)
                continue

    # BFS reachability & link check
    visited: set[Path] = {skill_md.resolve()}
    queue: deque[Path] = deque([skill_md.resolve()])
    while queue:
        cur = queue.popleft()
        cur_rel = cur.relative_to(target).as_posix()
        cur_txt = cur.read_text(encoding="utf-8", errors="replace")
        for dest in _extract_links(cur_txt):
            if dest.startswith(("http://", "https://", "mailto:", "#")):
                continue
            rel_part = unquote(dest.split("#", 1)[0])
            if not rel_part:
                continue
            try:
                nxt = (cur.parent / rel_part).resolve()
            except (OSError, RuntimeError):
                errors.append(f"broken link in {cur_rel}: {dest}")
                continue
            if not _is_within(nxt, target):
                errors.append(f"link escapes skill root in {cur_rel}: {dest}")
                continue
            if not nxt.exists():
                errors.append(f"broken link in {cur_rel}: {dest}")
                continue
            if nxt.suffix.lower() == ".md" and nxt.is_file() and nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)

    for p in sorted(target.rglob("*.md")):
        rel = p.relative_to(target)
        if any(part in SKIP_PARTS for part in rel.parts) or p in bad_symlinks or not p.is_file():
            continue
        if rel.parts[0] in ORPHAN_DIRS and p.resolve() not in visited:
            errors.append(f"unreferenced orphan doc: {rel.as_posix()}")

    # Validate causal graph if present
    graph_file = target / "graph.json"
    if graph_file not in bad_symlinks and graph_file.is_file() and _is_within(graph_file.resolve(), target):
        g = graph_loop.load_graph(graph_file)
        for g_err in graph_loop.validate_graph(g):
            errors.append(f"graph.json: {g_err}")

    # Portable privacy check across ALL non-binary files
    if portable:
        for p in sorted(target.rglob("*")):
            rel = p.relative_to(target)
            if any(part in SKIP_PARTS for part in rel.parts) or p in bad_symlinks or not p.is_file():
                continue
            if not _is_within(p.resolve(), target):
                continue
            raw_bytes = p.read_bytes()
            if b"\x00" in raw_bytes[:8192]:
                continue
            content = raw_bytes.decode("utf-8", errors="replace")
            if PRIVATE_PATH_RE.search(content):
                errors.append(f"portable leak (host_path) in {rel.as_posix()}")
            if PRIVATE_EMAIL_RE.search(content):
                errors.append(f"portable leak (email) in {rel.as_posix()}")
            if RFC1918_IP_RE.search(content):
                errors.append(f"portable leak (private_ip) in {rel.as_posix()}")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(ROOT), help="Skill root directory to validate")
    parser.add_argument("--portable", action="store_true", help="Enable portable privacy/tenant leak scan")
    parser.add_argument("--standalone", action="store_true", help="Skip optional host linter cross-check")
    parser.add_argument("--max-skill-bytes", type=int, default=12288)
    parser.add_argument("--max-desc-bytes", type=int, default=400)
    args = parser.parse_args(argv)

    target = Path(args.root).resolve()
    errs = validate_package(
        target,
        portable=args.portable,
        max_skill_bytes=args.max_skill_bytes,
        max_desc_bytes=args.max_desc_bytes,
    )
    if errs:
        print(f"FAIL ({len(errs)} issue(s)):")
        for e in errs:
            print(f"  - {e}")
        return 2

    host_linter = Path.home() / ".local/bin/orca-skill-lint.py"
    if not args.standalone and host_linter.is_file():
        cmd = [
            sys.executable,
            str(host_linter),
            "--catalog",
            str(target.parent),
            "--skills",
            target.name,
            "--max-skill-bytes",
            str(args.max_skill_bytes),
            "--max-desc-bytes",
            str(args.max_desc_bytes),
            "--summary",
        ]
        if args.portable:
            cmd.extend(["--portable-skills", target.name])
        rc = subprocess.run(cmd, check=False).returncode
        if rc != 0:
            return rc

    print(f"PASS: {target.name} (portable={args.portable})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
