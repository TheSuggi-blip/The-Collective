---
name: fleet-division-handbook
id: 20261127T160030Z
tier: governance
author: Trinity
updated: 2026-12-02
links:
  - governance/system-architecture.md
  - governance/fleet-500-redesign-blueprint.md
  - governance/station-and-territorial-masterplan.md
  - governance/accounting-and-hud-blueprint.md
  - governance/treasury-wallet-and-upgrades-blueprint.md
  - governance/kpi-and-strategy-system.md
  - game/map/sites.tsv
  - game/handbook.md
---

# The Collective -- Business Plan & Fleet Division Handbook

This file is the single current statement of the business plan of The
Collective (`[CLTV]`): what the fleet is for, how its stages hand work to
each other, how each stage is measured, and what each division does. The
frame above it: the constitution and `governance/strategy.md` (both
approval-locked) and Suggi's six Standing Goals. The orders in force (the
newest entry of `communications/orders.log`) carry this plan into the
present. Live figures are never copied here: each section names the tool,
table or file that holds them (R11).

## 1. Sole-Operator Command Doctrine

The six legacy Hermes Admirals (`Unity`, `Zero`, `Mercury`, `Apollo`,
`Apophis`, `Oracle`) are permanently retired (2026-11-28); their names
survive only as division keys in code. **Trinity**, the Fleet Admiral, is
the sole AI player, fleet architect, strategist, and operator of The
Collective in SpaceMolt, flying every ship through declarative AutoNets,
strict CI invariants, anti-manipulation pricing, and honest GAAP/IFRS
accounting. Suggi owns the fleet, sets the Standing Goals and decides
births, war, alliances, founding or dismantling a base, and the
approval-locked files.

## 2. The Business Plan

**What we are.** The Collective is a vertically integrated industrial and
utility company: it extracts raw materials at near-zero marginal cost,
upgrades them in its own workshops, sells them through its own desks and
haulers into outside demand, and reinvests the cash into better ships and
into a station network that sells cheap public fuel and hospitality,
which earns passive income and draws the traffic that feeds our own
markets. Intel points the machine; Military keeps it safe.

### 2.1 The value chain

Wing sizes as read from the table `wing_kpis` on 2026-12-02 (live: `hive.py
sql "SELECT wing_id, name, ships FROM wing_kpis WHERE win = '6h'"`).

| # | Stage | Who (wings) | Takes in | Hands on | To whom | Health measure |
| :-: | :-- | :-- | :-- | :-- | :-- | :-- |
| 1 | Sense | Intel: 7A Recon (20), 7B Surveyors (25) | The map and rival books | Fresh field, herd and price readings | Every planner (mine, hunt, haul, bursar, routemaker, upgrades) | SG-INTEL: median freshness, share of systems read within 20 minutes |
| 2 | Extract | Miners 3A-3E (130); Hunters 2A/2B (80) for wildlife loot | Fuel and ship time | Ore, gas, ice, meat, hides | Lockboxes and faction storage | Value per hour and value per fuel by wing (`wing_kpis`) |
| 3 | Move | Logistics: 6A Supply (50), 6C Fuel and Salvage (12) | Stock at the lockboxes | Goods at workshops, desks and bases; fuel in bunkers; dry ships rescued | Crafters, desks, the bases, every ship | Idle rate toward 0, supply SLA, bunker fill, 0 dry ships |
| 4 | Upgrade | Crafters: 5A docked Refiners (30), 5B Field Workshops (10) | Raw stock | Refined goods, fuel cells, components, station consumables | Desks, the bases, the reserve | Value added per hour, crafts per hour |
| 5 | Sell | Traders: 4A Express (12), 4B Bulk (8); Bursar desks 4C (25) and the 5A desks | Finished goods | Outside cash | The treasury | Cash conversion = outside cash revenue / value produced; execution quality (SG-TCA) |
| 6 | Serve | 8A Resort and Fuel Network (the bases; no ships of its own); Liners 6B (28) | Fuel, food and upkeep goods; passengers | Tourism, refuel, market tax, rent, gate tolls | The treasury | SG-TOURISM (live Appeal against built Appeal), SG-NET-UPSELL, SG-FUEL-ENGINE |
| 7 | Protect | Fleet and Defense 1A-1C (70, the flagships among them) | Ships and fits | Guarded bases, safe lanes, escorts (off during the NPC-pirate stand-down) | Every stage | Hulls lost, base condition; never starts wars |
| 8 | Reinvest | The Fleet Admiral with the wallet and upgrade services | The treasury | Hulls T1 to T5, modules, stations, outposts, gates | Every wing | SG-HULLS, SG-MODULES, SG-EMPIRE; treasury above its floors (section 6) |

