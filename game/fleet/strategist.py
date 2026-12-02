#!/usr/bin/env python3
"""strategist.py -- propose -> verify -> judge loop for fleet strategy (analysis only; nothing is applied).

WHAT: one run builds a ranked improvement report:
        1. digest     fleet_digest.build(): worded, code-computed fleet economics and Standing Goals.
        2. simulate   whatif.standard_levers(): first-order EBIT/margin sensitivities (deterministic).
        3. propose    a generative Gemini model reads digest + levers + the catalog of tunable policy knobs and
                      proposes N concrete hypotheses as JSON; --samples k repeats this and merges duplicates
                      (self-consistency: ideas proposed by several samples rank higher). --hypotheses FILE skips
                      this step and judges hypotheses written elsewhere (e.g. by Trinity).
        4. verify     deterministic checks: the policy file and key exist, the proposed value has the right type
                      and stays within 0.25x-4x of today's value, the cited evidence appears in the digest, and
                      ship shifts are re-priced by whatif.scenario (numbers from code, never from the model).
        5. judge      gemini-decision-1 scores every hypothesis against the digest in ONE request: impact (5-level
                      rubric), evidence support (noul), hard-constraint risk (noul), horizon (choice).
        6. rank       priority = impact x evidence x (1 - risk) x verification factor x support bonus.
      Writes data/strategy/<UTC stamp>.json and .md and prints the ranking. Applies nothing: every winner still
      needs Trinity's review, Suggi's consent where required, and a one-wing live trial (rule R22).
WHY:  2026-11-30, Suggi: use the decision models to analyse fleet effectiveness and find improvements.
      Research basis: LLM-Modulo (Kambhampati et al., ICML 2024) -- models generate, external verifiers check;
      AlphaEvolve (DeepMind 2025) -- candidates scored by automated evaluators; self-consistency (Wang et al.
      2023) -- agreement across samples; calibrated decision models as fast judges.

USAGE:
  strategist.py [--window 6h] [--n 8] [--samples 2] [--focus TEXT] [--hypotheses FILE] [--no-llm] [--json]

Stdlib only. ASCII only.
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

FLEET = Path(__file__).resolve().parent
REPO = FLEET.parent.parent
sys.path.insert(0, str(FLEET))
import fleet_digest  # noqa: E402
import oracle  # noqa: E402
import whatif  # noqa: E402

DATA_DEFAULT = Path(os.environ.get("COLLECTIVE_DATA") or "/srv/collective/data")
LEVER_TYPES = ("policy_knob", "allocation", "pricing", "logistics", "investment", "code_heuristic", "process")
IMPACT_LEVELS = [
    "No measurable effect on Core EBIT, operating margin or any Standing Goal",
    "Small effect: well under a tenth of the current EBIT gap, or a minor goal nudge",
    "Moderate effect: clearly moves one Standing Goal or a meaningful slice of the EBIT gap",
    "Large effect: moves Core EBIT or operating margin substantially, or several Standing Goals",
    "Transformational: plausibly closes most of the EBIT and margin gap on its own",
]


def policy_catalog(repo_root=REPO):
    """{file: {key: value}} of top-level numeric/bool knobs in game/*-policy.json (lists and docs skipped)."""
    out = {}
    for p in sorted((Path(repo_root) / "game").glob("*-policy*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict):
            continue
        knobs = {k: v for k, v in d.items() if not str(k).startswith("_") and isinstance(v, (int, float, bool))}
        if knobs:
            out["game/" + p.name] = knobs
    return out


def _catalog_text(cat, limit_per_file=40):
    lines = []
    for f, knobs in cat.items():
        items = list(knobs.items())[:limit_per_file]
        lines.append("%s: %s" % (f, ", ".join("%s=%s" % (k, json.dumps(v)) for k, v in items)))
    return "\n".join(lines)


def _levers_text(rows):
    return "\n".join("%+d cr/h EBIT (margin -> %s%%): %s" % (r["delta_ebit_h"], r["projected_margin_pct"], r["lever"]) for r in rows)


def build_prompt(digest_text, levers_text, catalog_text, n, focus=""):
    return (
        "You are the strategy analyst for The Collective, a 500-ship fleet in the space MMO SpaceMolt. "
        "Goal: become the number-one five-station network monopoly that sells fuel to everyone at 1 cr/unit and "
        "earns from tourism, taxes and network fees, with operating margin of 50%+ and Core EBIT at or above par. "
        "Hard constraints that no proposal may break: ships must not run dry or be lost needlessly; the 1 cr/unit "
        "public fuel promise stays; the treasury stays above its floors; galaxy intel stays fresh; nothing about "
        "strategy is ever posted publicly.\n\n"
        "Below are (A) a fleet digest in which code has already done every calculation, (B) first-order what-if "
        "sensitivities from a deterministic model, and (C) the tunable policy knobs with today's values.\n"
        + ("Focus this round on: %s\n" % focus if focus else "")
        + "\nPropose exactly %d distinct, concrete, testable improvement hypotheses. Prefer changes that act on the "
        "largest gaps in the digest. Use only facts from the digest as evidence; do not invent numbers.\n"
        "Return JSON: {\"hypotheses\": [{\"title\": str, \"division\": str, \"lever_type\": one of %s, "
        "\"target_file\": str or null (a file from section C), \"target_key\": str or null, \"proposed_value\": "
        "number/bool/null, \"shift\": {\"from\": wing id, \"to\": wing id, \"ships\": int} or null, \"change\": str, "
        "\"mechanism\": str, \"expected_effect\": str, \"evidence\": [short quotes from the digest], \"risks\": str, "
        "\"trial\": str (how to test it on one wing)}]}\n\n"
        "(A) FLEET DIGEST\n%s\n\n(B) WHAT-IF SENSITIVITIES\n%s\n\n(C) POLICY KNOBS\n%s\n"
        % (n, list(LEVER_TYPES), digest_text, levers_text, catalog_text))


def _norm_tokens(s):
    return set(w for w in re.findall(r"[a-z0-9]+", str(s or "").lower()) if len(w) > 2)


def _sig(h):
    """Structural identity: the same policy knob, or the same ship shift (wing halves folded), is one idea."""
    sh = h.get("shift") if isinstance(h.get("shift"), dict) else None
    if sh and sh.get("from") and sh.get("to"):
        return ("shift", str(sh["from"]).upper().split("-")[0], str(sh["to"]).upper().split("-")[0])
    if h.get("target_file") and h.get("target_key"):
        return ("knob", str(h["target_file"]), str(h["target_key"]))
    return None


def merge_samples(samples):
    """Merge hypothesis lists from several samples: the same knob or shift, or near-duplicate titles
    (Jaccard >= 0.5), count as one idea with more support."""
    merged = []
    for hyps in samples:
        for h in hyps:
            if not isinstance(h, dict) or not h.get("title"):
                continue
            tk = _norm_tokens(h.get("title")) | _norm_tokens(h.get("target_key"))
            sg = _sig(h)
            hit = None
            for m in merged:
                mt = m["_tokens"]
                if (sg is not None and sg == m["_sig"]) or (tk and mt and len(tk & mt) / float(len(tk | mt)) >= 0.5):
                    hit = m
                    break
            if hit:
                hit["support"] += 1
            else:
                h = dict(h)
                h["support"] = 1
                h["_tokens"] = tk
                h["_sig"] = sg
                merged.append(h)
    for m in merged:
        m.pop("_tokens", None)
        m.pop("_sig", None)
    return merged


def verify(h, catalog, numbers, digest_text):
    """Deterministic checks; returns (status, factor, notes, whatif_result)."""
    notes = []
    status, factor = "valid", 1.0
    if h.get("lever_type") not in LEVER_TYPES:
        notes.append("unknown lever_type %r" % h.get("lever_type"))
        status, factor = "flagged", 0.6
    tf, tkey, pv = h.get("target_file"), h.get("target_key"), h.get("proposed_value")
    if tf or tkey:
        knobs = catalog.get(str(tf or ""))
        if knobs is None:
            notes.append("target_file %s is not a known policy file" % tf)
            status, factor = "rejected", 0.0
        elif tkey not in knobs:
            notes.append("key %s not found in %s" % (tkey, tf))
            status, factor = "rejected", 0.0
        else:
            cur = knobs[tkey]
            notes.append("today %s=%s, proposed %s" % (tkey, json.dumps(cur), json.dumps(pv)))
            if isinstance(cur, bool) != isinstance(pv, bool) or (not isinstance(pv, (int, float, bool)) and pv is not None):
                notes.append("proposed value type does not match today's value")
                status, factor = "flagged", min(factor, 0.5)
            elif isinstance(cur, (int, float)) and not isinstance(cur, bool) and isinstance(pv, (int, float)) and cur:
                ratio = float(pv) / float(cur)
                if ratio < 0.25 or ratio > 4.0:
                    notes.append("large change: %.2fx today's value -- trial in small steps" % ratio)
                    status, factor = ("flagged" if status == "valid" else status), min(factor, 0.7)
    ev = [str(e) for e in (h.get("evidence") or []) if str(e).strip()]
    dl = digest_text.lower()
    found = [e for e in ev if any(tok in dl for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9.%+-]{3,}", e.lower())[:6])]
    if not ev or not found:
        notes.append("evidence not found in the digest")
        status, factor = ("flagged" if status == "valid" else status), min(factor, 0.6)
    wi = None
    sh = h.get("shift")
    if isinstance(sh, dict) and sh.get("from") and sh.get("to"):
        try:
            wi = whatif.scenario(numbers, [("shift", "%s:%s:%d" % (sh["from"], sh["to"], int(sh.get("ships") or 1)))])
            notes.append("whatif: shift re-priced at %+d cr/h EBIT" % wi["delta_ebit_h"])
            if wi["delta_ebit_h"] <= 0:
                status, factor = ("flagged" if status == "valid" else status), min(factor, 0.4)
        except (ValueError, KeyError) as err:
            notes.append("whatif could not price the shift: %s" % err)
    return status, factor, notes, wi


def _hyp_text(h):
    return "%s. Change: %s. Mechanism: %s. Expected effect: %s." % (
        h.get("title"), h.get("change") or "", h.get("mechanism") or "", h.get("expected_effect") or "")


def judge_questions(hyps):
    qs = {}
    for i, h in enumerate(hyps):
        t = _hyp_text(h)
        qs["h%d_impact" % i] = {"type": "score", "criteria": IMPACT_LEVELS, "instructions":
                                "Proposal: %s Using only the fleet digest, how large is the likely improvement to Core EBIT, operating margin and the Standing Goals if this proposal works as described?" % t}
        qs["h%d_evidence" % i] = {"type": "noul", "instructions":
                                  "Proposal: %s Is the problem this proposal targets clearly visible in the facts of the fleet digest (not merely plausible)?" % t}
        qs["h%d_risk" % i] = {"type": "noul", "instructions":
                              "Proposal: %s Would this proposal plausibly break a hard constraint: ships running out of fuel, ships lost needlessly, the public fuel price rising above 1 cr per unit, the treasury falling below its floors, or galaxy intel going stale?" % t}
        qs["h%d_horizon" % i] = {"type": "choice", "instructions":
                                 "Proposal: %s How soon would its effect show up in the fleet's hourly KPIs?" % t,
                                 "criteria": {"hours": "Within a few hours of the change", "days": "Over one to a few days",
                                              "weeks": "Only after a week or more (investment, construction, reputation)"}}
    return qs


def rank(hyps, answers):
    for i, h in enumerate(hyps):
        imp = oracle.score_norm(answers.get("h%d_impact" % i)) or 0.0
        ev = float((answers.get("h%d_evidence" % i) or {}).get("noul") or 0.0)
        rk = float((answers.get("h%d_risk" % i) or {}).get("noul") or 0.0)
        hz = (answers.get("h%d_horizon" % i) or {}).get("choice")
        bonus = 1.0 + 0.25 * max(0, int(h.get("support") or 1) - 1)
        h["judge"] = {"impact": round(imp, 3), "impact_conf": round(float((answers.get("h%d_impact" % i) or {}).get("confidence") or 0.0), 3),
                      "evidence_p": round(ev, 3), "risk_p": round(rk, 3), "horizon": hz}
        h["priority"] = round(imp * ev * (1.0 - rk) * float(h.get("verify_factor", 1.0)) * bonus, 4)
    hyps.sort(key=lambda x: -x.get("priority", 0.0))
    return hyps


def to_markdown(rep):
    L = ["# Strategy report %s (%s window)" % (rep["generated_at"], rep["window"]), "",
         "Analysis only -- nothing was changed. Proposer: %s. Judge: %s." % (rep.get("proposer_model") or "none", rep.get("judge_model") or "none"), "",
         "## Baseline", "", "```text", rep["digest_text"].split("\n\nDIVISIONS")[0], "```", "",
         "## What-if sensitivities (deterministic, first-order)", "", "```text", rep["levers_text"], "```", ""]
    if rep.get("hypotheses"):
        L += ["## Ranked hypotheses", "", "| # | priority | impact | evidence | risk | horizon | verify | title |", "|---|---|---|---|---|---|---|---|"]
        for i, h in enumerate(rep["hypotheses"], 1):
            j = h.get("judge") or {}
            L.append("| %d | %.3f | %.2f | %.2f | %.2f | %s | %s | %s |" % (i, h.get("priority", 0), j.get("impact", 0), j.get("evidence_p", 0),
                                                                    j.get("risk_p", 0), j.get("horizon"), h.get("verify_status"), h.get("title")))
        L.append("")
        for i, h in enumerate(rep["hypotheses"], 1):
            L += ["### %d. %s" % (i, h.get("title")), "",
                  "- Division / lever: %s / %s" % (h.get("division"), h.get("lever_type")),
                  "- Change: %s" % h.get("change"), "- Mechanism: %s" % h.get("mechanism"),
                  "- Expected effect: %s" % h.get("expected_effect"), "- Risks: %s" % h.get("risks"),
                  "- Trial: %s" % h.get("trial"), "- Support: proposed by %s sample(s)" % h.get("support", 1),
                  "- Verification: %s -- %s" % (h.get("verify_status"), "; ".join(h.get("verify_notes") or [])), ""]
    return "\n".join(L) + "\n"


def run(data_dir=None, window="6h", n=8, samples=2, focus="", hypotheses_file=None, no_llm=False, gen=None, dec=None):
    data = Path(data_dir) if data_dir else DATA_DEFAULT
    gen = gen or oracle.generate
    dec = dec or oracle.decide
    dg = fleet_digest.build(data, window)
    numbers, text = dg["numbers"], dg["text"]
    levers = whatif.standard_levers(numbers)
    rep = {"generated_at": time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), "window": window, "digest_text": text,
           "levers": levers, "levers_text": _levers_text(levers), "hypotheses": [], "errors": []}
    if no_llm:
        return rep
    catalog = policy_catalog()
    if hypotheses_file:
        raw = json.loads(Path(hypotheses_file).read_text(encoding="utf-8"))
        hyps = merge_samples([raw.get("hypotheses") if isinstance(raw, dict) else raw])
        rep["proposer_model"] = "file:%s" % Path(hypotheses_file).name
    else:
        prompt = build_prompt(text, rep["levers_text"], _catalog_text(catalog), n, focus)
        outs = []
        for k in range(max(1, samples)):
            try:
                out, model = gen(prompt, data_dir=data, tag="strategist.propose", temperature=0.8 if samples > 1 else 0.4)
                rep["proposer_model"] = model
                outs.append((out or {}).get("hypotheses") or [] if isinstance(out, dict) else (out if isinstance(out, list) else []))
            except oracle.OracleError as err:
                rep["errors"].append("propose sample %d: %s" % (k, err))
        hyps = merge_samples(outs)
    for h in hyps:
        st, fac, notes, wi = verify(h, catalog, numbers, text)
        h["verify_status"], h["verify_factor"], h["verify_notes"] = st, fac, notes
        if wi:
            h["whatif"] = {"delta_ebit_h": wi["delta_ebit_h"], "projected": wi["projected"]}
    if hyps:
        try:
            answers = dec(text + "\n\nWHAT-IF SENSITIVITIES\n" + rep["levers_text"], judge_questions(hyps), data_dir=data, tag="strategist.judge")
            rep["judge_model"] = oracle.load_policy().get("decision_model")
            hyps = rank(hyps, answers)
        except oracle.OracleError as err:
            rep["errors"].append("judge: %s" % err)
    rep["hypotheses"] = hyps
    return rep


def save(rep, data_dir=None):
    d = (Path(data_dir) if data_dir else DATA_DEFAULT) / "strategy"
    d.mkdir(parents=True, exist_ok=True)
    jp, mp = d / ("%s.json" % rep["generated_at"]), d / ("%s.md" % rep["generated_at"])
    jp.write_text(json.dumps(rep, indent=1, ensure_ascii=True), encoding="ascii")
    mp.write_text(to_markdown(rep).encode("ascii", "replace").decode("ascii"), encoding="ascii")
    return jp, mp


def main(argv=None):
    ap = argparse.ArgumentParser(description="Propose -> verify -> judge strategy loop (analysis only).")
    ap.add_argument("--window", default="6h", choices=("1h", "6h", "24h"))
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--samples", type=int, default=2)
    ap.add_argument("--focus", default="")
    ap.add_argument("--hypotheses")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--data", default=str(DATA_DEFAULT))
    a = ap.parse_args(argv)
    rep = run(a.data, a.window, a.n, a.samples, a.focus, a.hypotheses, a.no_llm)
    jp, mp = save(rep, a.data)
    if a.json:
        print(json.dumps(rep, indent=1))
        return 0
    print(rep["digest_text"].split("\n\nDIVISIONS")[0])
    print("\nWHAT-IF SENSITIVITIES\n" + rep["levers_text"])
    for i, h in enumerate(rep["hypotheses"], 1):
        j = h.get("judge") or {}
        print("%2d. [%.3f] impact %.2f ev %.2f risk %.2f %s %s -- %s" % (i, h.get("priority", 0), j.get("impact", 0), j.get("evidence_p", 0),
                                                                     j.get("risk_p", 0), j.get("horizon"), h.get("verify_status"), h.get("title")))
    for e in rep["errors"]:
        print("ERROR: %s" % e)
    print("\nreport: %s\n        %s\nNothing was changed." % (jp, mp))
    return 0


if __name__ == "__main__":
    sys.exit(main())
