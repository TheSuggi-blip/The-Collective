# Logistics guidebook -- the Class Card (card.md)

### Class Card
Status: proven. Updated: 2026-12-02. Evidence: governance/fleet-division-handbook.md (Logistics); game/haul-policy.json; game/passenger-policy.json; game/fleet/workclass.py.

Logistics (wings 6A-6C) is the fleet's Service and Infrastructure
Center (live empire mix: `hive.py upgrades logistics`; F23: gathering
is Mining's, selling is Trade's). Core duties: (1) `haul-network`
lanes in order: fuel rescue, base upkeep (the station's tank and
venues, the outposts' bunkers), surplus to the best guarded bid,
consolidation to desks, internal supply, freight; (2) **industrial
building-material crafting** (commercial crafting is Trade's); (3)
passenger lines (`passenger-network`, 6B); (4) staging materials for
outposts and stations at the chosen sites of `game/map/sites.tsv` (the
station-footprint doctrine is open with Suggi, 2026-12-02).

### Ships
Status: proven. Updated: 2026-12-02. Evidence: game/upgrade-policy.json (Logistics cohorts); read.db tables hulls, ship_listings, books.

- Cross-empire rule (`05-galaxy.md`): flying another empire's hull
  carries **zero penalty** and keeps the pilot's native empire bonus.
  `upgrades.py queue add` auto-buys cheaper listed hulls via
  `ship_listings`.
- Ladders by wing (`game/upgrade-policy.json` wins; live:
  `hive.py upgrades logistics`): 6A `dividend -> junk_convoy ->
  enterprise -> frankenhauler`; 6B `futures -> consortium ->
  concordia`; 6C salvage `catalogue -> chop_shop -> dissolution ->
  liquidator`, tankers `dividend -> long_haul -> reserve -> plenum`.
- Policy rule (`O3`): `haul.py` runs fresh-book arbitrage
  (`max_book_age_minutes` in `game/haul-policy.json`) and
  `spacemolt_shipping`; tune caps rather than disabling core lanes.
- Fit: cargo expanders, passenger cabins on liners, shield boosters;
  strip starter lasers; stance flee.

### Skills
Status: proven. Updated: 2026-11-24. Evidence: catalog table skills; table ship_skills; `hive.py stats xp`.

Inspect live levels via `fleet view=levels`:

| Skill | Why | What trains it | Target |
|---|---|---|---|
| Crafting, Refining | workshop speed x1 to x5 for industrial parts | `@craft-reserve`, `craft-boards-*`, building kits | 6+ builder |
| Corporation Management | tier N faction facilities & sovereign stations | faction facility builds and upgrades | 6+ builder |
| Navigation | -1% fuel and jump time per level | freight contracts, carries, passenger runs | 5+ |
| Piloting | T2 hulls at 10, T3 at 20 (P0 hulls skip wait) | flying and board missions | 10+ |
| Empire Mastery | empire bonuses (F35) across all 5 cohorts | local empire board missions | 1+ |
| Engineering | module power and CPU -1% per level | crafting industrial components | 2+ builder |
| Mining | not Logistics' work (rule F23) | -- | not a goal |
