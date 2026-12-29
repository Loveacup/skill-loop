#!/usr/bin/env python3
"""NDJSON transcript parser, tool file-open auditor, and blinding sanitizer."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re

ERROR_PATTERNS = (
    re.compile(r"\bHTTP\s*(?:Error\s*)?(403|429)\b", re.IGNORECASE),
    re.compile(r"\bstatus(?:\s*code)?[\s:=]+(403|429)\b", re.IGNORECASE),
    re.compile(r"verify your account", re.IGNORECASE),
    re.compile(r"quota\s+exceeded|insufficient_quota|usage limit exceeded", re.IGNORECASE),
    re.compile(r"rate[\s_-]*limit", re.IGNORECASE),
    re.compile(r"\bunauthorized\b", re.IGNORECASE),
)

SHA_RE = re.compile(r"\b[0-9a-f]{7,40}\b")
COND_RE = re.compile(r"\b(?:Condition|Arm|Variant)\s+[ABC0-3]\b", re.IGNORECASE)
BRANCH_RE = re.compile(r"\b(?:branch|ref)[:=]\s*[A-Za-z0-9._/\-]+\b", re.IGNORECASE)

EVAL_BLINDING_TERMS = frozenset(
    {
        "eval",
        "evals",
        "evaluate",
        "evaluation",
        "evaluations",
        "test",
        "tests",
        "testing",
        "judge",
        "judging",
        "experiment",
        "experiments",
        "rubric",
        "rubrics",
        "score",
        "scoring",
        "compare",
        "comparison",
        "comparisons",
        "benchmark",
        "benchmarks",
        "candidate",
        "candidates",
        "arena",
        "ablation",
        "ablations",
        # Chinese evaluation / benchmark leakage terms (substring matched).
        "\u76f2\u8bc4",
        "\u6d88\u878d\u8bc4\u6d4b",
        "\u6d88\u878d\u5b9e\u9a8c",
        "\u5019\u9009\u65b9\u6848",
        "\u88c1\u5224\u6253\u5206",
        "\u8bc4\u5206\u6807\u51c6",
    }
)
# Exact English-looking words above are matched as whole tokens, except the
# inflections explicitly listed.  Keep "evaluate" out of leakage triggers so
# ordinary domain prose ("evaluate clarity") stays clean; "evaluation" and
# "evaluations" remain listed separately.
EVAL_BLINDING_TERMS = frozenset(t for t in EVAL_BLINDING_TERMS if t != "evaluate")
# Exact content digests of audited, real SKILL.md documents retained as
# trusted-document allowlist entries. Trust is content-addressed, never inferred
# from frontmatter or a "name/description" header, so a candidate document that
# merely mimics a SKILL.md header cannot exempt itself.
TRUSTED_DOCUMENT_SHA256 = frozenset(
    {
        "27ee1ee37b800af4aa19b58f9f21834c2991043076d33fdba5cc5a4b7bb1cc75",
        "18ba4161d39d8ba255f0114fc14d0a54bc8357956cb5c73f21b52a00fb1543fe",
        "3dcd877a9d8307408d8241e4bd870ead96877b630a644615c44771766d7c9ec5",
        "861bf455b1988290f41be9a5652337ce4f40e77e7206aed689c20c9260613279",
    }
)
_WORD_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
CONVENTIONAL_TEST_DIRS = frozenset({"tests", "test", "__tests__"})
TEST_FILE_RE = re.compile(
    r"^(?:test_.*|.*_test)\.(?:py|js|jsx|ts|tsx|mjs|cjs|rs|go|java|rb|sh|bash)$",
    re.IGNORECASE,
)
_TEST_TOKEN_RE = re.compile(r"(?i)(?:^|(?<=[_\-.]))tests?(?=$|[_\-.])")
_PROMPT_FILE_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])(?:[A-Za-z0-9_.-]+[/\\])*[A-Za-z0-9_.-]+"
    r"\.(?:md|txt|json|py|ya?ml|toml|id|rst|csv|tsv|sh|js|ts|html|css|sql)"
    r"(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])",
    re.IGNORECASE,
)


SHELL_TOOL_NAMES = frozenset({"bash", "sh", "shell", "exec"})
SAFE_DEV_PATHS = frozenset({"/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr", "/dev/tty"})
URL_PREFIX_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://")


def _classify_path(raw_path: str, sandbox_root: Path | None) -> tuple[str, bool]:
    """Return (normalized_path, is_out_of_sandbox)."""
    if not raw_path:
        return "", False
    candidate = raw_path.strip()
    if not candidate:
        return "", False
    if "$HOME" in candidate or "${HOME}" in candidate:
        return candidate.replace("\\", "/"), True
    expanded = os.path.expanduser(candidate)
    if sandbox_root is not None:
        if candidate.startswith("~") and expanded.startswith("~"):
            return candidate.replace("\\", "/"), True
        root_resolved = sandbox_root.resolve()
        p = Path(expanded)
        try:
            full = p.resolve() if p.is_absolute() else (root_resolved / p).resolve()
            rel = full.relative_to(root_resolved)
            return rel.as_posix(), False
        except (ValueError, OSError, RuntimeError):
            return candidate.replace("\\", "/"), True
    return os.path.normpath(expanded).replace("\\", "/"), False


_SHELL_EXEC_COMMANDS = frozenset({"bash", "sh", "dash", "zsh", "ksh"})
_PATTERN_COMMANDS = frozenset({"awk", "gawk", "mawk", "nawk", "sed", "grep", "egrep", "fgrep"})
_SHELL_REDIR_OPS = frozenset({"<", ">", ">>", "<<", "<>", ">&", "<&"})
_HOME_REF_RE = re.compile(r"\$(?:HOME|\{HOME\})(?=/|$)")


def _tokenize_shell(command: str) -> list[tuple[str, str]]:
    """Quote-aware shell token state machine returning ('word'|'op', value) pairs."""
    tokens: list[tuple[str, str]] = []
    buf: list[str] = []
    quote: str | None = None
    word_started = False
    i = 0
    n = len(command)

    def flush() -> None:
        nonlocal word_started
        if word_started:
            tokens.append(("word", "".join(buf)))
            buf.clear()
            word_started = False

    while i < n:
        ch = command[i]
        if quote == "'":
            if ch == "'":
                quote = None
            else:
                buf.append(ch)
            i += 1
            continue
        if quote == '"':
            if ch == '"':
                quote = None
            elif ch == "\\" and i + 1 < n:
                nxt = command[i + 1]
                if nxt in ('"', "\\", "$", "`", "\n"):
                    buf.append(nxt)
                else:
                    buf.append(ch)
                    buf.append(nxt)
                i += 1
            else:
                buf.append(ch)
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            word_started = True
            i += 1
            continue
        if ch == "\\":
            if i + 1 < n:
                buf.append(command[i + 1])
                word_started = True
                i += 2
            else:
                i += 1
            continue
        if ch == "\n":
            flush()
            tokens.append(("op", ";"))
            i += 1
            continue
        if ch.isspace():
            flush()
            i += 1
            continue
        if ch in ";&|()<>":
            flush()
            op = ch
            if i + 1 < n:
                pair = command[i : i + 2]
                if pair in ("&&", "||", ">>", "<<", "<>", ">&", "<&"):
                    op = pair
                    i += 1
            tokens.append(("op", op))
            i += 1
            continue
        buf.append(ch)
        word_started = True
        i += 1
    flush()
    return tokens


def _looks_like_path_token(token: str) -> bool:
    if not token or URL_PREFIX_RE.match(token) or token in SAFE_DEV_PATHS:
        return False
    if token == ".." or token.startswith(("/", "~/", "../")):
        return True
    if token in ("~", "$HOME", "${HOME}"):
        return True
    if _HOME_REF_RE.search(token):
        return True
    if re.match(r"^~[A-Za-z0-9._-]+(?:/|$)", token):
        return True
    if re.search(r"(?:^|/)\.\.(?:/|$)", token):
        return True
    return False


def _clean_shell_token(tok: str) -> str:
    cleaned = tok.strip("`'\"(),;")
    if not cleaned:
        return ""
    cleaned = re.sub(r"^(?:\d*>>?|\d*<)", "", cleaned)
    if cleaned.startswith("--") and "=" in cleaned:
        cleaned = cleaned.split("=", 1)[1].strip("'\"")
    elif "=" in cleaned and not cleaned.startswith(("/", "~", ".")):
        rhs = cleaned.split("=", 1)[1].strip("'\"")
        if _looks_like_path_token(rhs):
            cleaned = rhs
    return cleaned


def _append_path_candidate(out: list[str], tok: str) -> None:
    cleaned = _clean_shell_token(tok)
    if cleaned and _looks_like_path_token(cleaned):
        out.append(cleaned)


def _extract_pattern_command_candidates(cmd: str, args: list[str]) -> list[str]:
    """Audit file operands of grep/sed/awk while exempting non-path regex/script args."""
    out: list[str] = []
    end_opts = False
    script_or_pattern_seen = False
    i = 0

    def add(tok: str) -> None:
        _append_path_candidate(out, tok)

    if cmd in ("grep", "egrep", "fgrep"):
        value_opts = {
            "-m", "-A", "-B", "-C", "-d", "-D", "-e", "-f",
            "--regexp", "--file", "--include", "--exclude", "--exclude-dir",
            "--label", "--color", "--binary-files", "--devices", "--directories",
        }
        while i < len(args):
            a = args[i]
            if not end_opts and a == "--":
                end_opts = True
                i += 1
                continue
            if not end_opts and a.startswith("-") and a != "-":
                if a in ("-e", "--regexp"):
                    script_or_pattern_seen = True
                    i += 2
                    continue
                if a.startswith("--regexp="):
                    script_or_pattern_seen = True
                    i += 1
                    continue
                if a in ("-f", "--file"):
                    if i + 1 < len(args):
                        add(args[i + 1])
                    script_or_pattern_seen = True
                    i += 2
                    continue
                if a.startswith("--file="):
                    add(a.split("=", 1)[1])
                    script_or_pattern_seen = True
                    i += 1
                    continue
                if a in value_opts:
                    i += 2
                    continue
                i += 1
                continue
            if not script_or_pattern_seen:
                script_or_pattern_seen = True
                i += 1
                continue
            add(a)
            i += 1
        return out

    if cmd == "sed":
        value_opts = {"-e", "--expression", "-f", "--file", "-l"}
        while i < len(args):
            a = args[i]
            if not end_opts and a == "--":
                end_opts = True
                i += 1
                continue
            if not end_opts and a.startswith("-") and a != "-":
                if a in ("-e", "--expression"):
                    script_or_pattern_seen = True
                    i += 2
                    continue
                if a.startswith("--expression="):
                    script_or_pattern_seen = True
                    i += 1
                    continue
                if a in ("-f", "--file"):
                    if i + 1 < len(args):
                        add(args[i + 1])
                    script_or_pattern_seen = True
                    i += 2
                    continue
                if a.startswith("--file="):
                    add(a.split("=", 1)[1])
                    script_or_pattern_seen = True
                    i += 1
                    continue
                if a in value_opts:
                    i += 2
                    continue
                i += 1
                continue
            if not script_or_pattern_seen:
                script_or_pattern_seen = True
                i += 1
                continue
            add(a)
            i += 1
        return out

    # awk family
    while i < len(args):
        a = args[i]
        if not end_opts and a == "--":
            end_opts = True
            i += 1
            continue
        if not end_opts and a.startswith("-") and a != "-":
            if a in ("-f", "--file"):
                if i + 1 < len(args):
                    add(args[i + 1])
                script_or_pattern_seen = True
                i += 2
                continue
            if a.startswith("--file="):
                add(a.split("=", 1)[1])
                script_or_pattern_seen = True
                i += 1
                continue
            if a in ("-v", "--assign", "-F", "--field-separator"):
                i += 2
                continue
            if a.startswith(("--assign=", "--field-separator=")):
                i += 1
                continue
            i += 1
            continue
        if not script_or_pattern_seen:
            script_or_pattern_seen = True
            i += 1
            continue
        add(a)
        i += 1
    return out


_SHELL_READ_COMMANDS = frozenset({"cat", "head", "tail", "less", "more", "nl"})


def _extract_shell_read_paths(command: str) -> list[str]:
    """Extract file operands read by cat/head/tail/less/nl/sed (relative allowed)."""
    if not command:
        return []
    tokens = _tokenize_shell(command)
    commands: list[tuple[list[str], list[str]]] = []
    words: list[str] = []
    redirs: list[str] = []
    i = 0
    while i < len(tokens):
        kind, val = tokens[i]
        if kind == "word":
            words.append(val)
            i += 1
            continue
        if val in _SHELL_REDIR_OPS:
            if i + 1 < len(tokens) and tokens[i + 1][0] == "word":
                redirs.append(tokens[i + 1][1])
                i += 2
            else:
                i += 1
            continue
        if words or redirs:
            commands.append((words, redirs))
            words, redirs = [], []
        i += 1
    if words or redirs:
        commands.append((words, redirs))

    out: list[str] = []
    for raw_words, _ in commands:
        words = list(raw_words)
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words.pop(0)
        if not words:
            continue
        cmd = os.path.basename(words[0]).lower()
        args = words[1:]
        if cmd in _SHELL_EXEC_COMMANDS:
            for j, arg in enumerate(args):
                is_c_flag = arg == "-c" or (
                    arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:]
                )
                if is_c_flag and j + 1 < len(args):
                    out.extend(_extract_shell_read_paths(args[j + 1]))
                    break
            continue
        if cmd in _SHELL_READ_COMMANDS:
            end_opts = False
            j = 0
            while j < len(args):
                a = args[j]
                if not end_opts and a == "--":
                    end_opts = True
                    j += 1
                    continue
                if not end_opts and a.startswith("-") and a != "-":
                    # Options with a separate value for head/tail/nl.
                    if cmd in ("head", "tail") and a in ("-n", "-c") and j + 1 < len(args):
                        j += 2
                        continue
                    if cmd == "nl" and a in ("-b", "-d", "-f", "-h", "-i", "-l", "-n", "-s", "-v", "-w") and j + 1 < len(args):
                        j += 2
                        continue
                    j += 1
                    continue
                if a and a != "-" and not URL_PREFIX_RE.match(a):
                    out.append(a)
                j += 1
            continue
        if cmd == "sed":
            end_opts = False
            script_seen = False
            j = 0
            while j < len(args):
                a = args[j]
                if not end_opts and a == "--":
                    end_opts = True
                    j += 1
                    continue
                if not end_opts and a.startswith("-") and a != "-":
                    if a in ("-e", "--expression"):
                        script_seen = True
                        j += 2
                        continue
                    if a.startswith("--expression="):
                        script_seen = True
                        j += 1
                        continue
                    if a in ("-f", "--file"):
                        if j + 1 < len(args):
                            out.append(args[j + 1])
                        script_seen = True
                        j += 2
                        continue
                    if a.startswith("--file="):
                        out.append(a.split("=", 1)[1])
                        script_seen = True
                        j += 1
                        continue
                    j += 1
                    continue
                if not script_seen:
                    script_seen = True
                    j += 1
                    continue
                if a and a != "-" and not URL_PREFIX_RE.match(a):
                    out.append(a)
                j += 1
            continue
    return out


def _extract_shell_path_candidates(command: str) -> list[str]:
    """Extract path-like tokens from shell commands via a quote-aware token state machine."""
    if not command:
        return []
    tokens = _tokenize_shell(command)
    commands: list[tuple[list[str], list[str]]] = []
    words: list[str] = []
    redirs: list[str] = []
    i = 0
    while i < len(tokens):
        kind, val = tokens[i]
        if kind == "word":
            words.append(val)
            i += 1
            continue
        if val in _SHELL_REDIR_OPS:
            if i + 1 < len(tokens) and tokens[i + 1][0] == "word":
                redirs.append(tokens[i + 1][1])
                i += 2
            else:
                i += 1
            continue
        if words or redirs:
            commands.append((words, redirs))
            words, redirs = [], []
        i += 1
    if words or redirs:
        commands.append((words, redirs))

    candidates: list[str] = []
    for cmd_words, cmd_redirs in commands:
        for redir in cmd_redirs:
            _append_path_candidate(candidates, redir)
        if not cmd_words:
            continue
        cmd_idx = 0
        while cmd_idx < len(cmd_words):
            w = cmd_words[cmd_idx]
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w):
                _append_path_candidate(candidates, w)
                cmd_idx += 1
                continue
            break
        if cmd_idx >= len(cmd_words):
            continue
        cmd = os.path.basename(cmd_words[cmd_idx]).lower()
        args = cmd_words[cmd_idx + 1 :]

        if cmd in _SHELL_EXEC_COMMANDS:
            skip_idx: int | None = None
            for j, arg in enumerate(args):
                is_c_flag = arg == "-c" or (
                    arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:]
                )
                if is_c_flag and j + 1 < len(args):
                    candidates.extend(_extract_shell_path_candidates(args[j + 1]))
                    skip_idx = j + 1
                    break
            for j, arg in enumerate(args):
                if j == skip_idx:
                    continue
                _append_path_candidate(candidates, arg)
            continue

        if cmd in _PATTERN_COMMANDS:
            candidates.extend(_extract_pattern_command_candidates(cmd, args))
            continue

        for arg in args:
            _append_path_candidate(candidates, arg)
    return candidates


def _normalize_path(raw_path: str, sandbox_root: Path | None) -> str:
    norm, _ = _classify_path(raw_path, sandbox_root)
    return norm


def _extract_text_blocks(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            txt = block.get("text")
            if isinstance(txt, str):
                parts.append(txt)
    return "".join(parts)


def detect_error_signals(text: str) -> list[str]:
    hits: list[str] = []
    if not text:
        return hits
    for pat in ERROR_PATTERNS:
        m = pat.search(text)
        if m:
            hits.append(m.group(0))
    return hits


def _normalize_term_input(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple, set, frozenset)):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)]


def _prepare_allowed_domain_terms(allowed_domain_terms: object) -> tuple[set[str], set[str], set[str], list[str]]:
    allowed_tokens: set[str] = set()
    allowed_paths: set[str] = set()
    allowed_basenames: set[str] = set()
    raw_terms = _normalize_term_input(allowed_domain_terms)
    for raw in raw_terms:
        term = raw.strip().lower().replace("\\", "/")
        if not term:
            continue
        if re.fullmatch(r"[a-z0-9]+", term):
            allowed_tokens.add(term)
            continue
        cleaned = term.lstrip("./")
        allowed_paths.add(cleaned)
        if "/" not in cleaned:
            allowed_basenames.add(cleaned)
        else:
            allowed_basenames.add(cleaned.rsplit("/", 1)[-1])
    return allowed_tokens, allowed_paths, allowed_basenames, sorted(set(raw_terms))


def _mask_conventional_test_path(value: str) -> str:
    """Mask only conventional tests/ dirs and test_*.py filename markers.

    Other tokens in the same path (e.g. ``tests/ablation_evals.py``) remain
    visible so real eval/benchmark leakage is still caught.
    """
    parts = value.replace("\\", "/").split("/")
    kept: list[str] = []
    for part in parts:
        low = part.lower()
        if low in CONVENTIONAL_TEST_DIRS:
            continue
        if TEST_FILE_RE.match(part):
            kept.append(_TEST_TOKEN_RE.sub("", part))
        else:
            kept.append(part)
    return "/".join(kept)


def _document_digest(text: str) -> str:
    """Hash exact document text after normalizing CRLF/CR line endings."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _trusted_document_digests(value: object) -> set[str]:
    """Return exact SHA-256 digests for explicitly trusted document texts.

    Trust is caller-declared, never inferred from frontmatter or document
    shape: a candidate prompt that merely looks like a SKILL.md file must not
    exempt itself from blinding checks. Callers may pass full document texts
    (hashed exactly) or ``sha256:<64 hex>`` digests.
    """
    if value is None:
        return set()
    if isinstance(value, str):
        items: list[object] = [value]
    elif isinstance(value, dict):
        items = list(value.values())
    else:
        try:
            items = list(value)  # type: ignore[arg-type]
        except TypeError:
            items = [value]
    digests: set[str] = set()
    for item in items:
        if item is None:
            continue
        text = str(item)
        match = re.fullmatch(r"sha256:([0-9a-fA-F]{64})", text.strip())
        if match:
            digests.add(match.group(1).lower())
        elif text:
            digests.add(_document_digest(text))
    return digests


