#!/usr/bin/env python3
"""NDJSON transcript parser, tool file-open auditor, and blinding sanitizer."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex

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


SHELL_TOOL_NAMES = frozenset({"bash", "sh", "shell", "exec"})
SAFE_DEV_PATHS = frozenset({"/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr", "/dev/tty"})
URL_PREFIX_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://")
REDIR_PATH_RE = re.compile(r"(?:>>?|<)\s*([^\s;&|<>'\"]+|'[^']*'|\"[^\"]*\")")


def _classify_path(raw_path: str, sandbox_root: Path | None) -> tuple[str, bool]:
    """Return (normalized_path, is_out_of_sandbox)."""
    if not raw_path:
        return "", False
    candidate = raw_path.strip()
    if not candidate:
        return "", False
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


def _extract_shell_path_candidates(command: str) -> list[str]:
    """Extract path-like tokens (including redirections) from shell command strings."""
    if not command:
        return []
    raw_tokens: list[str] = []
    try:
        raw_tokens.extend(shlex.split(command, posix=True))
    except ValueError:
        raw_tokens.extend(command.split())
    for m in REDIR_PATH_RE.findall(command):
        raw_tokens.append(m.strip("'\""))

    candidates: list[str] = []
    for tok in raw_tokens:
        cleaned = tok.strip("`'\"(),;")
        if not cleaned:
            continue
        # Handle glued redirections such as </etc/passwd or >/tmp/out.
        cleaned = re.sub(r"^(?:\d*>>?|\d*<)", "", cleaned)
        if cleaned.startswith("--") and "=" in cleaned:
            cleaned = cleaned.split("=", 1)[1].strip("'\"")
        elif "=" in cleaned and not cleaned.startswith(("/", "~", ".")):
            rhs = cleaned.split("=", 1)[1].strip("'\"")
            if rhs.startswith(("/", "~", "../")):
                cleaned = rhs
        if not cleaned or URL_PREFIX_RE.match(cleaned) or cleaned in SAFE_DEV_PATHS:
            continue
        if cleaned == "~" or cleaned.startswith(("/", "~/", "../")) or re.match(r"^~[A-Za-z0-9._-]+(?:/|$)", cleaned) or "/../" in cleaned:
            candidates.append(cleaned)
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
            }
            tool_calls_by_id[cid] = entry
            tool_call_order.append(cid)

            if tname == "read":
                raw_p = args.get("path") or args.get("file_path") or ""
                norm, escaped = _classify_path(str(raw_p), sandbox_root)
                if norm:
                    opened_files.add(norm)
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
        elif ev_type == "tool_execution_end":
            cid = str(ev.get("toolCallId") or "")
            is_err = bool(ev.get("isError"))
            if cid in tool_calls_by_id:
                tool_calls_by_id[cid]["isError"] = is_err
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

    return {
        "final_text": final_text,
        "assistant_turns": assistant_turns,
        "usage": usage,
        "tool_calls": tool_calls,
        "opened_files": sorted(opened_files),
        "out_of_sandbox_files": sorted(out_of_sandbox_files),
        "out_of_sandbox_count": len(out_of_sandbox_files),
        "search_targets": search_targets,
        "error_signals": sorted(set(error_signals)),
    }


def audit_file_usage(
    all_doc_files: list[str],
    opened_files: list[str],
    injected_in_prompt: list[str] | None = None,
) -> dict:
    all_set = {f.replace("\\", "/").lstrip("./") for f in all_doc_files if f}
    opened_set = {f.replace("\\", "/").lstrip("./") for f in opened_files if f}
    injected_set = {f.replace("\\", "/").lstrip("./") for f in (injected_in_prompt or []) if f}

    opened_via_tools = sorted(opened_set & all_set) if all_set else sorted(opened_set)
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
        "opened_via_tools": opened_via_tools,
        "never_opened": never_opened,
        "injected_in_prompt": sorted(injected_set),
        "leak_warnings": leak_warnings,
    }


def strip_blinded_text(text: str) -> str:
    cleaned = COND_RE.sub("[CANDIDATE]", text)
    cleaned = BRANCH_RE.sub("[BRANCH_STRIPPED]", cleaned)
    cleaned = SHA_RE.sub("[SHA_STRIPPED]", cleaned)
    return cleaned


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
