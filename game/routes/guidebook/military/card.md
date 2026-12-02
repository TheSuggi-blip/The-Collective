# Military guidebook -- the Class Card (card.md)

### Class Card
Status: proven. Updated: 2026-12-02. Evidence: governance/fleet-division-handbook.md (Fleet and Defense; Hunters); game/hunt-policy.json; hive.py upgrades military.

Military (code division: Fleet and Defense 1A-1C and Hunters 2A/2B;
live empire mix: `hive.py upgrades military`) is the fleet's Combat
and Security Center; the flagships fly in its plan as pack leaders
(rule F10). NPC pirates: stand-down in force (Suggi, 2026-11-26; rule
F27): every ship evades pirates and hunts wildlife only; escorts off
(`escort.min_power`). Core mandate: guard the bases, fan across
wildlife herds (`keep_herd` per `game/hunt-policy.json`; rule F38
asks at least 2 -- open with Suggi 2026-12-02), hold defensive RoE
(F2), and hand loot inward to desks and lockboxes. `hunt-network`
lanes: packs (`packs.target_share`), solo rotation, XP fallback.

### Ships
Status: proven. Updated: 2026-12-02. Evidence: game/upgrade-policy.json (Military cohorts); read.db tables hulls, ship_listings; game/rules/05-galaxy.md.

- Cross-empire rule (`05-galaxy.md`): flying another empire's hull
  carries **zero penalty** and keeps the pilot's native empire bonus.
  `upgrades.py queue add` auto-buys cheaper listed hulls via
  `ship_listings`.
- Ladders by wing (`game/upgrade-policy.json` wins; live:
  `hive.py upgrades military`): 2A `axiom -> broadaxe -> dialectic ->
  axiomata -> opus_magna`; 2B `five_finger_discount -> recursion ->
  insurance_fraud -> juggernaut`; 1A/1B DPS `cleaver -> broadaxe ->
  dialectic -> crimson_devastator -> annihilator`; 1A command `axiom ->
  theorem -> concordance -> consensus -> symposium`; carriers, medics
  and interdictors of 1A/1C: their cohorts in the policy.
- Fit order: weapons first, then shields or armor (watch the armor
  speed penalty). Flee under 60% hull (rule F9).

### Skills
Status: proven. Updated: 2026-11-24. Evidence: catalog table skills; hive.py levels Apophis; hive.py stats xp --member Apophis.

| Skill | Why | What trains it | Next goal |
|---|---|---|---|
| Gunnery, Weapons, Tactics | +1% damage, crit, accuracy/level | firing and kills on every hunt | 6 / 4 / 5+ |
| Xenobiology | +1% molt loot value/level | wildlife kills by tier | 5+ |
| Piloting | T2 at 10, T3 at 20 | flying, fights, missions | 10->20 |
| Empire Mastery (F35) | Voidborn Mastery / Crimson Fury / Solarian Doctrine | own-empire missions (list First) | 1+ |
| Navigation | -1% jump fuel and time/level | far hunts & patrols | 5+ |
| Shields, Armor | tank capacity & resistance | taking hits in combat | 2+ |
| Leadership | fleet group capacity | leading packs | groups |
