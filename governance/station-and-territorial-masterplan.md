---
name: station-and-territorial-masterplan
id: 20261127T000813Z
tier: strategy
author: Trinity
links: [governance/empire.md, governance/fleet-500-redesign-blueprint.md, game/map/sites.tsv]
---

# Station & Western Sovereign Empire Masterplan (5 Stations + 8 Outposts)

Approved Direction: Suggi (2026-11-27; sites 2026-11-28) | Map audit: `read.db`, 2026-11-27 (system count: table `systems`)

## 1. Rival Clutter Diagnosis & Western Sovereign Arc Thesis

> History (2026-11-27): the Western-Arc site list below was superseded on 2026-11-28 by
> the 5-Station / 8-Outpost Masterplan (section 2 and the closing section); the
> rival-clutter diagnosis still informs it.

Galactic coordinate mapping (`X: [-6957, +6914]`, `Y: [-7554, +6948]`, where `-Y` is North/Top and `-X` is West/Left) proves our rivals are heavily congested in the **East & Center**:

- **South-East Megacluster (`X +1875..+5954, Y +3027..+6197`):** `[BUSY]`, `[DEAD]`, `[BEIN]`, and `[MOON]` stack **20 stations** on top of one another.
- **Central / North-East Corridor (`X -1756..+3980, Y -4117..+2605`):** Crowded by `[HEXC]` (2 stations, 9 outposts), `[IRLC]` (3 stations, 5 outposts around `LHS 1140`), `[HIVE]` (3 stations), `[BEAT]`, and `[CRFT]`.
- **WIDE-OPEN WESTERN SOVEREIGN ARC (`X -6600..-1500, Y +4632..-4423`):** Sweeping from our South-West outpost **`Felis` (`-2560, +4632`)** -> West **`Atria` (`-5650, +2222`)** -> Mid-West **`Yildun`/`Avior`/`GSC-0042`/`Dabih`** -> North-West just **below and west of Outer Rim (`Tarazed` / `Ancha`)** holds **ZERO major rival stations** (`3--5` jumps clear of every rival bloc!), rich multi-resource systems (`7--11` resources each), and seamless bridge access through `GSC-0044` straight to central **`Ridgecrest`**.

**Strategic Doctrine:** Plant **Station #1 (Resort & Travel Hub)** at central **`Ridgecrest`** to vacuum galactic tourism & cross-empire commerce, while locking down the **entire Western Sovereign Arc (South-West `Felis` -> West `Atria`/`Yildun` -> Below & West of Outer Rim)** with Stations #2--#5 and Outposts #4--#8!

---

## 2. Five Player-Owned Stations and 3. Eight Outposts (the chosen sites)

The sites are the rows of `game/map/sites.tsv` with status `built` or `chosen`
(Suggi-approved 5-Station / 8-Outpost Masterplan, 2026-11-28; `governance/empire.md`
section 4 shows them with what the chart and the public station list say). That file
wins over any copy; as read on 2026-12-02:

| Role | Built | Chosen (build order as numbered in the sites file) |
| :-- | :-- | :-- |
| Stations (cap 5; `station_core` + founding fee, `0` facility rent on our own) | #1 `Ridgecrest` (Collective Resort, 2026-11-27) | #2 `Lanternwick` (fuel refinery, forge and resort twin, 2 jumps from Ridgecrest), #3 `Errai`, #4 `Alioth`, #5 `Wasat` (the outer corner resorts) |
| Outposts (cap 8; `outpost_kit`, free refuel and shared storage) | #1 `GSC-0044`, #2 `Atria`, #3 `Felis` | #4 `Merope`, #5 `Tania`, #6 `Alsciaukat`, #7 `GSC-0022`, #8 `Harborlight` |

Earlier candidates (Acrux, Nembus, Avior, Yildun, Atlas, Tarazed, GSC-0012, Okab,
GSC-0049, Marfik, GSC-0042, Dabih, Ancha, Oakridge) are dropped or were never filed;
their reasons stand in the sites file. A change of site is Suggi's word (rule `F33`).
Passenger lines run on `game/fleet/passenger_net.py`.

---

## 4. Live Station #1 (`Collective Resort Ridgecrest`) Operations & Phase-2 Build Plan (2026-11-28)

1. **Station #1 Online (`a2cee88abdcb31db229c04315f0ef6e1` in `ridgecrest`):**
   - **Active Core & Hospitality Stack:** `12` hospitality/resort venues built (2026-11-28; built Appeal capacity and live Appeal: tool `network` / `station_pnl`, SG-TOURISM; a venue adds Appeal only while stocked), **`Transit Terminal L2`** (`94b7af55d87a489afe350840ec0bb056`, **`60` berths, `+180` tick extension, `0 cr/cycle` rent**) **ONLINE**, **`Refueling Dock`** (`refuel=public`), **`L4 Guild Hall Recruiting`** (`500/500` fleet seated, `0 cr/cycle` rent), and **`Faction Workshop`** (`0 cr/cycle` rent, `0` labor).
   - **Legacy NPC Rent Pruning:** `Nexus Prime` (`central_nexus`) `recruitment_desk` + `faction_lockbox` dismantled (`0` rent saved `-173 cr/cycle`).
