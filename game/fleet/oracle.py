#!/usr/bin/env python3
"""oracle.py -- Gemini client for Trinity's analysis tools: the Decision model (calibrated judgments) and a generative proposer.

WHAT: two calls, both analysis-only:
        decide(input, questions)  -> gemini-decision-1 (POST /v1beta/decisions): typed questions answered in
                                     one pass with calibrated probabilities. Types: noul (yes/no probability),
                                     choice (2-255 named options), score (2-255 ordered rubric levels).
        generate(prompt)          -> a generative Gemini model (POST /v1beta/models/<m>:generateContent),
                                     JSON mode by default, with model fallbacks on 429/503/timeouts.
      Every call appends one audit row to data/oracle/audit.jsonl (tag, model, input hash and size, answers or
      a short output digest, token usage) and counts tokens in data/oracle/usage-<YYYYMMDD>.json against the
      daily cap in game/oracle-policy.json.
RULES:
  - Analysis only: no runner, AutoNet or service imports this file. Nothing here sends a game command.
  - The API key is read from data/.secrets/gemini_api_key at call time; it is never printed, logged or stored
    anywhere else. A missing key is an OracleError, not a crash of the caller.
  - The Decision model does not count or compute and reads numbers as text: callers pass numbers that code
    has already compared and put into words ("BELOW the 50% target by 34 points").
  - Question keys are invisible to the model: everything it needs is in `instructions` / `criteria`.
WHY:  2026-11-30, Suggi: use decision models to analyse and improve fleet strategy; research (LLM-Modulo,
      AlphaEvolve, OptiMUS) says models propose and judge, deterministic code computes and verifies.

USAGE:
  oracle.py ping                                   one tiny decide + generate call; prints status only
  oracle.py usage                                  today's token use against the cap
  oracle.py decide --input FILE --questions FILE   questions FILE: JSON map of typed questions
  oracle.py generate --prompt FILE [--text]        JSON output unless --text

Stdlib only. ASCII only.
"""

import argparse
import hashlib
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

FLEET = Path(__file__).resolve().parent
REPO = FLEET.parent.parent
DATA_DEFAULT = Path(os.environ.get("COLLECTIVE_DATA") or "/srv/collective/data")
POLICY_DEFAULT = REPO / "game" / "oracle-policy.json"
API = "https://generativelanguage.googleapis.com/v1beta"

DEFAULT_POLICY = {
    "decision_model": "gemini-decision-1",
    "generative_models": ["gemini-3.5-flash", "gemini-flash-latest", "gemini-2.5-flash", "gemini-flash-lite-latest"],
    "daily_input_token_cap": 3000000,
    "timeout_s": 60,
    "max_retries": 3,
    "backoff_s": 4,
}


class OracleError(RuntimeError):
    pass


def load_policy(path=None):
    pol = dict(DEFAULT_POLICY)
    p = Path(path) if path else POLICY_DEFAULT
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            pol.update({k: v for k, v in raw.items() if not str(k).startswith("_")})
    except (OSError, ValueError):
        pass
    return pol


def _key(data_dir):
    p = Path(data_dir) / ".secrets" / "gemini_api_key"
    try:
        k = p.read_text(encoding="utf-8").strip()
    except OSError:
        raise OracleError("no API key at data/.secrets/gemini_api_key")
    if not k:
        raise OracleError("empty API key file")
    return k


def _oracle_dir(data_dir):
    d = Path(data_dir) / "oracle"
    d.mkdir(parents=True, exist_ok=True)
    return d


def usage_today(data_dir):
    p = _oracle_dir(data_dir) / ("usage-%s.json" % time.strftime("%Y%m%d", time.gmtime()))
    try:
        u = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(u, dict):
            return p, u
    except (OSError, ValueError):
        pass
    return p, {"input_tokens": 0, "output_tokens": 0, "calls": 0, "errors": 0}


def _count(data_dir, inp=0, out=0, error=False):
    p, u = usage_today(data_dir)
    u["input_tokens"] = int(u.get("input_tokens") or 0) + int(inp or 0)
    u["output_tokens"] = int(u.get("output_tokens") or 0) + int(out or 0)
    u["calls"] = int(u.get("calls") or 0) + 1
    if error:
        u["errors"] = int(u.get("errors") or 0) + 1
    tmp = p.with_name(p.name + ".%d.tmp" % os.getpid())
    tmp.write_text(json.dumps(u), encoding="ascii")
    os.replace(tmp, p)


