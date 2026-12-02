---
name: progression-roadmap
id: 20261122T212751Z
tier: governance
author: Trinity
links:
  - governance/the-collective-constitution.md
  - governance/strategy.md
  - governance/system-architecture.md
  - governance/knowledge-and-memory-loop.md
---

# The Collective -- Enterprise Progression Guide & Milestone Chronicle

Living strategic progression manual for The Collective (`[CLTV]`), tracking:
1. **Where we came from:** verified daily, weekly, and monthly milestones since
   Founding (`2026-11-14`).
2. **Where we stand right now:** live Consolidated Enterprise Value, fleet
   readiness, territory, and rate-limiting bottlenecks.
3. **Where we are going:** the three-horizon progression ladder (**Immediate Days ->
   Mid-Term Weeks -> Long-Term Months**) mapped to Suggi's six Standing Goals
   (`SG1-SG6`, the orders in force) and the phases of the business plan
   (`governance/fleet-division-handbook.md`).

The conceptual architecture below is human/architect-curated; the live metrics,
12-rung completion bars, milestone unlocks, and weekly/monthly financial ledgers
between the `PROGRESSION-AUTO` markers are refreshed automatically every hour by
`game/fleet/progression.py` (and served live at `/api/progression` on the
Command Station HUD under `Docs -> Progression`).

## 1. The Three Strategic Horizons

| Horizon | Core Objective | Standing Goals & Rules | Key Unlock |
| :-- | :-- | :-- | :-- |
| **Horizon 1: Days (Now)** | The chain running end to end without attention: 24h core operating profit above zero, then a 50% margin; the resort stocked from our own production; public fuel toward 1 cr/u; treasury above its floors; T2 hulls by wing as the upgrade policy allows. | `SG2`, `SG3`, `SG4`, `F8`, `F17`, `F37` | Self-paying fleet, stocked venues, cheap public fuel. |
| **Horizon 2: Weeks (1-3 Weeks)** | Station #2 (`Lanternwick`), outposts #4-#8 and ranches at the chosen sites of `game/map/sites.tsv`; T2 hulls and T3 modules across wings; rival capability gaps closed (wormhole routing, owned ranches, in-space refuelling, escorted mining). | `SG1`, `SG3`, `SG4`, `SG5`, `F11`, `F33`, `F39` | Twin capital, self-feeding outpost supply chains, regional market-making. |
| **Horizon 3: Months (1-3+ Months)** | Stations #3-#5 and the gate network; T3+ hulls and the Tier-5 Mobile Base (`F10`); the second 500 ships (1,000 seats); contention for galactic #1. | `SG1`-`SG6`, `F10`, `F16` | 5-station utility network, 1,000-ship economy, mobile flagship city. |

## 2. Live Progression Gauges, Milestones & Period Ledgers

<!-- PROGRESSION-AUTO:BEGIN -->

### Live Enterprise Snapshot (Auto-Updated by `progression.py`)

| Metric | Live Value | Strategic Context |
| :--- | :--- | :--- |
| Campaign Day | Day 19 (since 2026-11-14) | Staggered 6-agent 6h autonomous cycle |
| Consolidated Enterprise Value | 57,008,047 cr | 8,435,445 cr purse (104,401 treasury) + 15,158,131 vault + 25,570,000 facilities + 7,844,471 hulls |
| Faction Seating & Standing Fleet | 500 / 500 (100.0%, cap 500) | 500 seated of 500 standing ships (0 open in current cap; 0 awaiting cap upgrades) -- solarian 143, nebula 139, outerrim 91, crimson 77, voidborn 50 |
| Hull Modernization | 247 / 500 upgraded (49.4%) | 253 T0 starter hulls left (247 T1, 0 T2+); 302 pilots P10+ (max P16) |
| Module Fit Saturation (T2-T5) | 320 / 500 ships (64.0%) | 180 ships unfitted; 514 / 2025 potential slots (25.4%; 511 empty slots) |
| Territory & Exploration | 3 / 8 outposts, 1 / 5 stations | 535 / 535 galaxy systems charted |

### Strategic Rung Progress Across Horizons (Days -> Weeks -> Months)