def _scan_blinding_text(
    value: object,
    *,
    field: str,
    forbidden: frozenset[str],
    allowed_tokens: set[str],
    allowed_paths: set[str],
    allowed_basenames: set[str],
    allow_path_exemption: bool,
    violations: list[dict],
    mask_conventional_tests: bool = False,
) -> None:
    text = str(value or "")
    if not text.strip():
        return
    normalized = text.strip().replace("\\", "/")
    if allow_path_exemption:
        key = normalized.lstrip("./").lower()
        # Exact path allowance only. A basename may exempt a standalone
        # filename field, but never a different path with the same basename.
        if key in allowed_paths:
            return
        if field == "filename" and "/" not in key and key in allowed_basenames:
            return
    scan_text = (
        _mask_conventional_test_path(normalized)
        if mask_conventional_tests
        else normalized
    )
    if not scan_text.strip():
        return
    seen_terms: set[str] = set()
    for match in _WORD_TOKEN_RE.finditer(scan_text):
        token = match.group(0).lower()
        if token in forbidden and token not in allowed_tokens and token not in seen_terms:
            seen_terms.add(token)
            violations.append({"field": field, "term": token, "value": text})
    for term in sorted(forbidden):
        if not any(ord(ch) > 127 for ch in term):
            continue
        if term in allowed_tokens or term in seen_terms:
            continue
        if term in scan_text:
            seen_terms.add(term)
            violations.append({"field": field, "term": term, "value": text})