def _check_cap(data_dir, policy, est_tokens):
    _, u = usage_today(data_dir)
    cap = int(policy.get("daily_input_token_cap") or 0)
    if cap and int(u.get("input_tokens") or 0) + int(est_tokens) > cap:
        raise OracleError("daily input token cap reached (%d of %d)" % (int(u.get("input_tokens") or 0), cap))


def _audit(data_dir, row):
    row = dict(row)
    row["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(_oracle_dir(data_dir) / "audit.jsonl", "a", encoding="ascii") as fh:
        fh.write(json.dumps(row, separators=(",", ":"), ensure_ascii=True) + "\n")


def _post(url, body, key, timeout):
    """(status, parsed json or {}) -- the unit's HTTPS proxy is taken from the environment."""
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as err:
        try:
            return err.code, json.loads(err.read() or b"{}")
        except ValueError:
            return err.code, {}
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as err:
        return 0, {"error": {"message": "%s: %s" % (type(err).__name__, err)}}


def _err_text(doc):
    e = (doc or {}).get("error") if isinstance(doc, dict) else None
    msg = (e or {}).get("message") if isinstance(e, dict) else None
    return str(msg or doc)[:200]


def validate_questions(questions):
    """Raise OracleError when a question map breaks the API's typed contract."""
    if not isinstance(questions, dict) or not questions:
        raise OracleError("questions must be a non-empty map")
    if len(questions) > 1000:
        raise OracleError("at most 1000 questions per request")
    for name, q in questions.items():
        if not isinstance(q, dict) or q.get("type") not in ("noul", "choice", "score"):
            raise OracleError("question %s: type must be noul, choice or score" % name)
        if not str(q.get("instructions") or "").strip():
            raise OracleError("question %s: instructions required (keys are invisible to the model)" % name)
        crit = q.get("criteria")
        if q["type"] == "choice" and not (isinstance(crit, dict) and 2 <= len(crit) <= 255):
            raise OracleError("question %s: choice needs 2-255 named criteria" % name)
        if q["type"] == "score" and crit is not None and not (isinstance(crit, list) and 2 <= len(crit) <= 255):
            raise OracleError("question %s: score criteria must be a list of 2-255 levels" % name)


def score_norm(answer):
    """A score answer mapped to 0..1 (expected level / top level); None when not a score."""
    if not isinstance(answer, dict) or answer.get("type") != "score":
        return None
    levels = len(answer.get("legend") or answer.get("probabilities") or {})
    if levels < 2:
        return None
    return max(0.0, min(1.0, float(answer.get("score") or 0.0) / float(levels - 1)))


def decide(input_text, questions, data_dir=None, policy=None, tag="", key=None, post=None):
    """Answers map from the Decision model. `post` is injectable for tests."""
    data_dir = Path(data_dir) if data_dir else DATA_DEFAULT
    policy = policy or load_policy()
    validate_questions(questions)
    text = input_text if isinstance(input_text, str) else json.dumps(input_text, sort_keys=True)
    est = (len(text) + len(json.dumps(questions))) // 4 + 50
    _check_cap(data_dir, policy, est)
    key = key or _key(data_dir)
    post = post or _post
    body = {"model": policy["decision_model"], "input": text, "questions": questions}
    last = ""
    for attempt in range(max(1, int(policy.get("max_retries") or 1))):
        status, doc = post(API + "/decisions", body, key, float(policy.get("timeout_s") or 60))
        if status == 200 and isinstance(doc.get("answers"), dict):
            used = int(((doc.get("usage") or {}).get("total_input_tokens")) or est)
            _count(data_dir, inp=used)
            _audit(data_dir, {"kind": "decide", "tag": tag, "model": body["model"], "n_q": len(questions),
                              "input_sha": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], "input_chars": len(text),
                              "tokens": used, "answers": doc["answers"]})
            return doc["answers"]
        last = "%s %s" % (status, _err_text(doc))
        if status not in (0, 429, 500, 503):
            break
        time.sleep(float(policy.get("backoff_s") or 4) * (attempt + 1))
    _count(data_dir, error=True)
    _audit(data_dir, {"kind": "decide", "tag": tag, "model": body["model"], "error": last})
    raise OracleError("decide failed: " + last)


