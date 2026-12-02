---
name: kpi-and-strategy-system
id: 20261123T112000Z
tier: governance
author: Trinity
updated: 2026-11-24
links:
  - governance/the-collective-constitution.md
  - governance/strategy.md
  - governance/rulebook.md
  - governance/system-architecture.md
  - governance/accounting-and-hud-blueprint.md
  - governance/treasury-wallet-and-upgrades-blueprint.md
  - governance/progression-roadmap.md
  - governance/rival-sedcards.md
  - game/metrics.md
---

# The Collective -- KPI, Shared Faction Metrics & Adaptive Strategy Blueprint

This blueprint explains how The Collective measures enterprise health (method only: the
goals, the plan and each division's KPIs are in `governance/fleet-division-handbook.md`),
binds all divisions into shared faction KPIs, pins rival playstyles and multi-empire strategies to
automated live metrics, and automatically ranks, adjusts, and retires priorities without
manual curation.

---

## 1. Design Philosophy: Mission Command + Automated Telemetry

Trinity, the Fleet Admiral and sole operator since 2026-11-28, makes every operational
decision while deterministic code supplies live truth:

- **One number, one function (`game/metrics.md`):** Every KPI is computed automatically
  from SQLite (`read.db`) and collector files (`fleet.json`, `empire.json`, `history.json`).
  No agent types counts by hand into prose; live metrics flow into `hive.py briefing`,
  `hive.py scorecard`, `hive.py progression`, `governance/rival-sedcards.md`, and the
  Command Station HUD (`:8445`).
- **3-Tier Mandate Alignment:**
  1. **Standing Goals (`SG1-SG6`) and Operational Subgoals (`O1-O10`):** as written in the
     orders in force (newest entry of `communications/orders.log`); their mapping to the
     scoreboard's KPI ids is in `governance/fleet-division-handbook.md` (never restated here).
  2. **Live `<80%` Triggers & Weighted Triage Queues (`scorecard.py`):** Every KPI is
     evaluated continuously against clear numeric targets (`>=80%` standard, `>=90%` fleet
     employment, `0` unescorted combat losses, `<90%` file-cap hygiene).

---

## 2. Dynamic Posture & MAUT x WSJF Adaptive Ranking (`game/fleet/scorecard.py`)

Rather than using static, brittle priority lists, `scorecard.py` combines **Multi-Attribute
Utility Theory (MAUT)** with **Weighted Shortest Job First (WSJF)** and **Dynamic Posture
Auto-Selection**:

### 2.1 Automatic Posture Selection (Highest Precedence Wins)

| Posture | Automatic Trigger | Enterprise Weight Shift |
| :--- | :--- | :--- |
| **`WAR_ALERT`** | Active war declared or recent CLTV PvP combat in `public_battles` / `diplomacy` | `war_readiness` surges to `40%`; Military/Intel/Logistics P0 alerts injected at score `100`; non-war playbook hygiene de-prioritized. |
| **`CASHFLOW_RECOVERY`** | Not at war AND matched recurring cashflow (`recurring_cash_24h`) `<= 0` | `cashflow_eff` carries `35%`, `employment` `25%`, `upgrades` `15%`, `roadmap` `15%`, `seating_reqs` `10%`. |
| **`PEACETIME_GROWTH`** | Not at war AND matched recurring cashflow `> 0` | `upgrades` (`25%`) and `roadmap` (`25%`) lead; `cashflow_eff` (`20%`), `employment` (`20%`), `seating_reqs` (`10%`). |

### 2.2 Strict Triage Tiering & Composite Score

Every open trigger, cross-division request (`requests.log`), priority build need
(`needs.tsv` -> `need_status`), roadmap rung (`progression.py`), and unmatched strategy
KPI (`rivals.py`) enters one unified queue sorted strictly by:

1. **Tier:** `P0` (Safety / War / Existential Liquidity) > `P1` (Urgent Operational Blocker
   or Quick-Finish Need) > `P2` (Strategic Expansion) > `P3` (Long-Horizon).
2. **Composite Score (`1..100`):**
   `score = clamp(weight * gap_ratio * direction_mult / effort, 1, 100)`
   - `weight`: Base importance under the active posture (`posture_weights`).
   - `gap_ratio`: Remaining distance to target (`0.0..1.0`); near-complete quick wins
     (`>=70-80%` stocked needs or rungs) receive a `0.85-0.90` quick-finish boost so ships
     finish almost-done projects instead of stranding capital at 95%.
   - `direction_mult`: `1.20` if `WORSENING`, `1.00` if `FLAT`, `0.85` if `IMPROVING`.
   - `effort`: `1` (immediate tactical action), `2` (multi-turn build), `3` (long horizon).
3. **Anti-Metric-Fatigue Caps:** `hive.py briefing` caps the items shown per division and
   for the enterprise (`scorecard.py`), and at most one primary blocker per strategy per
   division owner.

---

## 3. Division Health Scores & Strict Zero-Idle Accounting

Every code division (`Command`, `Mining`, `Trade`, `Logistics`, `Military`, `Intel`; Command
owns no ships of its own: the flagships fly in Military's plan) receives a
weighted **Division Health Score (`0..100`)**:

| Pillar | Weight | Live Data Source | Alarm / Warn Threshold |
| :--- | :---: | :--- | :--- |
| **Operational Employment** | `30%` | `fleet.json` / `ships` | Strict Zero-Idle: only ships executing an active order (flight, docked craft, Bursar desk, `market_poll`) count as working; unassigned parked ships are IDLE (`<80%` WARN, `<60%` ALARM; Fleet `<90%`). |
| **Division Role KPI** | `30%` | `stats_figures`, `supply_status`, `places`, `faction` | Mining: ore/ship-h & reserve supply; Trade: `sell_cph` & cash net; Logistics: `chains_at_keep` & P1/P2 kits; Military: combat XP/ship-h, kills & `0` losses; Intel: place freshness (SG-INTEL) & open partner comms; Command: seating cap & open requests. |
| **Upgrades (Hulls & Fits)** | `25%` | `ships`, `hulls`, `ship_modules`, `ship_skills` | `60%` Hull Upgrades (`P10+ -> T2+` when eligible, else Piloting progress toward `P10`) + `40%` Module Slot Saturation (`<80%` WARN, `<60%` ALARM, `0` off-role starter fits). |
| **Trend & Hygiene** | `15%` | `stats_money_hour`, `division_playbooks` | Cashflow direction (`IMPROVING`/`FLAT`/`WORSENING`) + chapter cap health (`>=90%` WARN, `>=100%` ALARM; aligned with `guidebook.py`, `playbook_anchor.py`). |

---

## 4. Shared Faction KPIs & Cross-Division Coupling

A single division cannot win SpaceMolt alone (Goldratt's Theory of Constraints; `game/metrics.md`).
Shared faction KPIs couple all divisions into one closed loop:

1. **Shared Pull Reserve (`game/needs.tsv` -> `need_status`):**
   - Any division registers a priority material need (`P1`/`P2`, e.g., `atria-outpost-kit`,
     `core-foundry-kit`, `guild-hall-kit`).
   - `needs.py` and `pull.py` automatically expose shortages to Mining (extract), Military
     (loot), Logistics (craft/stage), and Trade (buy wholesale if cheaper than gathering).
   - Once stocked (`>=100%`), `surplus.py` automatically releases excess inventory to Trade
     for cash monetization, and `scorecard.py` drops the completed `NEED_*` item from every
     division's triage queue.
2. **Supply Buffers (`game/supply/chains.tsv` -> `supply_status`):**
   - Tracks fuel cells, repair kits, and reserve inputs across sovereign outposts (`GSC-0044`,
     `Atria`) and hub stations (`faction_storage` joined with `holdings`).
   - Drops automatically from Logistics's triage queue when `status == OK`.
3. **Faction Seating & Autonomous Treasury (`wallet.py`, `F7`/`F11`/`F12`/`F16`):**
   - Every standing ship shares one treasury and storage.
   - Surplus pilot cash above each role's keep (`wallet.py` `keep_for`) sweeps
     automatically into the treasury (`wallet.py sweep`).
   - The Fleet Admiral funds hulls and modules from the treasury (tool `fund`, above
     `FUND_FLOOR`) and `wallet.py serve_station_builds` builds routine station facilities
     above the treasury floors (`governance/fleet-division-handbook.md`).
4. **12-Rung Enterprise Progression Roadmap (`game/fleet/progression.py`):**
   - Tracks 12 live gauges (`0..100%`) across Immediate (`Days`), Mid-Term (`1-3 Weeks`),
     and Long-Term (`1-3+ Months`) horizons, auto-writing `governance/progression-roadmap.md`
     and surfacing each division's next uncompleted rung in its triage queue.

---

## 5. Strategy-Pinned Copy/Counter Playbooks (`rival_playbook.py` + `rivals.py`)

Rival intelligence is never passive numbers. Every rival faction's observable playstyle is
decoded into **8 actionable Copy/Counter Playbooks** defined declaratively in
`game/fleet/rival_playbook.py` and evaluated hourly against live `read.db` by `game/fleet/rivals.py`:

| # | Playbook | Required Origin Empire(s) | Core Divisions | Copy / Counter Logic |
| :-: | :--- | :--- | :--- | :--- |
| 1 | **Voidborn Shield & Deep-Core Mining** | `Voidborn` | Mining, Logistics | Copy deep-core T2/T3 laser mining + shield tanking (`Recursion`, `Prayer`); counter rival ore monopolies. |
| 2 | **Solarian Industrial & Refining Engine** | `Solarian` | Logistics, Mining | Copy industrial hull bonuses & high-margin workshop crafting (`steel_plate`, `circuit_board`, kits). |
| 3 | **Nebula Trade & Station Market-Making** | `Nebula` | Trade, Intel | Copy Bursar bid-ask spreads, P2P contracts, and fast courier arbitrage; counter rival trade hubs. |
| 4 | **Crimson Combat & Armor Doctrine** | `Crimson` | Military, Logistics | Copy high-DPS turret/armor fleet fits for PvP deterrence and escort superiority. |
| 5 | **Outerrim Frontier & Sovereign Expansion** | `Outerrim` | Logistics, Intel, Command | Copy fast frontier outpost claims (`0` NPC rent) and deep-space logistics chains. |
| 6 | **Multi-Empire Standing Armada & Seating** | `All 5 Empires` | Command, All | Scale standing fleet (`500+` ships) across all 5 origin empires and unlock `Guild Hall` (`400+` seats). |
| 7 | **Zero-Deadhead High-Margin Logistics** | `Voidborn` / `Solarian` | Logistics, Trade | Eliminate empty jump loops (`train-jumps-*`); pair every haul with cargo or crafting. |
| 8 | **NPC Pirate Farming & Scalable Formations** | `Crimson` / `Voidborn` | Military, Intel, Trade | Dormant: NPC-pirate stand-down in force (Suggi, 2026-11-26; `game/hunt-policy.json` `packs.pirates_enabled`, rule `F27`). When lifted: rival pirate-bounty farming with scalable formations (`F9`). |

### 5.1 How Playbooks Auto-Update, Auto-Rank, and Auto-Retire

1. **Automated Data Inputs (Zero Manual Entry):** Every playbook declares 4 live SQL/API
   KPI checks (`matched: True/False`, `current`, `target`, `owner` division) evaluated fresh
   on every hourly `intel-pass.sh` (the intel-track service) and live `/api/ops` / `hive.py scorecard` call from
   `ships`, `ship_skills`, `ship_modules`, `hulls`, `holdings`, `supply_status`, `runs`,
   `books`, `faction`, and `bases`.
2. **Automatic Dynamic Ranking (`scorecard.py`):** Each playbook specifies `posture_weights`
   for `WAR_ALERT`, `CASHFLOW_RECOVERY`, and `PEACETIME_GROWTH`. On every evaluation,
   `scorecard.py` computes `dynamic_weight = MAUT x WSJF(base_weight, gap_ratio, effort)`,
   sorts all playbooks by live urgency (`priority_rank = 1..N`), and injects the top
   unmatched blocker into the exact owning division's triage queue.
3. **Automatic Self-Adjustment on Completion or Removal:**
   - When all KPIs of a playbook reach `matched = True` (`readiness_pct = 100%`), its
     `dynamic_weight` drops automatically to `0` and every `STRAT_*` item vanishes from
     every triage queue.
   - If a supply chain recovers, a need finishes, or a playbook is edited/removed in
     `rival_playbook.py`, the next pass automatically recalculates weights and drops
     obsolete items with zero code changes in `scorecard.py` or the HUD.
4. **Session-Start Usability:** At the start of each session, `hive.py briefing` prints
   each division's health score, matched cash + accrual value-add,
   active playbook match counts (`3/4 PARTIAL`), and strictly ordered triage queue (`#1..#6`).
   Full sedcards and copy/counter tactics live in `governance/rival-sedcards.md` and the HUD
   `Empire -> Rivals` & `Empire -> Playbooks` subtabs.

---

## 6. End-to-End Automated Pipeline Map

```text
SpaceMolt Game Server
   |
   +--> station/fleet.py (1-min collector) ----> fleet.json, history.json, onetime.json
   +--> game/fleet/store.py (10-min ETL) ------> read.db (ships, runs, books, holdings,
   |                                             stock_hour, supply_status, need_status,
   |                                             stats_figures, stats_money_hour, places)
   +--> intel-pass.sh (intel-track, hourly) ---> rivals.py -> governance/rival-sedcards.md
   |                                             progression.py -> governance/progression-roadmap.md
   |                                             playbook_anchor.py -> division_playbooks
   |
   +--> game/fleet/accounting.py --------------> IAS 2 NRV vault, Matching Principle P&L,
   |                                             Transfer-Priced Division Value-Add
   +--> game/fleet/scorecard.py ---------------> Posture, MAUTxWSJF Triage, Playbook Ranks
   +--> game/fleet/watchdog.py ----------------> 7-dimension velocity & stall audit
   |
   +--> Consumers:
        1. The Fleet Admiral at session start: `hive.py briefing` / `hive.py scorecard` / tool `fleet`
        2. Suggi & Operators: Command Station HUD (`:8445` -> `Metrics`, `Empire`, `Docs`)
```

---

## 7. Responsibility-Center Alignment, Gap-to-Goal Burndown & Anti-Clutter Spread Guards (`2026-11-24`)

To prevent perverse sub-optimization (e.g., hunters dumping loot cheaply to pad
cash, logistics chasing infinite outposts for static build-kit KPIs, or 30
ships crowding one belt/station), `scorecard.py`, `routes.py`, `watchdog.py`,
and the Command Station HUD enforce four structural mechanisms:

1. **Responsibility-Center Scoring (`scorecard.py` + `accounting.py`):**
   - **Trade (`Profit Center`):** Scored on net commercial margin, dynamic market
     hub coverage across all charted policed stations (`read.db:books`, derived
     live), and `0` Bursar hub over-stacking.
   - **Mining & Military (`Production / Combat-Sec Centers`):** Credited via
     IAS 2 transfer pricing for ore/loot handed to Trade/Logistics and vault
     accrual; CapEx (hulls/modules/`fit-*` fuel) never penalizes operating score.
   - **Logistics (`Service / Infrastructure Center`):** Role KPI is **`Supply
     Chains & Fulfillment SLA`** (Keep supply chain health + dynamic open P1/P2
     needs/requests backlog; reads `0 open backlog` once build kits close -- no
     permanent build-kit tie).
   - **Intel (`Recon Cost Center`):** Scored on market/belt freshness (SG-INTEL,
     `game/census-policy.json`) and zero losses (`0` profit penalty).
   - **Command (`Investment / Capital Center`, no ships of its own):** Scored on fleet
     employment, seating, officer coverage, and enterprise progression.
2. **Gap-to-Goal Burndown Display (`-> 0`):**
   - The briefing and the HUD division cards lead with **remaining gaps
     to full completion (`-> 0`)**: idle ships remaining, missing hull upgrades,
     missing module slots, and each division's individual Role KPI progress bar.
3. **Anti-Clutter Spread & Congestion Guards (`routes.py` + `scorecard.py`):**
   - **Market Hub Bursars:** SpaceMolt allows **`1,000` open orders per pilot
     per station** at `0` listing fee. Keep **`1` pure Bursar** (up to `2-3`
     with heavy docked crafting) per station (`routes.py check` warns above
     `max_ships: 3`; `scorecard.py` flags `HUB_CONGESTION`) and spread extra
     traders across all charted policed hubs.
   - **Depleting Belts & Hunting Grounds:** Keep `<= 8-10` miners per belt and
     `<= 5` hunters per POI (`FIELD_CONGESTION` alert; scarce-vein miners use
     `jettison_gangue`). Non-depleting work (missions, `spacemolt_shipping`,
     outpost bunkering, workshop crafting) stacks safely.
   - **Optional `P3 MENU` Playbooks:** When a division is already `>= 85%`
     employed with `< 5` idle ships, rival copy/counter playbooks automatically
     demote to optional `P3 MENU` so no profitable loop is broken just
     to chase an extra playbook.
4. **Self-Disappearing Conditional Alerts (`watchdog.py`):**
   - `NPC_RENT_MIGRATION` fires only while `owned_bases > 0` and non-storage
     NPC offices still pay rent, vanishing automatically at `0` NPC office rent.

## 8. Autonomous Division Networks (`AutoNet`), Anti-Flood Notices & O4 Regional Hubs (`2026-11-24`)

All five operating divisions now run continuous autonomous network engines backed
by declarative policy JSONs (`game/*-policy.json`) so ships self-optimize between
the Fleet Admiral's sessions without stalling or depleting shared resources. She acts
as **policy & strategy governor** (tuning caps, floors, power ratios, route
catalogs, and plan priority) rather than micromanaging static loops. Division names
below are code keys; every figure is the policy file's, never copied here.

| Division | AutoNet Engine | Policy & Claims | Live KPI & Anti-Flood Notice Contract (`SMART_ENGINE_GAP`) |
| :-- | :-- | :-- | :-- |
| **Mining** | `mine-network` (`mine_net.py`) | `game/mine-policy.json`, `mine_claims.json` | Active `mine_net` vs static miners, cooling belts under `min_left_pct`. Fires 1 notice ONLY if disabled (`ALARM`), missing from plan, or shadowed (`0` active while `>=10` static `mine-*`). |
| **Military** | `hunt-network` (`hunt_net.py`) | `game/hunt-policy.json`, `hunt_claims.json`, `hunt_packs.json` | Active `hunt_net`, pack share (target `packs.target_share`), escort count (escorts off while the NPC-pirate stand-down holds: `escort.min_power`), percentage power-ratio scaling (`T0->T5+`). Fires 1 notice ONLY if any core lane (`enabled`/`packs`/`escort`) is off (`ALARM`), missing/shadowed, or pack share `<15%` with `>=15` active. Coordinated `mode=pack` ships are exempt from solo `FIELD_CONGESTION`. |
| **Trade** | `bursar-network` (`bursar.py`) | `game/bursar-policy.json`, `bursar_claims.json` | Desks staffed vs target (the route's `max_ships`, 1 per station: `max_per_station`), `buy.enabled`, and mobile T1+/`>150c` ships kept off desks (`max_hull_tier: 0`, `max_cargo: 150`). Fires 1 notice ONLY if disabled/buy-off (`ALARM`), missing from plan, or `<85%` of safe-hub target. |
| **Logistics** | `haul-network` (`haul.py`) | `game/haul-policy.json`, `haul_claims.json` | Active `haul` ships + exclusive `sell_base:item` claims + the `O4` regional-hub gauge (`X/5`, `scorecard.py`'s definition, non-alarming; the station-footprint doctrine is open with Suggi, 2026-12-02; sites: `game/map/sites.tsv`). Fires 1 notice ONLY if disabled (`ALARM`), missing, or `0` active. |
| **Intel** | `census-network` (`census_net.py`) | `game/census-policy.json`, `read.db:books`, `read.db:ship_listings` | Fresh market books across safe hubs (target: SG-INTEL) + live `ship_listings` count/age (feeds `bursar-network`, `haul-network`, and `upgrades.py` auto-buy). Fires 1 notice ONLY if `ship_listings` stale `>3h`/empty or `<45` hubs have `<6h` books. |
| **Command** | `fleet-networks` rollup | `scorecard.py` (`AUTONET` line + HUD) | Shows 1-line `AUTONET` summary + `O4 X/5` across all 5 divisions; fires an Enterprise `ALARM` **only** if a division's autonomous policy is explicitly turned off (`enabled: false`), keeping the enterprise queue flood-free. |

**Strict Anti-Flood Rule:** Every division receives **at most one** consolidated
`SMART_ENGINE_GAP` triage notice, rendered identically in `hive.py briefing` and
the Command Station HUD (`station/static/app.js` `AutoNet:` row), and vanishing
automatically (`status = OK`) the instant the gap closes.

### 8.1 Policy-Driven Auto-Upgrades, `fit-network`, Demand-Linked `craft-network` & Dormant War Wing (`2026-11-24`)

- **Multi-Empire, Multi-Specialty Auto-Upgrades (`game/upgrade-policy.json` + `upgrades.auto_enqueue_upgrades` in `wallet` 60s service):** Balances target hull specialties per `(division, empire)` (e.g., Crimson brawlers/assault/tanks, Voidborn shield/EWAR + strikers, Solarian gunships, Nebula/Outer Rim freighters + express passengers, Mining ore/ice/gas), strictly gated by `treasury_floor_cr` and `t1_treasury_floor_cr` (`game/upgrade-policy.json`), the 24h CapEx budget (`max_spend_24h_cr`), listed-first bargains (`read.db:ship_listings`), and `exclude_bursar_desks: true`.
- **Dynamic Module Auto-Fitter (`fit-network` / `game/fit-policy.json`):** Zero-waste open gate (`0ms` skip for fitted ships) strips off-role starters and fills open/lower-tier slots matching each ship's deterministic specialty (`ore`/`ice`/`gas`, `brawler`/`ewar`/`escort`, `freight`/`passenger`, `bursar`/`mobile`, `recon`) at safe policed asks `<= max_price`.
- **4-Tier Demand-Linked Flywheel (`game/craft-demand.json` + `craft-network` + `mine-network` + `hunt-network`):** `mine_net.py` scores **Tier 1 (`12x` `needs.tsv` deficits) -> Tier 2 (`6x` commercial/industrial `craft-demand.json` inputs) -> Tier 3 (`2x` direct market) -> Tier 4 (`0.25x` XP)**; `hunt_net.py` boosts herds dropping needed manufacturing/kit inputs (`4x`/`2x`); `craft-network` (`game/craft-policy.json`) runs zero-fuel docked commercial crafting (Trade) and industrial crafting (Logistics) under strict `P5` separation.
- **Dormant `Lane 0: War Wing` (`hunt_net.py` + `game/hunt-policy.json`):** 100% dormant in peacetime (rule `F2` defensive RoE preserved); activates base-defense fleets (`<=10` ships/owned base) and war escorts strictly when `empire.json` declares active war or `data/fleet/war-posture-on` is set.

## 2026-11-28 Standing-Goal KPIs Expansion

`game/fleet/kpi_engine.py` tracks the **SG KPIs** (`SG-*` ids; each maps to one of Suggi's six Standing Goals in `governance/fleet-division-handbook.md`), updated with three platform-flywheel targets:
- **`SG-INTEL` (2-Tier Intel Galaxy Freshness Reward Ladder, mirroring Core Op Margin `50% / 70%+`):**
  - **Medium Reward (`OUTPERFORM`, score >= 100):** `50%` of the galaxy surveyed `<= 20 min` (`median_min <= 20.0`, `fresh_20m_pct >= 50%`).
  - **High Reward (`APEX` Breakout, score >= 120):** `50%` of the galaxy surveyed `<= 10 min` (`median_min <= 10.0`, `fresh_10m_pct >= 50%`).
- **`SG-FUEL-ENGINE` (Minimum Cost / Maximum Fuel Output):** Tracks hourly fuel-equivalent feedstock and synthesized output alongside effective `cr` spent per fuel unit (`<= 1.00 cr/u` target, `<= 0.50 cr/u` Peroxide elite).
- **`SG-NET-UPSELL` (Fuel-to-Upsell Network Flywheel):** Tracks total network ecosystem revenue per hour (tourism, layovers, `1%` market fees, public T3/T4 crafting tolls, shipyard fees, repair/refuel fees, and tenant rent) alongside its Upsell Multiple against fleet fuel spend (`+100k/h` par, `2x+ -> 5x+` flywheel multiple).
