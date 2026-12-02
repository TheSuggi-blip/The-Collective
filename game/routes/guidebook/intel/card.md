# Intel guidebook -- the Class Card (card.md)

### Class Card
Status: proven. Updated: 2026-12-02. Evidence: governance/fleet-division-handbook.md (Intel); game/census-policy.json; read.db tables hulls, ship_listings.

Intel (wings 7A Recon, 7B Surveyors) is the fleet's Recon and
Diplomatic Cost Center (live empire mix: `hive.py upgrades intel`).
Core mandate: `census-network` keeps market books, resource fields,
wildlife herds, rival bases and wormholes fresh in `read.db` (target
SG-INTEL: half of all systems read within 20 minutes;
`game/census-policy.json`), alongside `ledger.py`'s `ship_listings`
scan; track rival surges (`rivals.py`); run Phase-1 hails and scout
envoys behind `comms_guard.py` / `diplomacy.py` (F4, O10). No
hunting. A scout refuels before it runs dry.

### Ships
Status: proven. Updated: 2026-12-02. Evidence: game/upgrade-policy.json (Intel cohorts); read.db tables hulls, ship_listings; tests.md; ships.md.

- Cross-empire rule (`05-galaxy.md`): flying another empire's hull
  carries **zero penalty** and keeps the pilot's native empire bonus.
  `upgrades.py queue add` auto-buys cheaper listed hulls via
  `ship_listings`.
  Judge every scout hull by **fuel per read and speed** (`tests.md`).
- Ladders by wing (`game/upgrade-policy.json` wins; live:
  `hive.py upgrades intel`): 7A `absence -> interstice -> catharsis ->
  solipsism`; 7B `lemma -> confluence -> peer_review ->
  manifest_destiny`.
- Fit (`game/fit-policy.json`): nothing bought until its gain is
  measured and repays it within a week. Never an afterburner (2 to
  3.7 times the fuel a jump). Empty hold beyond the border (F3), never
  fire first (F2).
- AutoNet feeder: fresh market books across the desks' hubs (feed
  `bursar-network` and `haul-network`) and `ship_listings` at major
  shipyards (feed `upgrades.py` auto-buy); `scorecard.py` `AutoNet`.

### Skills
Status: proven. Updated: 2026-11-24. Evidence: catalog table skills; hive.py levels Oracle; table ship_skills.

| Skill | Why | What trains it | Next goal |
|---|---|---|---|
| Exploration | +1% survey power/level | first visits to new systems | median 4+ |
| Navigation | -1% fuel and jump time/level | census jump loops | median 7+ |
| Piloting | hull tiers 10/20/30/50 | routes and missions | 10+ |
| Scanning | +1% scanner effect/level | `survey_system` with scanner fitted | 2+ |
| Empire Mastery (F35) | Voidborn Mastery / Outer Rim Survival / Nebula Attunement | own-empire missions (list First) | 1+ |