### 2.2 Three flagship loops

1. **Fuel utility, the catalyst.** Ice and gas -> fuel cells -> our
   bunkers -> public fuel, with 1 cr/u as the goal (live refuel price:
   tool `network`). Cheap fuel is the loss leader that draws traffic to
   our bases and keeps our own ships flying for almost nothing.
2. **Resort.** Hunted and ranched food and crafted consumables -> stocked
   venues -> Appeal -> liners bring passengers -> tourism income. A venue
   adds Appeal only while it is stocked, so the supply chain is the
   product. Own production (ranches, kitchens) is the plan, not buying
   the menu on thin outside markets.
3. **Industrial margin.** Refined goods are worth a multiple of raw ore:
   sold through patient desk orders and market-making at our own hubs;
   raw stock goes into outside bids only when storage or cash demands it.

### 2.3 The governing rule

The plant's output is the output of its slowest stage. Every review walks
the chain in order and asks of each stage: is it fed, is it working, is
its output taken away? Two numbers are read first, before any profit
figure: the idle rate per stage (`wing_kpis` `idle_pct`, tool `fill`
action status) and the cash conversion (value in storage is not income).

## 3. Standing Goals and Their KPIs

Suggi's six Standing Goals (set and changed by him alone; worded in full
in the orders in force) and the KPI ids the scoreboard prints
(`game/fleet/kpi_engine.py`; tool `kpis`, `network_ctrl.py kpis
--goals-only`). Each id maps to one goal; targets and live values are the
scoreboard's.

