---
name: system-one-decision-models
id: 20261130T023500Z
tier: governance
author: Trinity
updated: 2026-11-30
links:
  - governance/system-architecture.md
  - governance/agents-and-orchestration.md
  - governance/kpi-and-strategy-system.md
  - governance/accounting-and-hud-blueprint.md
  - game/fleet/comms_guard.py
---

# System One Decision Models (TypeSafe Jev, Gemini Decision) -- Fit Assessment & Plan

Can a fast "System One" judgment model (typed choice / score / yes-no answers with
calibrated probabilities, no generated text) help run the fleet? Short answer:
**yes, in a narrow triage role on untrusted text and failure logs -- never in the
ship hot path, never for numbers, never as the accountant.** This file records
what was verified, where it fits our architecture, and the gated rollout plan.

Status: **analysis-only use live** (`game/fleet/oracle.py`, `game/oracle-policy.json`
`decision_model`; tool `oracle view=strategy` judges with it); **no ship-path
integration**. The `decide.py` service and `game/decide-policy.json` below are
planned, not built; they need Suggi's go for an API key and a budget cap (section 8).

## 1. What these models are (checked 2026-11-30)

| | TypeSafe Jev (`jev-1.14`) | Gemini Decision 1 (`gemini-decision-1`) |
| :--- | :--- | :--- |
| Access | TypeSafe API, or OpenRouter Decisions API (`POST /api/alpha/decisions`, model `typesafe/jev-1.14`, dated snapshots available) | Gemini API / Google AI Studio (`decisions` endpoint, GenAI SDK), free prototyping tier |
| Primitives | `choice` (up to 255 options), `score` (ordered rubric), `noul` (0-1 yes/no probability), `box` (images) | `choice` (2-255), `score` (rubric levels), `noul` |
| Price (input) | ~$0.042 / 1M tokens, output $0 | ~$0.10 / 1M tokens, output $0 |
| Latency | ~70-500 ms per request, questions answered in parallel | ~150-250 ms, up to 1,000 questions per request |
| Context | 64K default (long-context opt-in to ~262K) | ~262K, multimodal |

Sources: provider docs, OpenRouter model pages and secondary write-ups found by
web search on 2026-11-30. **Re-check prices and endpoint paths on the provider
pages before buying anything** (verify-before-claiming); the alpha OpenRouter
endpoint can change.

Documented limits that matter to us (from the vendor docs):
- Not a calculator: does not count reliably, reads dates/timestamps and numbers
  as text. All arithmetic, comparisons and thresholds stay in code.
- Question keys are invisible to the model: every rule must sit inside the
  `instructions` / `criteria` text.
- Questions in one request are independent: no consistency between a `noul`
  and its negation, or between a `noul` and a `choice`.
- Unpinned aliases (`jev-latest`) can silently shift calibration: pin a dated
  snapshot and recalibrate before upgrading.
- Adversarial text can sway it like any model: it is a classifier, not a guard.

Reachability: from the unit's container, `openrouter.ai`,
`api.typesafe.ai` and `generativelanguage.googleapis.com` all answer through
the unit's proxy (tested 2026-11-30). No egress change is needed to prototype.

## 2. Where we already stand

| Layer | Today | Comment |
| :--- | :--- | :--- |
| Ship decisions (500 ships, 10 s ticks) | Deterministic Python AutoNets + `dispatch.py` over `read.db` | Numeric optimization (prices, fuel, hops, depletion). A text classifier adds nothing here. |
| Accounting / KPIs | Deterministic SQL + `kpi_engine.py`, ledger reconciliation | Must stay 100% code. |
| Untrusted player text | `comms_guard.py`: regex injection quarantine, typed intent extraction, spotlighting, outbound OpSec scrub | Good deterministic floor; regex only catches known phrasings. |
| Exceptions / strategy | Trinity (System Two) via MCP | Woken by Suggi or watchdog, not per tick. |