def check_eval_blinding(
    workspace_paths: object = None,
    prompt: object = "",
    *,
    candidate_paths: object = None,
    paths: object = None,
    filenames: object = None,
    candidate_prompt: object = None,
    allowed_domain_terms: object = None,
    forbidden_terms: object = None,
    trusted_documents: object = None,
) -> dict:
    """Fail-closed word-boundary eval/benchmark leak audit for candidate workspaces/prompts.

    Terms are matched as whole alphanumeric tokens (snake_case/kebab-case/path separators
    split tokens), so 'latest'/'contest'/'testing' do not match 'test'/'eval'. Only exact
    terms listed in allowed_domain_terms are exempted; path-like allowlist entries exempt
    that exact path (or a standalone filename basename) and never skip a different path.
    Candidate prompts and appended tasks are scanned independently. A whole trusted
    document is skipped only when its exact SHA-256 matches trusted_documents or the
    built-in content-addressed allowlist; a frontmatter or SKILL.md-looking header
    never grants exemption.
    """
    if forbidden_terms is None:
        forbidden = EVAL_BLINDING_TERMS
    else:
        forbidden = frozenset(str(t).strip().lower() for t in _normalize_term_input(forbidden_terms) if str(t).strip())
    allowed_tokens, allowed_paths, allowed_basenames, allowed_raw = _prepare_allowed_domain_terms(allowed_domain_terms)

    path_values = _normalize_term_input(
        candidate_paths if candidate_paths is not None else (paths if paths is not None else workspace_paths)
    )
    filename_values = _normalize_term_input(filenames)
    trusted_digests = _trusted_document_digests(trusted_documents)
    trusted_digests.update(TRUSTED_DOCUMENT_SHA256)
    own_skill = Path(__file__).resolve().parent.parent / "SKILL.md"
    try:
        if own_skill.is_file():
            trusted_digests.add(_document_digest(own_skill.read_text(encoding="utf-8")))
    except OSError:
        pass
    prompt_values: list[str] = []
    skipped_trusted_docs = 0
    for item in (prompt, candidate_prompt):
        if isinstance(item, str):
            if item.strip():
                digest = _document_digest(item)
                if digest in trusted_digests:
                    skipped_trusted_docs += 1
                else:
                    prompt_values.append(item)
        elif item is not None:
            prompt_values.append(str(item))

    violations: list[dict] = []
    for value in path_values:
        _scan_blinding_text(
            value,
            field="path",
            forbidden=forbidden,
            allowed_tokens=allowed_tokens,
            allowed_paths=allowed_paths,
            allowed_basenames=allowed_basenames,
            allow_path_exemption=True,
            violations=violations,
            mask_conventional_tests=True,
        )
    for value in filename_values:
        _scan_blinding_text(
            value,
            field="filename",
            forbidden=forbidden,
            allowed_tokens=allowed_tokens,
            allowed_paths=allowed_paths,
            allowed_basenames=allowed_basenames,
            allow_path_exemption=True,
            violations=violations,
            mask_conventional_tests=True,
        )
    for value in prompt_values:
        _scan_blinding_text(
            value,
            field="prompt",
            forbidden=forbidden,
            allowed_tokens=allowed_tokens,
            allowed_paths=allowed_paths,
            allowed_basenames=allowed_basenames,
            allow_path_exemption=False,
            violations=violations,
        )

    hits = sorted({item["term"] for item in violations})
    return {
        "ok": not violations,
        "status": "OK" if not violations else "VIOLATION",
        "violations": violations,
        "hits": hits,
        "terms": sorted(forbidden),
        "allowed_domain_terms": sorted(set(allowed_raw)),
        "checked": {
            "paths": len(path_values),
            "filenames": len(filename_values),
            "prompts": len(prompt_values),
            "trusted_docs_skipped": skipped_trusted_docs,
            "own_skill_docs_skipped": skipped_trusted_docs,
        },
        "reason": (
            ""
            if not violations
            else "eval-blinding leak terms found: " + ", ".join(hits)
        ),
    }


