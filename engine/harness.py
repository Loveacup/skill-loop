#!/usr/bin/env python3
"""Isolated agent trial runner supporting tool sandbox mode and blinded QA judging.

100% portable: allowed models, optional runtime extension path, and per-model flags are
loaded from arguments, env vars, or <HOME>/.config/skill-loop/config.json.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import shutil
import stat
import statistics
import subprocess
import tempfile
import time

import autoresearch
from decision_judge import AuthorizedModelError, load_local_config
from transcript_audit import audit_file_usage, detect_error_signals, parse_pi_transcript

DEFAULT_ALLOWED_MODELS: frozenset[str] = frozenset(
    {
        "model/primary-a",
        "model/cross-b",
        "model/local-c",
    }
)

DOC_SUFFIXES = frozenset({".md", ".txt", ".json", ".py", ".yaml", ".yml", ".toml"})


def _normalize_suffixes(raw: object) -> set[str]:
    out: set[str] = set()
    if isinstance(raw, str):
        items = [x.strip() for x in raw.split(",")]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        items = [str(x).strip() for x in raw]
    else:
        return out
    for item in items:
        if not item:
            continue
        out.add(item if item.startswith(".") else f".{item}")
    return {s.lower() for s in out}


def get_doc_suffixes(
    config_path: Path | None = None,
    extra_suffixes: object = None,
) -> frozenset[str]:
    """Return default DOC_SUFFIXES extended by config.json, env, and explicit argument."""
    suffixes = set(DOC_SUFFIXES)
    cfg = load_local_config(config_path)
    suffixes |= _normalize_suffixes(cfg.get("doc_suffixes"))
    suffixes |= _normalize_suffixes(os.environ.get("SKILL_LOOP_DOC_SUFFIXES"))
    suffixes |= _normalize_suffixes(extra_suffixes)
    return frozenset(suffixes)


def get_allowed_models(config_path: Path | None = None) -> frozenset[str]:
    env_raw = os.environ.get("SKILL_LOOP_ALLOWED_MODELS")
    if env_raw:
        return frozenset(x.strip() for x in env_raw.split(",") if x.strip())
    cfg = load_local_config(config_path)
    if isinstance(cfg.get("allowed_models"), list) and cfg["allowed_models"]:
        return frozenset(str(x) for x in cfg["allowed_models"])
    return DEFAULT_ALLOWED_MODELS


def _get_thinking_low_models(config_path: Path | None = None) -> frozenset[str]:
    env_raw = os.environ.get("SKILL_LOOP_THINKING_LOW_MODELS")
    if env_raw:
        return frozenset(x.strip() for x in env_raw.split(",") if x.strip())
    cfg = load_local_config(config_path)
    if isinstance(cfg.get("thinking_low_models"), list):
        return frozenset(str(x) for x in cfg["thinking_low_models"])
    return frozenset()


def _get_pi_extension(config_path: Path | None = None) -> str | None:
    env_ext = os.environ.get("SKILL_LOOP_PI_EXTENSION", "").strip()
    if env_ext:
        return env_ext
    cfg = load_local_config(config_path)
    cfg_ext = str(cfg.get("pi_extension") or "").strip()
    if cfg_ext:
        return str(Path(cfg_ext).expanduser())
    return None


def _build_pi_cmd(
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    mode: str,
    tools: str,
    allowed_models: frozenset[str] | None = None,
    thinking_low_models: frozenset[str] | None = None,
    pi_extension: str | None = None,
) -> list[str]:
    allow = allowed_models if allowed_models is not None else get_allowed_models()
    if model not in allow:
        raise AuthorizedModelError(
            f"model '{model}' is not in authorized allowlist: {sorted(allow)}"
        )
    cmd = [
        "pi",
        "-p",
        "--mode",
        "json",
        "--no-session",
        "--no-extensions",
        "--no-skills",
        "--no-prompt-templates",
        "--no-themes",
        "--no-context-files",
        "--no-mcp",
    ]
    ext = pi_extension if pi_extension is not None else _get_pi_extension()
    if ext:
        cmd.extend(["-e", ext])
    cmd.extend(["--model", model])
    low_set = thinking_low_models if thinking_low_models is not None else _get_thinking_low_models()
    if model in low_set:
        cmd.extend(["--thinking", "low"])
    if mode == "qa":
        cmd.append("--no-tools")
    elif mode == "sandbox":
        cmd.extend(["--tools", tools])
    else:
        raise ValueError(f"unsupported mode: {mode}")
    cmd.extend(["--system-prompt", system_prompt, user_prompt])
    return cmd



def validate_fixture_tree(fixture_dir: Path | None) -> list[tuple[str, str]]:
    """Fail-closed static validation of an untrusted fixture tree.

    Rejects the root itself and every descendant symlink (dangling, internal,
    or escaping) before resolving it, verifies every resolved entry stays under
    the resolved root, and turns traversal errors into hard rejections. Returns
    sorted ``(relative_path, name)`` pairs for every delivered directory/file.
    """
    if fixture_dir is None:
        return []
    raw_root = Path(fixture_dir)
    try:
        # The root link check must happen before any resolve(), otherwise a
        # root symlink silently collapses into its target and loses the link.
        if os.path.islink(raw_root):
            raise ValueError(f"fixture root symlink rejected: {raw_root}")
        root_stat = os.lstat(raw_root)
    except ValueError:
        raise
    except OSError as exc:
        raise ValueError(
            f"fixture root missing or unreadable: {raw_root}: {exc}"
        ) from exc
    if not stat.S_ISDIR(root_stat.st_mode):
        raise ValueError(f"fixture root is not a directory: {raw_root}")
    try:
        root_resolved = raw_root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"fixture root resolution failed: {raw_root}: {exc}") from exc

    entries: list[tuple[str, str]] = []

    def _raise_walk_error(exc: OSError) -> None:
        raise exc

    try:
        for dirpath, dirnames, filenames in os.walk(
            raw_root,
            topdown=True,
            followlinks=False,
            onerror=_raise_walk_error,
        ):
            for name in list(dirnames) + list(filenames):
                full = Path(dirpath) / name
                # Check the link entry before resolve so dangling, internal,
                # and external symlinks are never collapsed into a safe path.
                if os.path.islink(full):
                    rel = full.relative_to(raw_root).as_posix()
                    raise ValueError(f"fixture symlink rejected: {rel}")
                try:
                    resolved = full.resolve(strict=True)
                except (OSError, RuntimeError) as exc:
                    rel = full.relative_to(raw_root).as_posix()
                    raise ValueError(
                        f"fixture entry resolution failed: {rel}: {exc}"
                    ) from exc
                try:
                    resolved.relative_to(root_resolved)
                except ValueError as exc:
                    rel = full.relative_to(raw_root).as_posix()
                    raise ValueError(f"fixture entry escapes root: {rel}") from exc
                entries.append((full.relative_to(raw_root).as_posix(), name))
    except ValueError:
        raise
    except OSError as exc:
        raise ValueError(f"fixture traversal failed: {raw_root}: {exc}") from exc
    entries.sort()
    return entries


def _collect_doc_files(root: Path, suffixes: frozenset[str] | None = None) -> list[str]:
    active_suffixes = suffixes if suffixes is not None else get_doc_suffixes()
    files: list[str] = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix.lower() in active_suffixes:
            files.append(p.relative_to(root).as_posix())
    return files


def run_pi_trial(
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    mode: str = "sandbox",
    fixture_dir: Path | None = None,
    injected_in_prompt: list[str] | None = None,
    tools: str = "read,ls,find,grep",
    timeout: int = 120,
    allowed_models: frozenset[str] | None = None,
    thinking_low_models: frozenset[str] | None = None,
    pi_extension: str | None = None,
    doc_suffixes: object = None,
    subprocess_runner=subprocess.run,
) -> dict:
    if mode == "sandbox" and fixture_dir is None:
        raise ValueError("fixture_dir is required in sandbox mode")
    if mode == "sandbox":
        # Validate before building/copying/launching: a static symlink or
        # escaping entry must reject with zero external bytes and zero calls.
        validate_fixture_tree(fixture_dir)
    cmd = _build_pi_cmd(
        model=model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        mode=mode,
        tools=tools,
        allowed_models=allowed_models,
        thinking_low_models=thinking_low_models,
        pi_extension=pi_extension,
    )

    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="skill-loop-run-") as td:
        sandbox_root = Path(td)
        all_doc_files: list[str] = []
        if mode == "sandbox" and fixture_dir is not None:
            shutil.copytree(fixture_dir, sandbox_root, dirs_exist_ok=True)
            all_doc_files = _collect_doc_files(
                sandbox_root, get_doc_suffixes(extra_suffixes=doc_suffixes)
            )

        proc = subprocess_runner(
            cmd,
            cwd=str(sandbox_root),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        elapsed_s = round(time.monotonic() - t0, 2)

        parsed = parse_pi_transcript(proc.stdout or "", sandbox_root=sandbox_root)
        stderr_signals = detect_error_signals(proc.stderr or "")
        all_err_signals = sorted(set(parsed["error_signals"]) | set(stderr_signals))
        if all_err_signals:
            raise AuthorizedModelError(
                f"fail-closed error signal from {model}: {all_err_signals}"
            )
        if proc.returncode != 0:
            raise RuntimeError(
                f"pi exited {proc.returncode} for {model}: {(proc.stderr or '')[:300]}"
            )

        file_audit = audit_file_usage(
            all_doc_files=all_doc_files,
            opened_files=parsed["opened_files"],
            injected_in_prompt=injected_in_prompt,
            prompt_files=parsed.get("prompt_files"),
            prompt_text=f"{system_prompt}\n{user_prompt}",
        )

    return {
        "model": model,
        "mode": mode,
        "elapsed_s": elapsed_s,
        "final_text": parsed["final_text"],
        "assistant_turns": parsed["assistant_turns"],
        "usage": parsed["usage"],
        "tool_calls": parsed["tool_calls"],
        "opened_files": parsed["opened_files"],
        "prompt_files": parsed.get("prompt_files", []),
        "in_prompt_only": parsed.get("in_prompt_only", []),
        "out_of_sandbox_files": parsed["out_of_sandbox_files"],
        "out_of_sandbox_count": parsed["out_of_sandbox_count"],
        "search_targets": parsed["search_targets"],
        "file_audit": file_audit,
        "stderr_bytes": len((proc.stderr or "").encode("utf-8")),
    }


def run_replicates(
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    n: int = 3,
    mode: str = "sandbox",
    fixture_dir: Path | None = None,
    injected_in_prompt: list[str] | None = None,
    tools: str = "read,ls,find,grep",
    timeout: int = 120,
    max_workers: int = 3,
    allowed_models: frozenset[str] | None = None,
    doc_suffixes: object = None,
    scorer=None,
) -> dict:
    """Run n isolated replicates on ONE primary target model and aggregate metrics."""
    allow = allowed_models if allowed_models is not None else get_allowed_models()
    if model not in allow:
        raise AuthorizedModelError(
            f"model '{model}' is not in authorized allowlist: {sorted(allow)}"
        )

    def _decode_timeout_stream(value) -> str:
        if value is None:
            return ""
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        if isinstance(value, str):
            return value
        return str(value)

    def _timeout_placeholder(idx: int, exc: subprocess.TimeoutExpired, elapsed_s: float) -> dict:
        # Decode and inspect both output and stderr independently: ordinary
        # progress on one stream must never mask a 403/429/quota/auth signal
        # on the other. Covers bytes and str streams.
        out_text = _decode_timeout_stream(getattr(exc, "output", None))
        err_text = _decode_timeout_stream(getattr(exc, "stderr", None))
        combined = "\n".join(part for part in (out_text, err_text, str(exc)) if part)
        signals = detect_error_signals(combined)
        if signals:
            raise AuthorizedModelError(
                f"fail-closed error signal during timeout from {model}: {signals}"
            )
        return {
            "replicate": idx,
            "model": model,
            "mode": mode,
            "elapsed_s": round(elapsed_s, 2),
            "final_text": "",
            "assistant_turns": 0,
            "usage": {
                "input": 0,
                "output": 0,
                "cacheRead": 0,
                "cacheWrite": 0,
                "reasoning": 0,
                "totalTokens": 0,
            },
            "tool_calls": [],
            "opened_files": [],
            "prompt_files": [],
            "in_prompt_only": [],
            "out_of_sandbox_files": [],
            "out_of_sandbox_count": 0,
            "search_targets": [],
            "file_audit": {},
            "stderr_bytes": 0,
            "dropped": True,
            "dropout": True,
            "status": "timeout",
            "timeout": True,
            "error": "TimeoutExpired",
        }

    def _one(idx: int) -> dict:
        t0 = time.monotonic()
        try:
            trial = run_pi_trial(
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                mode=mode,
                fixture_dir=fixture_dir,
                injected_in_prompt=injected_in_prompt,
                tools=tools,
                timeout=timeout,
                allowed_models=allow,
                doc_suffixes=doc_suffixes,
            )
        except subprocess.TimeoutExpired as exc:
            # Ordinary timeout keeps the allocated slot as a dropped replicate;
            # auth/403/429/quota signals still fail closed immediately.
            return _timeout_placeholder(idx, exc, time.monotonic() - t0)
        trial["replicate"] = idx
        if scorer is not None:
            scored = scorer(trial)
            trial["scored"] = scored
            trial["score"] = float(scored["score"])
        return trial

    trials: list[dict] = []
    workers = min(max_workers, max(1, n))
    if workers <= 1:
        # Sequential path keeps AB-then-BA observability deterministic and
        # stops immediately on auth/403/429/quota failures.
        for i in range(1, n + 1):
            trials.append(_one(i))
    else:
        futs = []
        try:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(_one, i) for i in range(1, n + 1)]
                for fut in as_completed(futs):
                    trials.append(fut.result())
        except BaseException:
            for fut in futs:
                fut.cancel()
            raise
    trials.sort(key=lambda t: t["replicate"])
    summaries = autoresearch.summarize_itt_and_per_protocol(trials)

    scores = [t["score"] for t in trials if "score" in t]
    input_toks = [t["usage"]["input"] for t in trials]
    total_toks = [t["usage"]["totalTokens"] for t in trials]

    opened_counts: dict[str, int] = {}
    in_prompt_only_counts: dict[str, int] = {}
    all_docs: set[str] = set()
    for t in trials:
        fa = t.get("file_audit") or {}
        for f in fa.get("opened", fa.get("opened_via_tools", [])):
            opened_counts[f] = opened_counts.get(f, 0) + 1
            all_docs.add(f)
        for f in fa.get("in_prompt_only", []):
            in_prompt_only_counts[f] = in_prompt_only_counts.get(f, 0) + 1
        for f in fa.get("never_opened", []):
            all_docs.add(f)
    always_never_opened = sorted(d for d in all_docs if opened_counts.get(d, 0) == 0)

    return {
        "model": model,
        "replicates": n,
        "trials": trials,
        "median_score": round(statistics.median(scores), 4) if scores else None,
        "min_score": round(min(scores), 4) if scores else None,
        "max_score": round(max(scores), 4) if scores else None,
        "spread": round(max(scores) - min(scores), 4) if scores else None,
        "itt_summary": summaries["itt_summary"],
        "per_protocol_summary": summaries["per_protocol_summary"],
        "avg_input_tokens": round(statistics.mean(input_toks), 1) if input_toks else 0.0,
        "avg_total_tokens": round(statistics.mean(total_toks), 1) if total_toks else 0.0,
        "opened_counts": dict(sorted(opened_counts.items())),
        "in_prompt_only_counts": dict(sorted(in_prompt_only_counts.items())),
        "always_never_opened": always_never_opened,
        "avg_opened_files": round(
            statistics.mean(len(t["opened_files"]) for t in trials), 2
        ) if trials else 0.0,
        "total_out_of_sandbox_reads": sum(int(t.get("out_of_sandbox_count") or 0) for t in trials),
        "out_of_sandbox_files": sorted(
            {f for t in trials for f in (t.get("out_of_sandbox_files") or [])}
        ),
    }