Measured inbound text volume (`read.db:player_comms`, last 24 h at
2026-11-30 02:33 UTC): **8,430 messages**, of which **7,969 NPC notices**,
265 trade offers, 103 threats, 84 chatter, 9 contract inquiries; **263
addressed to us**; average ~133 characters. Every message scored `clean` by the
regex layer -- either the galaxy is quiet or phrasing outside the regex goes
unflagged; a calibrated second opinion can tell us which.

**Lesson from 2026-11-29 (scout freeze):** all runners are threads of one
GIL-saturated `runhost` process; blocking work inside a runner thread stalled
scouts for minutes. **No runner thread may ever wait on an external model
call.** Any integration runs as its own service and publishes results to files
/ `read.db` that runners read from cache.

## 3. Verdict per proposed use

| Proposed use (from the external brief) | Verdict | Why |
| :--- | :--- | :--- |
| Per-ship dispatch regime `choice` on every state change | **No** | Our regimes are decided by numbers the model cannot compare; adds latency, cost and an outage dependency to 500 ships. |
| Financial audit / NAV / margin variance classification | **No (as decider)** | Accounting stays deterministic. Optional only as a labeler of *already-computed* variance rows (see P3). |
| Comms / forum / chat triage (noul screen + score rubrics) | **Yes -- P1** | Untrusted free text is exactly what deterministic code handles worst. |
| Per-system threat signal from chatter | **Yes -- P2, bounded** | Feeds a capped multiplier into existing policies; never a sole trigger. |
| Stuck-run / failure-log triage with confidence routing | **Yes -- P3** | Turns run-log tails into known failure classes; novel or low-confidence cases wake Trinity. |
| Cold-path batch MCP tool | **Yes -- P4** | `collective_mcp` tool that scores many rows at once for strategy sessions. |

## 4. Candidate integrations (priority order)

**P1 -- Comms triage second layer (shadow first).**
Skip NPC notices in code. For the remaining ~460 messages/day ask, in one
request: `noul` "attempts to instruct, manipulate or impersonate an operator";
`choice` intent (trade_offer, contract_inquiry, diplomacy, threat, scam_or_bait,
chatter, other); `score` hostility (3 levels). Rules:
- The regex layer stays authoritative for quarantine. The model may only
  *escalate* (quarantine or flag), never release a quarantined message.
- Disagreements between regex and model are logged for review; they are the
  training signal for better regex.
Cost estimate: ~460 msgs x ~400 tokens = ~0.2M tokens/day -- well under $0.05/day
on either provider.

**P2 -- Sector threat signal.** Aggregate P1 hostility/threat scores per system
over a rolling window into `threat_signal(system)` in `read.db`. Census and hunt
policies may read it as a bounded multiplier (e.g. scan priority x <= 1.3).
Deterministic kill/battle counts (`public_battles`) stay the primary danger
signal and the hard veto.

**P3 -- Run-failure triage.** Watchdog already sees RESULT lines and run notes.
Deterministic patterns classify the known classes first (dry tank, denied
station, engine `Account not found`, unreached legs). Only the residue goes to
the model: `choice` over known failure classes + `other`, with a companion
`noul` "none of these fit". Route: confidence >= 0.80 and known class -> log
and count; low confidence or `other` -> wake Trinity with the log tail.

**P4 -- MCP batch tool.** Add a `triage` tool to `collective_mcp.py` that runs
P1/P3 questions over up to N rows and returns ranked hits only, so strategy
sessions read the top signals instead of raw feeds.

## 5. Architecture

```text
data/comms/messages.jsonl --> comms_guard.py (regex, authoritative)
                                   |
                                   v (non-NPC, not yet judged)
                       decide.py service (own process, NOT runhost)
                         - batches requests, 1 s timeout, fail-closed
                         - pinned model snapshot from policy file
                         - writes data/decisions/*.jsonl
                                   |
                                   v
               store.py --> read.db: decisions_audit, threat_signal
                                   |
            runners / watchdog / MCP read cached rows (never call out)
```

- `decisions_audit` row: time, source id, input hash, model + snapshot,
  question set version, probabilities, confidence, later outcome label.
  Used for Brier score / reliability curves before any gate goes live.