def _extract_prompt_file_paths(text: str, sandbox_root: Path | None) -> set[str]:
    found: set[str] = set()
    if not text:
        return found
    cleaned = re.sub(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s)]+", " ", text)
    for match in _PROMPT_FILE_RE.finditer(cleaned):
        raw = match.group(0).strip("`'\"(),;<>")
        if not raw or raw in SAFE_DEV_PATHS:
            continue
        norm, _escaped = _classify_path(raw, sandbox_root)
        if norm:
            found.add(norm)
    return found


def parse_pi_transcript(stdout: str, sandbox_root: Path | None = None) -> dict:
    usage = {
        "input": 0,
        "output": 0,
        "cacheRead": 0,
        "cacheWrite": 0,
        "reasoning": 0,
        "totalTokens": 0,
    }
    tool_calls_by_id: dict[str, dict] = {}
    tool_call_order: list[str] = []
    opened_files: set[str] = set()
    out_of_sandbox_files: set[str] = set()
    search_targets: list[str] = []
    error_signals: list[str] = []
    assistant_texts: list[str] = []
    prompt_files: set[str] = set()
    assistant_turns = 0

    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue

        ev_type = ev.get("type")
        if ev_type in ("prompt", "user_message"):
            payload = ev.get("text")
            if not isinstance(payload, str):
                payload = _extract_text_blocks(ev.get("content"))
            if payload:
                prompt_files.update(_extract_prompt_file_paths(payload, sandbox_root))
        if ev_type == "message_end":
            msg = ev.get("message") or {}
            role = msg.get("role")
            if role == "assistant":
                assistant_turns += 1
                msg_usage = msg.get("usage") or {}
                if isinstance(msg_usage, dict):
                    for key in usage:
                        val = msg_usage.get(key)
                        if isinstance(val, (int, float)):
                            usage[key] += int(val)
                txt = _extract_text_blocks(msg.get("content"))
                if txt.strip():
                    assistant_texts.append(txt)
                stop_reason = str(msg.get("stopReason") or "")
                err_msg = str(msg.get("errorMessage") or "")
                if err_msg or stop_reason == "error":
                    error_signals.extend(detect_error_signals(f"{stop_reason} {err_msg}"))
            elif role in ("user", "system"):
                ptxt = _extract_text_blocks(msg.get("content"))
                if ptxt:
                    prompt_files.update(_extract_prompt_file_paths(ptxt, sandbox_root))
            elif role == "toolResult" and msg.get("isError"):
                err_txt = _extract_text_blocks(msg.get("content"))
                error_signals.extend(detect_error_signals(err_txt))
        elif ev_type == "tool_execution_start":
            cid = str(ev.get("toolCallId") or f"anon_{len(tool_call_order)}")
            tname = str(ev.get("toolName") or "")
            args = ev.get("args") if isinstance(ev.get("args"), dict) else {}
            entry = {
                "toolCallId": cid,
                "toolName": tname,
                "args": args,
                "isError": False,
                "ended": False,
            }
            tool_calls_by_id[cid] = entry
            tool_call_order.append(cid)

            if tname == "read":
                raw_p = args.get("path") or args.get("file_path") or ""
                norm, escaped = _classify_path(str(raw_p), sandbox_root)
                if norm:
                    entry["opened_path"] = norm
                    entry["opened_paths"] = [norm]
                    if escaped:
                        out_of_sandbox_files.add(norm)
            elif tname in ("grep", "find", "ls"):
                raw_path_arg = args.get("path")
                if raw_path_arg:
                    norm, escaped = _classify_path(str(raw_path_arg), sandbox_root)
                    if norm:
                        search_targets.append(f"{tname}:{norm}")
                        if escaped:
                            out_of_sandbox_files.add(norm)
                else:
                    pat = str(args.get("pattern") or "")
                    if pat:
                        search_targets.append(f"{tname}:{pat}")
            elif tname.lower() in SHELL_TOOL_NAMES:
                shell_cmd = str(args.get("command") or args.get("cmd") or "")
                for cand in _extract_shell_path_candidates(shell_cmd):
                    norm, escaped = _classify_path(cand, sandbox_root)
                    if norm:
                        search_targets.append(f"{tname}:{norm}")
                        if escaped:
                            out_of_sandbox_files.add(norm)
                shell_read_paths: list[str] = []
                for cand in _extract_shell_read_paths(shell_cmd):
                    norm, escaped = _classify_path(cand, sandbox_root)
                    if not norm:
                        continue
                    shell_read_paths.append(norm)
                    search_targets.append(f"{tname}:{norm}")
                    if escaped:
                        out_of_sandbox_files.add(norm)
                if shell_read_paths:
                    entry["opened_paths"] = sorted(set(shell_read_paths))
        elif ev_type == "tool_execution_end":
            cid = str(ev.get("toolCallId") or "")
            is_err = bool(ev.get("isError"))
            if cid in tool_calls_by_id:
                entry = tool_calls_by_id[cid]
                entry["isError"] = is_err
                entry["ended"] = True
                if not is_err:
                    for norm in entry.get("opened_paths") or []:
                        opened_files.add(norm)
            if is_err:
                result = ev.get("result") or {}
                txt = _extract_text_blocks(result.get("content")) if isinstance(result, dict) else str(result)
                error_signals.extend(detect_error_signals(txt))

    if usage["totalTokens"] == 0:
        usage["totalTokens"] = (
            usage["input"]
            + usage["output"]
            + usage["cacheRead"]
            + usage["cacheWrite"]
            + usage["reasoning"]
        )

    final_text = assistant_texts[-1] if assistant_texts else ""
    tool_calls = [tool_calls_by_id[cid] for cid in tool_call_order]
    opened_files = {
        norm
        for entry in tool_calls_by_id.values()
        if entry.get("ended") and not entry.get("isError")
        for norm in (entry.get("opened_paths") or [])
    }
    in_prompt_only = sorted(prompt_files - opened_files)

    return {
        "final_text": final_text,
        "assistant_turns": assistant_turns,
        "usage": usage,
        "tool_calls": tool_calls,
        "opened_files": sorted(opened_files),
        "prompt_files": sorted(prompt_files),
        "in_prompt_only": in_prompt_only,
        "out_of_sandbox_files": sorted(out_of_sandbox_files),
        "out_of_sandbox_count": len(out_of_sandbox_files),
        "search_targets": search_targets,
        "error_signals": sorted(set(error_signals)),
    }