| Horizon | Orders | Strategic Rung | Progress | Current State | Primary Rate-Limiting Step |
| :--- | :--- | :--- | ---: | :--- | :--- |
| Days (Now) | `G5, O7` | Full Galaxy Reconnaissance & Freshness Net | 100.0% | 535 / 535 systems charted (0 remaining) | All systems charted; maintain <3h market/belt freshness while trimming redundant census fuel |
| Days (Now) | `G4, O1, O3` | Enterprise Steady Cashflow Flip & Zero Empty Jump Burn | 100.0% | 1h -399029 cr/h | 24h -42984 cr/h | 100.0% productive flight-h | 0.0 ship-h/24h on jump loops (shift idle hulls to home-empire extraction, missions & zero-fuel crafting) |
| Days (Now) | `G2, O2` | First Tier-2 Hulls & Empire-Matched Fleet Upgrades | 32.0% | 0 T2+ active (247 T1, 253 T0 left) | 164 P10+ on T0 (302 P10+ total) | Resonance Miner 0% | Recursion 0% (164 P10+ pilots still on T0 (302 P10+ total)) |
| Days (Now) | `G3, O4` | Frontier Outpost #2 (Strategic Footprint Anchor) | 100.0% | 3 / 8 outposts active | next outpost kit 0.0% stocked | No active outpost_kit need registered |
| Weeks (1-3w) | `G2, O5` | Faction Seating (500 / 500 Fleet, 100.0%, Cap 500) | 100.0% | 500 / 500 seated (100.0%, cap 500, 0 open now) | 0 standing ships awaiting future cap upgrades | 0 open seat(s) in current 500 cap | next cap facility: Grand Recruitment Bureau (1,000) (0% stocked; needs cap upgrade facility) |
| Weeks (1-3w) | `G2, O2` | Fleet Hull Modernization & T2-T5 Module Fit Saturation | 44.4% | 247/500 hulls upgraded (253 T0 left) | 320/500 ships T2+ fitted (180 unfitted; 514/2025 slots = 25.4%) | 180 ships still unfitted (511 empty slots; 1511 slots below T2) | 164 P10+ pilots still on T0 (302 P10+ total) |
| Weeks (1-3w) | `G3, O4` | Maximal Footprint Outpost Network (Up to 8 Outposts) | 37.5% | 3 / 8 faction outposts active (5 open outpost slots) | 5 outpost slot(s) open; prioritize widest effective reach across multi-empire extraction & trade corridors |
| Weeks (1-3w) | `G4, O3` | Station Bursar Market-Making & Bottleneck Contract Desk | 100.0% | 10 contract(s) logged in contracts.log | Expand automated Bursar buy-bids & escrow volume across Nebula, Solarian, Outer Rim & Crimson capitals |
| Months (1-3m) | `G3, O4` | Sovereign Player Stations (Up to 5 Stations) | 20.0% | 1 / 5 stations | Foundry 84.9% | Core 0.0% | Purse 8.44M / 43M cr | short: anchor_plate 118,695, alloy_scale 53,622, foil_scale 37,449, silicon_ore 28,509, ferrous_nodule | fee 38,000,000 cr |
| Months (1-3m) | `G2, O5` | Multi-Empire Standing Fleet Consolidation (500 Ships) | 100.0% | 500 / 500 standing ships across 5 empires | 500 / 500 seated (100.0%, cap 500) | Fill 0 open seats in 500 cap & scale regional T2 corridors |
| Months (1-3m) | `G2, O2` | Passenger Lines, Tier-3/4 Capital Ships & Tier-5 Mobile City | 48.7% | Transit Lounge 98% | Max Piloting 16/50 | 0 at P20+ | 0 T3+ hulls | short: silicon_ore 68 | fee 500,000 cr |
| Months (1-3m) | `G1-G5, O1-O9` | Top-3 Galactic Faction Supremacy | 11.4% | EV 57.01M cr | Live ranks: #3 members, #6 dmg, #12 fac, #23 wealth | Compounding empire-matched T2/T3 fleet throughput & sovereign stations (top rival 9.6B cr) |

### Verified Milestone Chronicle