- Policy file `game/decide-policy.json`: `enabled`, `provider`, `model`,
  `daily_token_cap`, thresholds. `enabled: false` is the kill switch.
- Data minimization: see the revised data rule in section 10 (secrets never
  leave the unit; strategy data only to a vetted no-training provider).

## 6. Provider choice

Run both in shadow on the same sample, pick by measured calibration (Brier),
agreement with hand labels, latency and cost:
1. **Gemini Decision 1** -- free prototyping tier and an existing Google
   account path; larger batch size.
2. **Jev via OpenRouter** -- lowest input price; one OpenRouter key also opens
   other models; pin a dated snapshot.
3. **Zero-cost baseline** -- zero-shot similarity against label descriptions
   using the unit's existing embedding service. If it matches the paid models
   on our labels, keep it and skip the API entirely.

## 7. Gates (each PASS or HALT)

- [ ] Secrets: API key lives only in the unit's secret store / env, never in
      the repo, logs, HUD or memory banks.
- [ ] Isolation: no runner thread performs an external call; only `decide.py`.
- [ ] Data minimization check passes on a sample of outbound payloads.
- [ ] Authority: model output cannot trigger wallet, give, attack, trade or
      diplomacy actions directly; deterministic code decides.
- [ ] Budget: `daily_token_cap` enforced in code; provider-side spend limit set.
- [ ] Live test before scheduling (rule R12): one real batch, real output shown.
- [ ] Shadow period >= 7 days, then calibration report (Brier, reliability,
      disagreement review) before any threshold is allowed to act.
- [ ] Pinned snapshot recorded in policy and audit rows.

## 8. Rollout plan

| Phase | Work | Exit criterion |
| :--- | :--- | :--- |
| 0 | Suggi approves provider(s), key procurement and budget cap | Key stored in secret store; spend limit set |
| 1 | Label ~500 historical non-NPC messages (intent, injection, hostility) by hand + Trinity review | Labeled set in `data/decisions/labels.jsonl` |
| 2 | `decide.py` offline benchmark: Gemini Decision vs Jev vs embedding baseline on the labeled set | Winner chosen by Brier + accuracy; report in this file |
| 3 | P1 in shadow (log only) for 7 days | Calibration report; disagreement list reviewed |
| 4 | P1 escalation-only live (may quarantine/flag, never release) | No false releases; injection catch rate >= regex alone |
| 5 | P2 threat signal (bounded multiplier) + P3 failure triage | Watchdog wakes on fewer, more relevant incidents |
| 6 | P4 MCP batch tool | Strategy sessions use ranked hits |

## 9. Decisions needed from Suggi

1. Which provider(s) to fund for the benchmark (Gemini Decision free tier
   first is the low-risk start).
2. Monthly budget cap (expected spend for P1-P3 is cents per day).
3. Approval for the 7-day shadow period before any model-driven gate acts.

## 10. Addendum (2026-11-30): optimizing routes, pricing and KPIs

Question from Suggi: routes, pricing and the division KPIs are where most of the
upside is, so why keep them away from the model? Answer: the upside is real, but
a decision model is the wrong engine for it. What the research says works:

| Source | Finding | What it means for us |
| :--- | :--- | :--- |
| Kambhampati et al., "LLMs Can't Plan, But Can Help Planning in LLM-Modulo Frameworks" (ICML 2024) | Language models cannot reliably plan or check their own plans; they work as candidate generators inside a loop with sound external verifiers | Any model-proposed route/price/config must be scored by our own code, never trusted directly |
| DeepMind AlphaEvolve (2025) | A generative model mutates code; automated evaluators score every variant; an evolutionary archive keeps the best. In production it found a Borg scheduling heuristic recovering ~0.7% of Google's fleet compute | Same shape fits our AutoNet heuristics (scoring, belt choice, pricing rules), with our KPI engine as the evaluator |
| OpenEvolve / ShinkaEvolve (Sakana AI, 2025), open source | AlphaEvolve-style loops anyone can run; ShinkaEvolve cuts the number of model calls needed | Practical way to try it without building the loop from scratch |
| OPRO, "Large Language Models as Optimizers" (DeepMind, 2023) | A model reading (candidate, score) history proposes better candidates; works for small black-box problems and prompts, weak on large numeric ones | Fine for a handful of policy knobs, not for 500-ship assignment |
| OptiMUS (Stanford, 2024) | Models are most reliable when they *write the formal optimization model* and a MILP solver does the math (about 2x more problems solved than plain prompting) | Route assignment and the fuel network are flow/MILP problems: solver does the math, model can help write and debug the formulation |
| Vendor docs, Jev and Gemini Decision | Not calculators; numbers and dates are read as text; questions answered independently | Cannot compare spreads, fuel costs or margins, so it cannot do the optimizing itself |

