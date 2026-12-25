#!/usr/bin/env python3
"""Calibrated binary judging: decision endpoint (noul) + cross-family atomic YES/NO + quote.

100% portable: model families, judge priorities, decision endpoint URL, and key path are
loaded from environment variables or an optional user-local config file
(<HOME>/.config/skill-loop/config.json), with zero hardcoded private endpoints or VPS names.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.request

from transcript_audit import strip_blinded_text

DEFAULT_CONFIG_PATH = Path.home() / ".config/skill-loop/config.json"

DEFAULT_MODEL_FAMILIES: dict[str, str] = {
    "model/primary-a": "family_a",
    "model/cross-b": "family_b",
    "model/local-c": "family_c",
    "group/decision": "decision_model",
}

DEFAULT_CROSS_JUDGE_PRIORITY: list[str] = [
    "model/cross-b",
    "model/primary-a",
]


class AuthorizedModelError(RuntimeError):
    """Raised on unauthorized model requests or HTTP 403/429/quota errors (fail closed)."""


def load_local_config(config_path: Path | None = None) -> dict:
    """Load optional user-local config JSON if present (keeps engine portable)."""
    target = config_path
    if target is None:
        env_cfg = os.environ.get("SKILL_LOOP_CONFIG")
        target = Path(env_cfg) if env_cfg else DEFAULT_CONFIG_PATH
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_model_families(config_path: Path | None = None) -> dict[str, str]:
    families = dict(DEFAULT_MODEL_FAMILIES)
    cfg = load_local_config(config_path)
    if isinstance(cfg.get("model_families"), dict):
        for k, v in cfg["model_families"].items():
            families[str(k)] = str(v)
    env_raw = os.environ.get("SKILL_LOOP_MODEL_FAMILIES")
    if env_raw:
        parsed = json.loads(env_raw)
        if isinstance(parsed, dict):
            for k, v in parsed.items():
                families[str(k)] = str(v)
    return families


def get_cross_judge_priority(config_path: Path | None = None) -> list[str]:
    env_raw = os.environ.get("SKILL_LOOP_CROSS_JUDGES")
    if env_raw:
        return [x.strip() for x in env_raw.split(",") if x.strip()]
    cfg = load_local_config(config_path)
    if isinstance(cfg.get("cross_judges"), list) and cfg["cross_judges"]:
        return [str(x) for x in cfg["cross_judges"]]
    return list(DEFAULT_CROSS_JUDGE_PRIORITY)


def select_cross_judge(
    eval_model: str,
    preferred_judges: list[str] | None = None,
    *,
    model_families: dict[str, str] | None = None,
) -> str:
    families = model_families if model_families is not None else get_model_families()
    if eval_model not in families:
        raise ValueError(f"unknown eval model for family check: {eval_model}")
    eval_family = families[eval_model]
    candidates = preferred_judges if preferred_judges is not None else get_cross_judge_priority()
    for cand in candidates:
        if cand not in families:
            raise AuthorizedModelError(f"unauthorized judge model: {cand}")
        if families[cand] != eval_family and families[cand] != "decision_model":
            return cand
    raise ValueError(f"no distinct-family authorized LLM judge available for {eval_model}")


def _read_gateway_key(key_file: Path | None = None) -> str:
    if key_file is not None:
        target = key_file
    elif os.environ.get("SKILL_LOOP_DECISION_KEY_FILE"):
        target = Path(os.environ["SKILL_LOOP_DECISION_KEY_FILE"])
    elif os.environ.get("MAGPIE_KEY_FILE"):
        target = Path(os.environ["MAGPIE_KEY_FILE"])
    else:
        cfg = load_local_config()
        cfg_key = cfg.get("decision_key_file")
        if cfg_key:
            target = Path(str(cfg_key)).expanduser()
        else:
            env_token = os.environ.get("SKILL_LOOP_DECISION_API_KEY", "").strip()
            if env_token:
                return env_token
            raise AuthorizedModelError(
                "missing decision API key: set SKILL_LOOP_DECISION_KEY_FILE, SKILL_LOOP_DECISION_API_KEY, "
                "or decision_key_file in local config"
            )
    key = target.read_text(encoding="utf-8").strip()
    if not key:
        raise AuthorizedModelError(f"gateway key file is empty: {target}")
    return key


def score_with_group_decision(
    state: dict,
    criteria: list[dict],
    *,
    yes_threshold: float = 0.70,
    no_threshold: float = 0.30,
    base_url: str | None = None,
    decision_model: str = "group/decision",
    key_file: Path | None = None,
    timeout: int = 30,
) -> dict:
    """Send ONE batched POST /systemone call using calibrated noul primitives."""
    key = _read_gateway_key(key_file)
    cfg = load_local_config()
    resolved_url = (
        base_url
        or os.environ.get("SKILL_LOOP_DECISION_URL")
        or str(cfg.get("decision_url") or "http://localhost:3425/v1")
    )
    questions = {
        c["id"]: {
            "type": "noul",
            "instructions": c["question"],
        }
        for c in criteria
    }
    payload = {
        "model": decision_model,
        "state": state,
        "questions": questions,
    }
    url = f"{resolved_url.rstrip('/')}/systemone"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    raw_body = ""
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_body = resp.read().decode("utf-8")
            break
        except urllib.error.HTTPError as err:
            code = err.code
            err.close()
            if code in (401, 403, 429):
                raise AuthorizedModelError(
                    f"decision endpoint HTTP {code} — failing closed without retry or model switch"
                ) from err
            if code in (502, 503) and attempt == 0:
                time.sleep(1.5)
                continue
            raise RuntimeError(f"decision endpoint HTTP {code}") from err

    body = json.loads(raw_body)
    answers = body.get("answers") or {}
    per_criterion: dict[str, dict] = {}
    yes_count = 0
    ambiguous_count = 0

    for c in criteria:
        cid = c["id"]
        ans = answers.get(cid)
        if not isinstance(ans, dict) or ans.get("type") != "noul":
            raise RuntimeError(f"decision endpoint missing valid noul answer for '{cid}'")
        prob = float(ans["noul"])
        conf = float(ans.get("confidence", prob))
        if prob >= yes_threshold:
            verdict = "YES"
            score = 1.0
            yes_count += 1
        elif prob <= no_threshold:
            verdict = "NO"
            score = 0.0
        else:
            verdict = "AMBIGUOUS"
            score = None
            ambiguous_count += 1
        per_criterion[cid] = {
            "verdict": verdict,
            "score": score,
            "noul": round(prob, 4),
            "confidence": round(conf, 4),
        }

    total = len(criteria)
    usage_raw = body.get("usage") or {}
    usage = {
        "input_tokens": int(usage_raw.get("input_tokens", 0)),
        "output_tokens": int(usage_raw.get("output_tokens", 0)),
    }
    return {
        "judge": decision_model,
        "backend_model": body.get("model", "unknown"),
        "per_criterion": per_criterion,
        "yes_count": yes_count,
        "ambiguous_count": ambiguous_count,
        "total_criteria": total,
        "pass_rate": round(yes_count / total, 4) if total else 0.0,
        "usage": usage,
    }


def _extract_json_object(text: str) -> dict:
    stripped = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, re.DOTALL)
    if fence:
        candidate = fence.group(1)
    else:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start == -1 or end <= start:
            raise ValueError(f"no JSON object found in judge output: {stripped[:180]!r}")
        candidate = stripped[start : end + 1]
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        start = stripped.find("{")
        obj, _ = json.JSONDecoder().raw_decode(stripped[start:])
        return obj


def score_with_cross_llm_atomic(
    answer_text: str,
    task_context: str,
    criteria: list[dict],
    eval_model: str,
    *,
    opened_files: list[str] | None = None,
    judge_model: str | None = None,
    model_families: dict[str, str] | None = None,
    pi_runner=None,
) -> dict:
    """Blinded cross-model atomic YES/NO + verbatim quote grading (holistic 0-100 banned)."""
    families = model_families if model_families is not None else get_model_families()
    chosen_judge = (
        judge_model
        if judge_model is not None
        else select_cross_judge(eval_model, model_families=families)
    )
    if chosen_judge not in families:
        raise AuthorizedModelError(f"unauthorized judge model: {chosen_judge}")
    if families[chosen_judge] == families.get(eval_model):
        raise ValueError(
            f"same-family self-judging blocked: eval={eval_model}, judge={chosen_judge}"
        )

    if pi_runner is None:
        from harness import run_pi_trial

        pi_runner = run_pi_trial

    blinded_answer = strip_blinded_text(answer_text)
    criteria_lines = [f'- "{c["id"]}": {c["question"]}' for c in criteria]
    opened_block = (
        json.dumps(sorted(opened_files), ensure_ascii=False)
        if opened_files is not None
        else "null"
    )
    sys_prompt = (
        "You are a strict blinded evaluator. Grade ONLY the observable evidence in CANDIDATE_ANSWER "
        "and OPENED_FILES against each atomic binary criterion. Holistic 0-100 scores are forbidden. "
        "For every YES verdict you MUST copy a short verbatim quote from CANDIDATE_ANSWER (or file path "
        "from OPENED_FILES when the criterion asks about opened files); replace any inner double quotes "
        "inside your quote string with single quotes so the JSON is strictly valid. If missing or ambiguous, "
        "answer NO with empty quote. Output ONLY valid JSON matching:\n"
        '{"criteria": {"<id>": {"verdict": "YES"|"NO", "quote": "<short verbatim quote or empty>"}}}'
    )
    user_prompt = (
        f"TASK_CONTEXT:\n{task_context}\n\n"
        f"OPENED_FILES:\n{opened_block}\n\n"
        f"CANDIDATE_ANSWER:\n{blinded_answer}\n\n"
        f"ATOMIC_CRITERIA:\n" + "\n".join(criteria_lines)
    )

    last_parse_err: Exception | None = None
    res: dict = {}
    parsed: dict = {}
    for attempt in range(2):
        prompt_to_send = user_prompt
        if attempt == 1:
            prompt_to_send += "\n\nIMPORTANT: Your previous output was invalid JSON. Output ONLY a single strictly valid JSON object with no unescaped double quotes inside strings."
        res = pi_runner(
            model=chosen_judge,
            system_prompt=sys_prompt,
            user_prompt=prompt_to_send,
            mode="qa",
            timeout=90,
        )
        try:
            parsed = _extract_json_object(res["final_text"])
            break
        except (ValueError, json.JSONDecodeError) as err:
            last_parse_err = err
    else:
        raise RuntimeError(
            f"cross-LLM judge ({chosen_judge}) returned invalid JSON twice: {last_parse_err}; tail={res.get('final_text', '')[:200]!r}"
        )
    raw_criteria = parsed.get("criteria") if isinstance(parsed.get("criteria"), dict) else parsed

    per_criterion: dict[str, dict] = {}
    yes_count = 0
    unverified_quotes = 0
    for c in criteria:
        cid = c["id"]
        item = raw_criteria.get(cid) or {}
        raw_verdict = str(item.get("verdict", "")).strip().upper()
        quote = str(item.get("quote", "")).strip()
        verdict = "YES" if raw_verdict == "YES" else "NO"
        unverified_quote = verdict == "YES" and not quote
        if unverified_quote:
            unverified_quotes += 1
        if verdict == "YES":
            score = 1.0
            yes_count += 1
        else:
            score = 0.0
        per_criterion[cid] = {
            "verdict": verdict,
            "score": score,
            "quote": quote,
            "unverified_quote": unverified_quote,
        }

    total = len(criteria)
    return {
        "judge": chosen_judge,
        "judge_family": families[chosen_judge],
        "per_criterion": per_criterion,
        "yes_count": yes_count,
        "unverified_quotes": unverified_quotes,
        "total_criteria": total,
        "pass_rate": round(yes_count / total, 4) if total else 0.0,
        "usage": res.get("usage", {}),
    }


def compare_judges(
    decision_res: dict,
    llm_res: dict,
    probe_res: dict | None = None,
) -> dict:
    d_map = decision_res.get("per_criterion", {})
    l_map = llm_res.get("per_criterion", {})
    all_ids = sorted(set(d_map.keys()) | set(l_map.keys()))

    agree = 0
    compared = 0
    ambiguous = 0
    mismatches: list[dict] = []
    for cid in all_ids:
        dv = d_map.get(cid, {}).get("verdict")
        lv = l_map.get(cid, {}).get("verdict")
        if dv == "AMBIGUOUS":
            ambiguous += 1
            mismatches.append(
                {
                    "criterion": cid,
                    "decision": dv,
                    "noul": d_map.get(cid, {}).get("noul"),
                    "llm": lv,
                    "quote": l_map.get(cid, {}).get("quote", ""),
                }
            )
            continue
        compared += 1
        if dv == lv:
            agree += 1
        else:
            mismatches.append(
                {
                    "criterion": cid,
                    "decision": dv,
                    "noul": d_map.get(cid, {}).get("noul"),
                    "llm": lv,
                    "quote": l_map.get(cid, {}).get("quote", ""),
                }
            )

    agreement_rate = round(agree / compared, 4) if compared else 0.0
    disagreement_rate = round(1.0 - agreement_rate, 4) if compared else 0.0

    probe_agreement = None
    if probe_res:
        p_agree = 0
        p_total = 0
        for cid, pval in probe_res.items():
            pv = "YES" if pval else "NO"
            if cid in l_map:
                p_total += 1
                if pv == l_map[cid].get("verdict"):
                    p_agree += 1
        if p_total:
            probe_agreement = round(p_agree / p_total, 4)

    return {
        "compared": compared,
        "agree": agree,
        "ambiguous": ambiguous,
        "agreement_rate": agreement_rate,
        "disagreement_rate": disagreement_rate,
        "probe_vs_llm_agreement": probe_agreement,
        "mismatches": mismatches,
    }