| Date (UTC) | Phase | Milestone | Verified Outcome |
| :--- | :--- | :--- | :--- |
| `2026-11-14` | Day 1 -- Founding | Constitution, 6-Division Charter & Five Admirals Born | The Collective [CLTV] chartered; Unity (Fleet Admiral) + Zero, Mercury, Apollo, Apophis, and Oracle initialized inside sealed gVisor unit. |
| `2026-11-15` | Day 2 -- Early Fleet | Initial Fleet Deployed (5 -> 50 Ships) & First Profitable Creature Hunts | Setpoint engine + container gate proven; starter missions (~22k cr/pilot) and early creature-good hunting established initial working capital. |
| `2026-11-16` | Day 3 -- Core Armada | 246-Ship Voidborn Armada, SQLite Warehouse & First Outpost (GSC-0044) | Scaled to 246 specialized ships (6 Cmd, 60 Min, 40 Trd, 40 Log, 70 Mil, 30 Int); store.py live.db->read.db pipeline & CLTV Outpost GSC-0044 built. |
| `2026-11-17` | Day 4 -- Faction & T1 | 100-Seat Offices, First Tier-1 Liminal Miner & 490+ Systems Mapped | Hiring Board + Recruitment Desk unlocked 100 faction seats; first Tier-1 Voidborn Liminal commissioned; declarative plan.py & supply chains live. |
| `2026-11-18` | Day 5 -- Lean Brain | Capped Versioned Guidebooks & Auto-Generated SQL Handbook | Monolithic guidebooks split into 6-8 capped chapters mirrored into doc_versions; game/handbook.md auto-generated from live store schema. |
| `2026-11-21` | Day 8 -- Pull Reserve | Shared Needs Register (needs.tsv) & Synchronous Admiral Self-Build | Priority-ordered pull reserve (needs.tsv -> need_status) unified division material targets; Admirals gained 1-call synchronous runner/script builds. |
| `2026-11-22` | Day 9 -- Enterprise Era | Constitution v9, 3-Tier Mandate (G1-G5 / O1-O9), 200 Seats & 506/506 Galaxy | Recruitment Center raised cap to 200; 506/506 galaxy charted; T3 lasers & Shield Booster II proven; 3-Tier Orders & multi-empire standing fleet launched. |
| `2026-12-02` | Live Auto-Unlock | Plan-500 Multi-Empire Standing Armada Active (500 Ships) | 500 standing ships across 5 empires (solarian 143, nebula 139, outerrim 91, crimson 77, voidborn 50). |
| `2026-12-02` | Live Auto-Unlock | Second Frontier Outpost Established | 3 outposts active in empire.json. |
| `2026-12-02` | Live Auto-Unlock | First Sovereign Player Station Built | 1 sovereign station(s) active in empire.json. |
| `2026-12-02` | Live Auto-Unlock | 100% Standing Armada Seated in [CLTV] | All 500 standing ships seated inside [CLTV]. |

### Rolling Weekly Performance Ledger (Bounded to Last 12 Weeks)

| ISO Week | Date Span | Active Hours | Steady Income | Operating Costs | Steady Net | Paid-Once Net | Peak Purse |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `2026-W48` | `2026-11-30..2026-12-02` | 52 | 14,271,253 cr | 10,773,237 cr | +3498016 cr | -392343 cr | 9,576,984 cr |
| `2026-W47` | `2026-11-23..2026-11-29` | 168 | 44,423,241 cr | 48,947,357 cr | -4524116 cr | +28723892 cr | 22,563,634 cr |
| `2026-W46` | `2026-11-16..2026-11-22` | 76 | 5,700,253 cr | 5,532,119 cr | +168134 cr | +7490125 cr | 11,713,687 cr |

### Rolling Monthly Performance Ledger (Bounded to Last 12 Months)

| Month | Date Span | Active Hours | Steady Income | Operating Costs | Steady Net | Paid-Once Net | Peak Purse |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `2026-12` | `2026-12-01..2026-12-02` | 28 | 6,247,312 cr | 5,878,261 cr | +369051 cr | +125200 cr | 9,576,984 cr |
| `2026-11` | `2026-11-16..2026-11-30` | 268 | 58,147,435 cr | 59,374,452 cr | -1227017 cr | +35696474 cr | 22,563,634 cr |

*Last live refresh: 2026-12-02 04:56 UTC (`game/fleet/progression.py`)*

<!-- PROGRESSION-AUTO:END -->