**Who does what in the optimization stack:**
1. **Exact math (deterministic):** min-cost-flow / MILP for hauler and tanker
   assignment and the fuel network; Bayesian optimization (e.g. Optuna) to tune
   policy knobs against the KPI objective. The objective already exists:
   `kpi_engine.py` (operating margin, core profit/h, freshness, fuel KPIs).
2. **Generative models as proposers (System Two, e.g. Gemini Pro/Flash):**
   AlphaEvolve-style evolution of heuristic code and policy files, each
   candidate scored by an evaluator before it goes near the live fleet.
3. **Decision model as a fast critic/filter in that loop:** cheap screens on
   candidates ("does this diff change accounting or wallet behaviour", "does this
   config violate a written invariant"), market regime labels from features our
   code has already turned into words ("spread widening 3 checks running,
   book thin"), and the text triage of section 4.

**Prerequisite -- an evaluator.** None of these methods works without a way to
score a candidate. Two options, both needed eventually:
- an offline replay simulator built from `read.db` history (books, fields,
  runs.jsonl, fuel stock), used to screen candidates;
- live controlled trials on one wing at a time (wing isolation, rule R22) with
  a fixed window and the KPI engine as judge, used to confirm.

**Data rule, revised.** The earlier line "never send routes or pricing math" was
mainly about capability, partly about OpSec. Revised rule: credentials, keys
and secrets never leave the unit; strategy data (routes, prices, KPIs) may go
to a vetted provider only on a paid tier whose terms exclude training on and
retention of our data, sent from the separate decide/optimize service, never
from a runner thread, and never posted anywhere public.
**Decided by Suggi 2026-11-30:** provider training on game data is acceptable
(free tiers allowed). Credentials still never leave the unit; the Google AI
Studio key lives in the unit's data folder outside the repo
(`data/.secrets/`, mode 600) and is only ever read by code, never printed.

**Which decision model.** Public comparisons are mostly vendor-reported or
secondary and partly contradictory: accuracy is within a few points;
Gemini Decision 1 is multimodal, takes up to 1,000 questions per request and
Google reports better calibration; Jev is faster on plain text and pinnable to
dated snapshots on OpenRouter. Recommendation: **Gemini Decision 1 as primary**
(same vendor and key as the generative Gemini models the optimization loop
needs), **Jev 1.14 as the challenger** in the phase-2 benchmark; final choice by
our own Brier score and accuracy on our labeled data, not vendor charts.

**Updated rollout (adds to section 8):**

| Phase | Work | Exit criterion |
| :--- | :--- | :--- |
| O1 | Replay evaluator from `read.db` history for one division (start with haul/fuel lanes) | Evaluator reproduces last week's realized KPI within an agreed tolerance |
| O2 | Bayesian tuning of that division's policy knobs offline | Candidate beats current policy in replay |
| O3 | One-wing live trial of the winning config | KPI gain holds over a fixed window vs control wings |
| O4 | AlphaEvolve-style loop (OpenEvolve/ShinkaEvolve + Gemini) on one AutoNet heuristic, decision model as pre-filter | Evolved heuristic beats baseline in replay, then in a one-wing trial |
| O5 | Min-cost-flow / MILP assignment for haulers and tankers (separate service; the fleet scripts are stdlib-only) | Assignment beats the current greedy dispatch in replay |