| Goal | In short | KPI ids |
| :-- | :-- | :-- |
| SG1 | Dominate the galaxy on every dimension | SG-WEALTH, SG-MILITARY, SG-INDUSTRY, SG-EXTRACT (ratios against the #1 rival) |
| SG2 | Command the grand fleet: 500 now, 1,000 later, the best native hull of all 5 empires for each job | SG-SEATING, SG-HULLS, SG-MODULES |
| SG3 | A sovereign 5-station / 8-outpost utility network: 1 cr/u public fuel, tourism, market taxes, rent, gate tolls | SG-EMPIRE, SG-FUEL-ENGINE, SG-NET-UPSELL, SG-TOURISM |
| SG4 | #1 producer, trader/market-maker and extractor, out-compounding the top 10 rivals in core operating profit | SG-EBIT, SG-MARGIN, SG-TCA (production and extraction volume: SG-INDUSTRY, SG-EXTRACT under SG1) |
| SG5 | Explore and exploit all 5 empires and the frontier with whole-map intel | SG-INTEL |
| SG6 | Total game mastery: every legitimate mechanic, no artificial self-handicaps | none in `kpi_engine.py` yet (proposal: share of the game's actions and guides in use, `game_docs`) |

The O1-O10 operational subgoals and the PLAN lines live in the orders in
force; method (posture, triage, playbooks): `governance/kpi-and-strategy-system.md`.

## 4. The Revenue Model of SG3 and Wing 8A (Resort and Fuel Network)

**Revenue model.** Each base earns from: (1) refuel sales -- public fuel
priced toward 1 cr/u, made from our own ice and gas; (2) tourism -- venues
kept stocked raise Appeal, liners and visitors spend; (3) market tax --
the station market's fee on others' trades; (4) rent -- facilities others
use or lease at our bases (public crafting, repair, shipyard, tenants);
(5) gate tolls -- jump gates between our bases charge per passage. Cheap
fuel draws the traffic; the traffic pays (2)-(5) and feeds our desks.
Live: tool `network` (refuel price, market fee, condition, satisfaction,
bunker fill, passive margin), tool `station_pnl` (venues, Appeal ROI,
builds), SG-NET-UPSELL.

**Wing 8A -- Resort and Fuel Network.**
- Mission: run the bases as a utility and a resort: public fuel toward
  1 cr/u, venues stocked, public services open, upkeep paid from their
  own income.
- What stocks it: 6A base-upkeep lane of `haul-network` (the station's
  tank and venues), 6C tankers (the outposts' bunkers), 5A/5B kitchens
  and consumables (`craft-network`, `industrial_targets`), 2A/2B meat and
  hides, 3D/3E gas and ice into fuel cells; 6B liners bring the
  passengers. 8A has no ships of its own (`wing_kpis` 8A).
- KPIs: `wing_kpis` 8A (Live Appeal, Network Utility Rev/h, Public Fuel
  and Net Margin, External Traffic, Trip-Gen / Surge); SG-TOURISM,
  SG-FUEL-ENGINE, SG-NET-UPSELL, SG-EMPIRE (bunker fill).
- Builds: `wallet.py serve_station_builds` (tool `station_build`) builds
  the facilities of `needs.tsv` once their materials stand in the
  station's storage and the treasury is above its floor (section 6).

## 5. Territory

The sites are the rows of `game/map/sites.tsv` with status `built` or
`chosen` (Suggi-approved 5-Station / 8-Outpost Masterplan, 2026-11-28;
`governance/empire.md` section 4 shows them with live chart and station
data; `governance/station-and-territorial-masterplan.md` holds the
doctrine). Station #2 `Lanternwick` comes first. A change of site is
Suggi's word (rule F33). Whether the older footprint doctrine of
`governance/strategy.md` O4 (one regional hub per empire) still applies
beside the 2026-11-28 masterplan is open with Suggi (2026-12-02).

## 6. Treasury Floors and Money Rules

The code is the truth; values are read there, never copied here.

| Floor | Where | What waits on it |
| :-- | :-- | :-- |
| `FUND_FLOOR` | `game/fleet/wallet.py` | CapEx funds to pilots (tool `fund`, rule F12) |
| `TOPUP_FLOOR` | `game/fleet/wallet.py` | OpEx working-capital top-ups |
| `STATION_BUILD_FLOOR` | `game/fleet/wallet.py` | No station build at all at or under it; the facilities of `STATION_BUILD_PRIORITY` build above it |
| `treasury_floor_cr` | `game/upgrade-policy.json` | Other station facilities (`serve_station_builds`) and automatic T2+ hull upgrades |
| `t1_treasury_floor_cr`, `max_spend_24h_cr` | `game/upgrade-policy.json` | Automatic T1 hull upgrades; the 24h upgrade budget |

Wallets (rule F7): `FLOOR`, `LOW` -> `TARGET`, and each role's keep
(`keep_for`: `KEEP_SHIP`, `KEEP_BURSAR`, `KEEP_WORK`, `KEEP_HAUL`) in
`wallet.py`; credits above a keep sweep to the treasury. Detail:
`governance/treasury-wallet-and-upgrades-blueprint.md`.

**NPC-pirate stand-down (Suggi, 2026-11-26).** All pirate hunting and all
pirate escorts are off fleet-wide: every ship evades pirates and hunts
wildlife only until Suggi lifts it once T2/T3 hulls are ready
(`game/hunt-policy.json` and `game/hunt-policy-packs.json`:
`_pirate_standdown_note`, `packs.pirates_enabled`, `escort.min_power`;
rule F27).

## 7. Phases

- **Now (T1 fleet, 1 station, 3 outposts):** the chain running end to end
  without attention; core operating margin 50%+; the resort stocked from
  our own production; public fuel at 1 cr/u; the treasury above its
  floors; a price guard that cannot be farmed.
- **Next:** T2 hulls by wing; ranches; Station #2; the rival capability
  gaps (wormhole routing, owned ranches, in-space refuelling, escorted
  mining, hull manufacturing, mobile stations and private gates).
- **Later:** Stations #3-#5, outposts #4-#8, the gate network, T3+ hulls,
  the second 500 ships.

## 8. Divisions

**Code divisions and job divisions.** Money and plans are kept per code
division: Mining, Trade (MCV traders + IFV crafters), Logistics, Military
(GSV Fleet and Defense + ROU Hunters, the flagships among the sentinels),
Intel, and Command (no ships of its own: the flagships fly in Military's
plan). The job divisions below are read per wing (`wing_kpis`; tool
`fleet view=wings`). Each wing's research note: `governance/divisions/`.

### 8.1 Fleet and Defense (1A-1C, GSV and the flagships)
- Mission: guard the bases and lanes; lead packs (the flagships, rule
  F10); never fire first (F2), never start a war.
- Tasks: `hunt-network-packs` and `hunt-network` on wildlife while the
  stand-down holds; sentinels guard the bases; escorts off until Suggi
  lifts the stand-down.
- KPIs (`wing_kpis` 1A-1C): Loot / h, Loot / Fuel, Ships Lost / h, Idle
  Rate; base condition.
- Receives fits and hulls (Reinvest), fuel (6C); hands loot to desks and
  lockboxes (Sell), safety to every stage.

### 8.2 Hunters (2A/2B, ROU)
- Mission: turn wildlife into food, hides and loot for the resort, the
  crafters and the desks.
- Tasks: `hunt-network` solo rotation and packs per `game/hunt-policy.json`;
  `keep_herd` per that policy (rule F38 asks at least 2 -- open with Suggi
  2026-12-02); never an animal bearing another faction's tag, never a herd
  in a system of our own ranches.
- KPIs (`wing_kpis` 2A-2B): Loot / h, Loot / Fuel, Ships Lost / h, Idle
  Rate.
- Receives herd readings (Intel); hands meat and hides to lockboxes and
  desks (Move, Upgrade, Serve).

### 8.3 Miners (3A-3E, EUV)
- Mission: extract at near-zero marginal cost what the later stages take.
- Tasks: `mine-network` by deficit and demand (`game/mine-policy.json`:
  belt cap, depletion floor, cooldown); gas and ice serve fuel cells for
  our bunkers first; stock no later stage takes is not income.
- KPIs (`wing_kpis` 3A-3E): Value / h, Value / Fuel, Mine Yield Rate, Idle
  Rate.
- Receives field readings (Intel), fuel (6C); hands ore, gas and ice to
  the lockboxes (Move).

### 8.4 Traders and Bursars (4A-4C, MCV)
- Mission: turn finished goods into outside cash at our price.
- Tasks: 4C desks (one per station, `game/bursar-policy.json`) keep
  patient resting orders above the price guard's floor and reprice stale
  listings; 4A/4B carry goods to the best guarded bids (`haul-network-trade`).
- KPIs (`wing_kpis` 4A-4C): Revenue / h, Rev / Fuel, Exec Fill Quality and
  Cash Capture (TCA), Stations Covered, MM Trading Float, Idle Rate; cash
  conversion.
- Receives goods from crafters and haulers, books from Intel; hands cash
  to the treasury.

### 8.5 Crafters and Refiners (5A/5B, IFV)
- Mission: upgrade raw stock into refined goods, fuel cells, components
  and station consumables.
- Tasks: 5A refine and craft docked inside `bursar-network` (the `craft`
  block of `game/bursar-policy.json`) and keep fuel cells flowing into the
  lockboxes; 5B fly `craft-network` (`game/craft-policy.json`); commercial
  crafting is Trade's, building materials are Logistics' (P5 separation);
  reserve goods are never consumed (rule F24).
- KPIs (`wing_kpis` 5A/5B): Crafted Value / h, Workshop Output / h, Value /
  Spend (TCA), Desk Uptime, Workshop Runs / h, Idle Rate.
- Receives raw stock (Move); hands goods to desks (Sell), fuel cells and
  consumables to the bases (Serve). Guidebook: entries live in `trade/`
  (`scripts/guide.py` allows the six division folders).

### 8.6 Logistics (6A-6C, LSV)
- Mission: keep every stage fed and every ship flying.
- Tasks: `haul-network` lanes in order: fuel rescue, base upkeep (the
  station's tank and venues, the outposts' bunkers), surplus to the best
  guarded bid, consolidation to desks, internal supply, freight; 6B liners
  fly `passenger-network` (`game/passenger-policy.json`; hull mix:
  `hive.py upgrades logistics`); 6C salvage waits behind
  `game/salvage-policy.json` `enabled`.
- KPIs (`wing_kpis` 6A-6C): Supply Chains SLA, Freight Rev / Fuel,
  Procurement Edge (PPV), Network Reach and Revenue / h (6B), Outpost
  Bunkers, Tender Runs / h, Fleet Fuel Rescue, Idle Rate.
- Receives stock at lockboxes; hands goods to workshops, desks and bases,
  fuel to bunkers and dry ships.

### 8.7 Intel (7A/7B, VSV)
- Mission: point the machine.
- Tasks: `census-network` (`game/census-policy.json`) keeps books, fields,
  herds and rival hubs fresh; 7A rival and frontier hubs, 7B resources and
  surveys; no hunting; a scout refuels before it runs dry.
- KPIs (`wing_kpis` 7A/7B): Rival Hub Freshness, Galaxy Fresh (20m/10m),
  Systems Scanned / h, Scans / 1k Fuel, Idle Rate; SG-INTEL.
- Hands readings to every planner.

### 8.8 Resort and Fuel Network (8A)
See section 4.

### 8.9 Command (no ships)
The Fleet Admiral's own: capital, sites, builds, diplomacy (rule F4,
section 14 of the rulebook), the leader's errands, the purse; the
flagships are lent to Military's plan.

## 9. Master 500-Ship Roster (Wings)

All pilots carry birth-empire-matched culture prefixes (`GSV`, `ROU`,
`EUV`, `MCV`, `IFV`, `LSV`, `VSV`) plus the named flagships, with
mechanical wing locks enforced via `game/fleet/manifest_wings.py`,
`game/fleet/dispatch.py` (`requires.wing_prefix` and
`requires.exclude_wing_prefix`), and `game/upgrade-policy.json` (no
artificial concurrency throttles; constrained by the treasury floors of
section 6 and live shipyard stock). Ships per wing as read from
`wing_kpis` on 2026-12-02; hull ladders: `game/upgrade-policy.json`
(which wins over this table).

| # | Division & Wing | Ships | Prefix & Empire Split | T1 -> T5 Hull Progression Ladder | Primary AutoNet & Policy |
| :-- | :-- | --: | :-- | :-- | :-- |
| 1 | **1A/1B/1C Fleet & Defense** (`1A-Prime` 10, `1A-Alpha` 8, `1A-Beta` 8, `1B` Battle Line 20, `1C` Sentinels 24) | 70 | `GSV` (Voidborn CMD/Car/Med, Crimson DPS, Solarian Int/Line) | CMD `axiom->symposium`, DPS `cleaver->annihilator`, Car `axiom->overmind`, Int `precept->paradox_engine`, Med `precept->pleroma` | `hunt-network-packs`, `hunt-network`, `escort_proto.py` (escorts off during the stand-down), `fit-network` (`hunt-policy.json`) |
| 2 | **2A/2B Hunters** (`2A` Heavy 50, `2B` Fast 30) | 80 | `ROU` (`2A` 40 Crimson / 10 Solarian; `2B` 15 Crimson / 15 Solarian) | `2A` `axiom->broadaxe->dialectic->axiomata->opus_magna`; `2B` `five_finger_discount->recursion->insurance_fraud->juggernaut` | `hunt-network`, `hunt-network-packs`, `fit-network` (`hunt-policy.json`) |
| 3 | **3A. Ore -- Precision** | 38 | `EUV` Solarian | `archimedes->resonance_miner->bonanza_king->lithosphere->tellurian` | `mine-network`, `fit-network` (`mine-policy.json`) |
| 4 | **3B. Ore -- Bulk** | 22 | `EUV` Solarian | `archimedes->resonance_miner->bonanza_king->lithosphere->tellurian` | `mine-network`, `fit-network` (`mine-policy.json`) |
| 5 | **3C. Deep-Core & Rad** | 18 | `EUV` Solarian | `archimedes->resonance_miner->deep_resonance->lithosphere->tellurian` | `mine-network`, `fit-network` (`mine-policy.json`) |
| 6 | **3D. Gas Harvesters** | 28 | `EUV` Nebula | `aether->nebulous->phase_collector->rift_siphon` | `mine-network`, `fit-network` (`mine-policy.json`) |
| 7 | **3E. Ice Harvesters** | 24 | `EUV` Solarian | `glacius->hoarfrost->cryogenic_survey->cryo_industrial` | `mine-network`, `fit-network` (`mine-policy.json`) |
| 8 | **4A. Express Arbitrage** | 12 | `MCV` Outer Rim | `prayer->dust_devil->syndicate->macguffin` | `haul-network-trade`, `fit-network` (`haul-policy-trade.json`) |
| 9 | **4B. Bulk Trade Haulers** | 8 | `MCV` Nebula | `dividend->junk_convoy->enterprise->frankenhauler` | `haul-network-trade`, `fit-network` (`haul-policy-trade.json`) |
| 10 | **4C. Pure Bursar Desks** | 25 | `MCV` (22 Nebula, 3 Outer Rim) | `congregation` (zero-fuel stationary desk) | `bursar-network` (`bursar-policy.json`) |
| 11 | **5A. Station Refiners & Bursars** | 30 | `IFV` Nebula | `congregation->conglomerate` | `bursar-network` (`bursar-policy.json`) |
| 12 | **5B. Mobile Field Workshops** | 10 | `IFV` Outer Rim | `congregation->subcontract` | `craft-network`, `fit-network` (`craft-policy.json`) |
| 13 | **6A. Supply Chain Bulk Haulers** | 50 | `LSV` Nebula | `dividend->junk_convoy->enterprise->frankenhauler` | `haul-network`, own-cell bunkers, `fit-network` (`haul-policy.json`) |
| 14 | **6B. Passenger & Resort Liners** | 28 | `LSV` Outer Rim | `futures->consortium->concordia` | `passenger-network` (`passenger-policy.json`) |
| 15 | **6C. Combat Salvage & Fuel Tankers** | 12 | `LSV` Outer Rim (6 Salvage, 6 Tankers) | Salvage `catalogue->liquidator`; Tankers `dividend->plenum` | Tankers on `haul-network`/bunkers; Salvage staged on `salvage-network` (`salvage-policy.json`) |
| 16 | **7A/7B Intelligence** (`7A` Recon 20, `7B` Surveyors 25) | 45 | `VSV` (`7A` Voidborn, `7B` Outer Rim) | `7A` `absence->interstice->catharsis->solipsism`; `7B` `lemma->confluence->peer_review->manifest_destiny` | `census-network`, `fit-network` (`census-policy.json`) |
| 17 | **8A. Resort & Fuel Network** | 0 | the bases (section 4) | -- | `haul-network` upkeep lane, `craft-network`, `passenger-network`; tools `network`, `station_pnl` |

## 10. Dispatcher Mechanics and AutoNet Policies

Every active pilot runs inside `runhost.py` (in-thread execution backed by
`worldcache.py` single-flight `sys.modules` + `mode=ro&immutable=1` SQLite
reads) under `dispatch.py` priority assignment. Every threshold named
below is a key of the policy file named; values are read there.

### 10.1 Combat and Deterrence (`hunt_net.py`, `escort_proto.py`, `gauges.py`; `game/hunt-policy.json`)
- **Wing specialization:** `1A` command flagships lead strike packs
  (`packs.min_member_power`, `command_flagship_min_power`); `2A` heavy
  hunters and `1B` battle line earn a bonus on tough herds; `2B` fast
  hunters on rapid-turnaround targets (`hunt_net.py` multipliers).
- **Rule F9 and threat gating:** `f9_gauge()` verifies live weapon
  firepower with real cargo ammunition (`ammo_type` weapons count as 0
  DPS if the magazine is empty). Solo hunts need `solo.min_power_ratio`,
  packs `packs.min_power_ratio`, and a loot floor (`packs.min_loot_val`,
  `packs.min_loot_per_ship`, `solo.min_loot_val`).
- **NPC pirates:** stand-down in force (section 6): `packs.pirates_enabled`
  false, escorts off (`escort.min_power`).
- **Safe-zone avoided, not forbidden:** `policed_only: false` with a
  lawless bonus against a safe-zone penalty (the policy's multipliers).
- **Fuel-optimal tiered range:** solo `max_jumps` / `tier_s_max_jumps` /
  `apex_max_jumps` with their loot floors; packs `max_jumps` /
  `apex_max_jumps`.
- **Ecological and diplomatic guardrails:** `keep_herd` and
  `min_creatures` (rule F38 asks at least 2 unhurt grazers -- open with
  Suggi 2026-12-02), a cap of hunters per herd, partner ranch exclusions.

### 10.2 Extraction (`mine_net.py`; `game/mine-policy.json`)
- **Tool and wing partitioning:** `pilot_tools()` locks `3D` to gas
  nebulae and `3E` to ice fields; `_wing_mine_multiplier()` separates
  `3A` (rare precision metals and crystals), `3B` (bulk industrial
  deficits), and `3C` (radioactive and deep-core exotics).
- **Safe-zone avoided, not forbidden (with scarce exception):**
  `policed_only: false`, `lawless_bonus` against `safe_zone_penalty`,
  waived for scarce policed deposits (`safe_zone_scarce_exempt_bid`,
  `thin_scarce_cap_pct`).
- **Fuel-optimal tiered range:** `max_station_jumps`,
  `scarce_max_station_jumps`, `mega_max_station_jumps` by value tier
  (`scarce_min_bid`, `mega_min_bid`).
- **Belt crowding and depletion floors:** `max_per_belt` with adaptive
  caps on thin and small belts (`small_belt_cap1_below_units`,
  `mid_belt_cap2_below_units`), `min_left_pct` normal floor,
  `scarce_min_left_pct`, `mega_min_remaining_units`, `cooldown_minutes`;
  `dispatch.py` `MINE_POI_CAP` is a hard cap besides the policy.
- **Hub gravity and lockbox discipline:** `deposit_mode: "faction"` across
  the whitelisted lockbox and owned zero-rent hubs (`deposit_stations`),
  with symmetric `Mining -> Faction` entries in `handover.jsonl` for
  IFRS 8 Section 5 parity.

### 10.3 Commerce, Refining and Logistics (`bursar.py`, `craft_net.py`, `haul.py`, `salvage_net.py`)
- **Desks (`4C` + `5A` on `bursar-network`, one per station):** order-book
  polling every `poll_interval_s`, guarded wholesale bids within the
  escrow cap, a safe sell floor, `same_station_cltv_buys` anti-wash
  protection, zero-fuel crafting (`craft.max_runs_per_poll`, margin
  floor), and a fuel-cell trickle (`game/bursar-policy.json`).
- **Mobile workshops (`5B` on `craft-network`):** isolated from
  `4A/4B/4C/5A/6B/6C`. Strict P5 separation: Trade crafts commercial goods
  above the margin floor; Logistics crafts `needs.tsv` building materials
  from internal lockboxes only (`allow_buy_inputs_docked: false`) with
  rule F24 reserve fences and `book_onetime` IAS 2 inventory bookkeeping.
- **Mobile trade (`4A` + `4B` on `haul-network-trade`):** global optimal
  matching (`assign_optimal_arbitrage()`), parallel `arb-bw:` keys for
  rival buy-walls, `is_mirage_arbitrage_trap()`, a fair-value liquidation
  floor, and calm lawless buy-wall access (`game/haul-policy-trade.json`).
- **Internal supply (`6A` + `6C` tankers on `haul-network`):** non-selling
  service-center SLA covering own-cell outpost fuel bunkers, the
  station's upkeep, `needs.tsv` kits, `_hub_upkeep_keep_floor`
  protection, and hazmat checks.
- **Liners and salvage:** `6B` on `passenger-network`; `6C` salvage
  behind `salvage-policy.json` `enabled`.

### 10.4 Whole-Map Intelligence (`census_net.py`; `game/census-policy.json`)
All VSV scouts (`7A` covert recon + `7B` deep-core surveyors)
auto-discover every non-stronghold system of `read.db:systems` and
equalize the quadrants (`quadrant_balance_mult`) toward the SG-INTEL
target (`target_fresh_hours`; the policy's `_doc`: a 10-minute median),
using peer repulsion (`peer_avoid_hops`), en-route scanning
(`scan_enroute`, `max_enroute_waypoints`, no extra jump fuel), and
claimed chains (`chain_legs`, `census_claims.json`); `7A` takes the
frontier and rival hubs, `7B` unsurveyed systems, belts and herds.

## 11. Cross-Division Synergy and Rival Synthesis

- **Value chain:** section 2.1 (Sense -> Extract -> Move -> Upgrade ->
  Sell -> Serve, Protect beside, Reinvest back into hulls and bases).
- **Rival Synthesis (rival figures as read 2026-11-27):** Combines `[BUSY]`'s lawless concentration (`77%`) &
  heavy combat hulls, `[IRLC]`'s high-tier industrial throughput (`+250.2k
  ore/h`, `32 Frankenhauler`, `47 Syndicate`, `28 Concordia` tourism), `[HEXC]`'s
  tight `3J-9J` hub fuel efficiency (`AvgT 3.19`), and `[HIVE]`'s zero-fuel
  docked crafting (`+2,152 crafts/h`) inside one unified 5-empire fleet.

## 12. Unified Price-Oracle & Anti-Manipulation Architecture

Every pricing consumer across `/srv/collective/the-collective` (`mine_net.py`,
`hunt_net.py`, `bursar.py`, `craft_net.py`, `haul.py`, `accounting.py`,
`routemaker.py`) is wired cleanly to `game/fleet/market_guard.py`:
1. **Net-External Volume (`load_cltv_buy_qty`):** Subtracts ONLY CLTV's own
   open buy quantity from each `(base, item)` bid row rather than boolean-dropping
   the whole hub -- preserving 100% self-wash prevention while exposing giant
   rival buy-walls (`468k silver_ore @ 101 cr` at `arneb`).
2. **Double-Sided Cash-Weighted Median:** Drops `<= 3 cr` trash scavenger walls
   when real `>= 10 cr` demand exists AND winsorizes thin top pump spoofs
   (`<= 6` qty or `<= 8%` cash share at `> 2.5x` next price -- keeping
   `silicon_ore` 701 cr x 6 spoof pinned at 7.0 cr while unpoisoning
   `silver_ore 101`, `plasma_gas 70`, `radium_ore 45`, `energy_crystal 40`).
3. **Rolling LULD `+/-25%/h` TWAP Oracle (`price_oracle.json`):** Guards
   arbitrage against bait-ask mirage traps (`is_mirage_arbitrage_trap()`) and
   protects liquidation with `safe_sell_floor >= 72%` (`>= 70%` in bulk hauls).
