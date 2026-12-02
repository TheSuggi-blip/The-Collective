# Mining guidebook -- the Class Card (card.md)

### Class Card
Status: proven. Updated: 2026-12-02. Evidence: governance/fleet-division-handbook.md (Miners); game/mine-policy.json; read.db tables hulls, fields, ship_listings; hive.py upgrades mining.

Miners (wings 3A-3E) are the fleet's Production Center (live empire
mix: `hive.py upgrades mining`). Core mandate under SG4/O3/F23:
extract raw ores, ices and gases into the lockboxes for our
manufacturing and reserve chains (`needs.tsv`, `reserve.tsv`) and
high-margin scarce veins; gas and ice feed fuel cells for our bunkers
first. `mine-network` (`game/mine-policy.json`) rotates miners across
unsaturated belts: belt cap, depletion floor and cooldown are its
`max_per_belt`, `min_left_pct`, `cooldown_minutes` (`dispatch.py`
`MINE_POI_CAP` is a hard cap), never copied here. Hulls: ships.md;
routes: routes.md; calls: topic-scripts.md.

### Ships
Status: proven. Updated: 2026-12-02. Evidence: game/upgrade-policy.json (Mining cohorts); read.db tables hulls, ship_listings; game/rules/05-galaxy.md.

- Cross-empire rule (`05-galaxy.md`): flying another empire's hull
  carries **zero penalty** and keeps the pilot's native empire bonus.
  `upgrades.py queue add` auto-buys cheaper listed hulls via
  `ship_listings`.
- Ladders by wing (`game/upgrade-policy.json` wins; live mix and
  readiness: `hive.py upgrades mining`): 3A/3B `archimedes ->
  resonance_miner -> bonanza_king -> lithosphere -> tellurian`; 3C
  `archimedes -> resonance_miner -> deep_resonance -> lithosphere ->
  tellurian`; 3D `aether -> nebulous -> phase_collector ->
  rift_siphon`; 3E `glacius -> hoarfrost -> cryogenic_survey ->
  cryo_industrial`.
- Fit (`game/fit-policy.json`): mining lasers, ice/gas harvesters,
  cargo expanders by wing. Default stance flee.

### Skills
Status: proven. Updated: 2026-11-24. Evidence: catalog table skills; hive.py levels Zero; hive.py stats xp --member Zero.

| Skill | Why it matters | What trains it | Next goal |
|---|---|---|---|
| Mining | +1% yield/level; richer ore pulls | 1 XP/unit mined; mining missions | 10+ all |
| Deep Core Mining | +5%/level on deep core deposits | mining with power >=3 lasers | 10+ |
| Piloting | T2 at 10, T3 at 20 (P0 hulls skip wait) | flying, jumps, missions | 10->20 |
| Empire Mastery (F35) | Voidborn Mastery / Solarian Doctrine / Nebula Attunement | own-empire missions (list First) | 2+ |
| Navigation | -1% fuel and jump time/level | gather shuttles | 6+ |
| Refining, Crafting | reserve processing when needed | docked smelt/craft routes | 5+ |