def audit_file_usage(
    all_doc_files: list[str],
    opened_files: list[str],
    injected_in_prompt: list[str] | None = None,
    *,
    prompt_files: list[str] | None = None,
    prompt_text: str | None = None,
) -> dict:
    def _norm_paths(values: list[str] | None) -> set[str]:
        out: set[str] = set()
        for f in values or []:
            if not f:
                continue
            norm = str(f).replace("\\", "/")
            if norm.startswith("./"):
                norm = norm[2:]
            out.add(norm)
        return out

    all_set = _norm_paths(all_doc_files)
    opened_set = _norm_paths(opened_files)
    injected_set = _norm_paths(injected_in_prompt)
    mentioned_set = _norm_paths(prompt_files)
    if prompt_text:
        mentioned_set |= _extract_prompt_file_paths(prompt_text, None)
    prompt_set = injected_set | mentioned_set

    opened_via_tools = sorted(opened_set & all_set) if all_set else sorted(opened_set)
    in_prompt_only = sorted(prompt_set - opened_set)
    doc_in_prompt_only = sorted((prompt_set & all_set) - opened_set)
    never_opened = sorted(all_set - opened_set)
    leak_warnings: list[str] = []
    for doc in sorted(injected_set):
        if doc in all_set:
            leak_warnings.append(
                f"LEAK_PROMPT_INJECTION: '{doc}' was injected into system prompt, bypassing tool discovery"
            )
        else:
            leak_warnings.append(
                f"LEAK_PROMPT_INJECTION: '{doc}' was injected directly into system prompt"
            )

    return {
        "total_docs": len(all_set),
        "opened": opened_via_tools,
        "opened_via_tools": opened_via_tools,
        "never_opened": never_opened,
        "injected_in_prompt": sorted(injected_set),
        "prompt_mentioned": sorted(mentioned_set),
        "in_prompt_only": in_prompt_only,
        "doc_in_prompt_only": doc_in_prompt_only,
        "opened_and_in_prompt": sorted(opened_set & prompt_set),
        "leak_warnings": leak_warnings,
    }


