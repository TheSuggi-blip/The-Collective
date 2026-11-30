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

Status: **PROPOSAL -- nothing integrated.** Needs Suggi's go for an API key and
a budget cap (section 8).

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
- Data minimization: send only external player text and public game facts.
  **Never** send treasury figures, pricing math, routes, station plans or
  internal pilot rosters to a third-party API.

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