def _strip_fences(txt):
    t = txt.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


def generate(prompt, data_dir=None, policy=None, tag="", json_mode=True, temperature=0.4, key=None, post=None, models=None):
    """(parsed JSON or text, model used). Falls back across policy.generative_models on 429/503/timeouts."""
    data_dir = Path(data_dir) if data_dir else DATA_DEFAULT
    policy = policy or load_policy()
    est = len(prompt) // 4 + 50
    _check_cap(data_dir, policy, est)
    key = key or _key(data_dir)
    post = post or _post
    cfg = {"temperature": float(temperature)}
    if json_mode:
        cfg["responseMimeType"] = "application/json"
    body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": cfg}
    errors = []
    for model in (models or policy.get("generative_models") or []):
        for attempt in range(max(1, int(policy.get("max_retries") or 1))):
            status, doc = post("%s/models/%s:generateContent" % (API, model), body, key, float(policy.get("timeout_s") or 60))
            if status == 200:
                try:
                    parts = doc["candidates"][0]["content"]["parts"]
                    txt = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
                except (KeyError, IndexError, TypeError):
                    txt = ""
                um = doc.get("usageMetadata") or {}
                _count(data_dir, inp=int(um.get("promptTokenCount") or est), out=int(um.get("candidatesTokenCount") or 0))
                out = txt
                if json_mode:
                    try:
                        out = json.loads(_strip_fences(txt))
                    except ValueError:
                        errors.append("%s: unparsable JSON" % model)
                        break
                _audit(data_dir, {"kind": "generate", "tag": tag, "model": model, "prompt_chars": len(prompt),
                                  "prompt_sha": hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16],
                                  "tokens_in": int(um.get("promptTokenCount") or 0), "tokens_out": int(um.get("candidatesTokenCount") or 0),
                                  "output_chars": len(txt)})
                return out, model
            errors.append("%s: %s %s" % (model, status, _err_text(doc)[:90]))
            if status == 429 and "limit: 0" in json.dumps(doc):
                break                                   # this model has no free quota at all: next model
            if status not in (0, 429, 500, 503):
                break
            time.sleep(float(policy.get("backoff_s") or 4) * (attempt + 1))
    _count(data_dir, error=True)
    _audit(data_dir, {"kind": "generate", "tag": tag, "error": "; ".join(errors)[:600]})
    raise OracleError("generate failed: " + "; ".join(errors)[:400])


def main(argv=None):
    ap = argparse.ArgumentParser(description="Gemini decision + generative client (analysis only).")
    ap.add_argument("cmd", choices=("ping", "usage", "decide", "generate"))
    ap.add_argument("--input")
    ap.add_argument("--questions")
    ap.add_argument("--prompt")
    ap.add_argument("--text", action="store_true")
    ap.add_argument("--data", default=str(DATA_DEFAULT))
    a = ap.parse_args(argv)
    data = Path(a.data)
    try:
        if a.cmd == "usage":
            p, u = usage_today(data)
            print(json.dumps(dict(u, cap=int(load_policy().get("daily_input_token_cap") or 0))))
            return 0
        if a.cmd == "ping":
            ans = decide("Ping from the Collective analysis tools.", {"ok": {"type": "noul", "instructions": "Is this a ping message?"}},
                         data_dir=data, tag="ping")
            print("decide OK: noul=%.2f" % float(ans["ok"].get("noul") or 0.0))
            out, model = generate('Return the JSON object {"ok": true}.', data_dir=data, tag="ping")
            print("generate OK via %s: %s" % (model, json.dumps(out)[:60]))
            return 0
        if a.cmd == "decide":
            ans = decide(Path(a.input).read_text(encoding="utf-8"), json.loads(Path(a.questions).read_text(encoding="utf-8")),
                         data_dir=data, tag="cli")
            print(json.dumps(ans, indent=1))
            return 0
        out, model = generate(Path(a.prompt).read_text(encoding="utf-8"), data_dir=data, tag="cli", json_mode=not a.text)
        print(json.dumps({"model": model, "output": out}, indent=1) if not a.text else out)
        return 0
    except OracleError as err:
        print("ORACLE ERROR: %s" % err, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