2. **Automated Phase-2 Build Ladder (`needs.tsv` + `wallet.py:STATION_BUILD_PRIORITY`, `STATION_BUILD_FLOOR = 200,000 cr`):**
   - **#1 `The Golden Table`** (`700k cr`, L3 Dining `+7` Appeal -> **`54` max = `#1` galaxy** + L3 First-Class `6x` dining multiplier; `100%` construction materials already staged in Ridgecrest storage).
   - **#2 `Fuel Tank Expansion`** (`500k cr`) -> **#3 `Trade Concourse`** (`500k cr`, auto `market=public`) -> **#4 `Repair Slip`** (`500k cr`, auto `repair=public`).
   - *Deferred:* `Transit Concourse L3` (`9M cr`, `150` berths) after Phase-2 + T2 fleet scale-up; `The Leviathan Table` (`1.5M`, boss-drop gated) deferred to late game.
3. **Closed-Loop Supply & On-Site `5A` Kitchen (`craft_net.py`, `haul-policy.json`):**
   - `5A`/`5B` docked at Ridgecrest hand-craft `14+` resort dishes + `fuel_tank` + `repair_kit` straight into faction storage (`deliver_to="faction"`, `0` rent, `0` jumps); empire-facility specialties (`nebula_stellar_vintage`, `crimson_bloodwine`, `solarian_biotic`, `trade_authenticator`) are hauled by `6A` at `2.5x--3x` (`12--18h` peak) buffers (`hub_upkeep_reorder_pct = 0.78`, up to `4` concurrent haulers) so venues hold `100%` maintenance without 80% penalties.
   - `6A` closed-loop outpost backhauls (`_pick_outpost_backhaul`) bring valuable outpost gas/ice/rare ore back toward hub stations on return legs.
4. **Live `6B` Speed-6 VIP Liners & Toll-Aware Jumpgate Network (`passenger_net.py`, `fuelplan.py`):**
   - `6B` flies `passenger-network` (its route's `max_ships`; hull mix: `hive.py upgrades logistics`), Speed-6 VIP `Futures` liners (`futures -> consortium -> concordia`) dual-fitted with `first_class_passenger_suite` + `business_passenger_cabin` (`10` VIP/Business berths/liner).
   - Weighted Dijkstra jumpgate routing (`fuelplan.py` -> `passenger_net.py` & `haul.py`) uses public player jumpgates (`[HEXC] miaplacidus <-> kochab` `200 cr`, `[BUSY] mile_mark <-> tiaki` `100 cr`) ONLY when jumps saved beat `toll_cr` (`500 cr` max cap, broke-pilot guard, explicit toll deduction from fares/arb profits, and 30m circuit breaker).
5. **Next Territorial Horizon (Stations #2--#5 & Outposts #4--#8):**
   - Once Phase-2 Ridgecrest builds complete, treasury above the upgrade policy's floors (`game/upgrade-policy.json` `treasury_floor_cr`, `t1_treasury_floor_cr`, `max_auto_tier`) funds fleet hull/module rollouts, and then Station #2--#5 `station_core` acquisitions.

## 2026-11-28 Fuel-First Twin Capital & 5-Corner Las Vegas Architecture

- **Core Product Doctrine (Suggi, 2026-11-28):** Fuel (`water_ice`, `hydrogen_gas`, `plasma_gas`, `tritium_ice` synthesized via `peroxide_reaction_cell`, `catalytic_fuel_refinery`, and `plasma_synthesis_reactor`) is `[CLTV]`'s primary wholesale product, converted into `1 cr/u` station fuel, `1 cr/HP` repair, `1%` market fee, and `0`-contraband public hospitality across a 5-station galaxy network.
- **Twin Central Capital (`<= 720.6 GU`, 2 Jumps Apart):**
  - **Station #1 (BUILT): `Collective Resort Ridgecrest`** (`a2cee88abdcb31db229c04315f0ef6e1`) -- Flagship Las Vegas Hospitality & Trade Hub. Target: Appeal `54+`, all public services, `Transit Concourse` L3, `peroxide_reaction_cell`, `repair_slip`/`repair_bay`, `the_leviathan_table`, strictly `+EV` scarce-input buy-walls at `0.80x` fair price with `500`-unit stock cap; live state: tool `network` / `station_pnl`).
  - **Station #2 (CHOSEN): `Lanternwick`** (`2J` / `720.6 GU` from Ridgecrest, `#1` lawless fuel-synthesis site near capital: `hydrogen_gas` R69, `water_ice` R52, `plasma_gas` R23, `nitrogen_ice` R46, plus `argon`/`xenon`/`neon`/`chlorine`) -- Fuel Giga-Refinery, Tier-4 Industrial Forge (`set_access="public"` crafting tolls), Tier-4 `Grand Shipworks`, `Dark Matter Reactors` (power-isolated from Ridgecrest's shields), plus maxed Resort venues.
- **Outer Endgame Corner Resorts (Stations #3-#5):** Placed near distant Nuclear (`Uranium`/`Radium`/`Thorium`), Exotic (`Dark Matter`/`Darksteel`/`Trade Crystal`), and Apex hunting zones (mapped dynamically by the HUD `Farm regions` layer), connected progressively to the Twin Capital via `<= 1,235 GU` lawless Jumpgate Autobahn links (`5M cr/pair` + `quantum_entangler` upkeep).
- **Members-Only Wildlife Reserves (Outposts #1-#8):** Dedicated passive livestock ranches (`wildlife_corral` -> `range_station` -> `ranch_complex` using `ranch_set_cull`) starting at `CLTV Outpost Atria` (9 grazer species) and `CLTV Outpost Felis` (8 grazer species) behind members-only docking to prevent external rustling, while `hunt_net.py` structurally excludes all `[CLTV]` ranched systems so Military harvests un-ranched frontier predators, scavengers, and Leviathans for maximum combat XP and gourmet resort cuisine.