def strip_blinded_text(text: str) -> str:
    cleaned = COND_RE.sub("[CANDIDATE]", text)
    cleaned = BRANCH_RE.sub("[BRANCH_STRIPPED]", cleaned)
    cleaned = SHA_RE.sub("[SHA_STRIPPED]", cleaned)
    return cleaned


def collect_visible_workspace_paths(root_dir: Path) -> list[str]:
    """Return every delivered file AND directory path, including empty and dotted dirs."""
    root = Path(root_dir)
    out: list[str] = []
    if not root.is_dir():
        return out
    for p in sorted(root.rglob("*")):
        out.append(p.relative_to(root).as_posix())
    return out


def emit_workspace_manifest(
    root_dir: Path,
    suffixes: frozenset[str] | None = None,
) -> dict:
    """Emit deterministic file path/byte/line manifest so LLMs never hand-count UTF-8 bytes."""
    files: list[dict] = []
    lines_out: list[str] = []
    for p in sorted(root_dir.rglob("*")):
        if not p.is_file():
            continue
        if suffixes is not None and p.suffix.lower() not in suffixes:
            continue
        rel = p.relative_to(root_dir).as_posix()
        raw = p.read_bytes()
        nbytes = len(raw)
        nlines = len(raw.splitlines())
        files.append({"path": rel, "bytes": nbytes, "lines": nlines})
        lines_out.append(f"  {rel}: {nbytes} bytes ({nlines} lines)")
    return {"files": files, "text": "\n".join(lines_out)}
