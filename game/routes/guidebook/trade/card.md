# Trade guidebook -- the Class Card (card.md)

### Class Card
Status: proven. Updated: 2026-12-02. Evidence: governance/fleet-division-handbook.md (Traders and Bursars; Crafters); game/bursar-policy.json; game/fleet/workclass.py; read.db tables hulls, books, ship_listings.

Trade (code division: wings 4A-4C and the crafter wings 5A/5B, whose
entries live in this guidebook) is the fleet's Profit Center (live
empire mix: `hive.py upgrades trade`). Core duties under F23: (1)
`bursar-network` market-making, one desk per station
(`max_per_station`; desks: the route's `max_ships`, 4C and 5A), docked
at no fuel; (2) final liquidation of Mining/Military handovers and
surplus, with patient orders above the price guard's floor; (3)
zero-fuel **commercial value-added crafting** (5A desks, 5B
`craft-network`) -- Logistics crafts building materials; (4)
wholesale procurement where cheaper than gathering.

### Ships
Status: proven. Updated: 2026-12-02. Evidence: game/upgrade-policy.json (Trade cohorts); read.db tables hulls, ship_listings, books.

- Cross-empire rule (`05-galaxy.md`): flying another empire's hull
  carries **zero penalty** and keeps the pilot's native empire bonus.
  `upgrades.py queue add` auto-buys cheaper listed hulls via
  `ship_listings`.
- Ladders by wing (`game/upgrade-policy.json` wins; live:
  `hive.py upgrades trade`): 4A `prayer -> dust_devil -> syndicate ->
  macguffin`; 4B `dividend -> junk_convoy -> enterprise ->
  frankenhauler`; 4C `congregation` (stationary desk); 5A
  `congregation -> conglomerate`; 5B `congregation -> subcontract`.
- Policy rule (`O3`): tune caps in `bursar-policy.json` rather than
  turning core buy/sell lanes off.
- Fit: cargo expanders and shield boosters from live asks
  (`read.db:books`); strip off-role starter lasers.
- Style: dock to dock, stance flee, never fight; desks stay docked.

### Skills
Status: proven. Updated: 2026-11-24. Evidence: table ship_skills; catalog table skills; `hive.py stats xp`.

In levelling order (inspect live levels via `fleet view=levels`):

| Skill | Why | Trained by | Target |
|---|---|---|---|
| Trading | class skill; `analyze_market` depth | buying, selling, Bursar orders, Trade Run missions | 3+ all |
| Crafting | workshop speed for commercial goods | docked NPC-facility commercial crafting | 6+ |
| Refining | smelting speed (`silver_bar`, alloys) | docked refining runs | 5+ |
| Navigation | -1% jump fuel and time per level | cross-hub transfers and wholesale buys | 6+ |
| Piloting | unlocks T2 at 10, T3 at 20 | flights and missions (P0 hulls bypass wait) | 10+ |
| Engineering | module CPU and power reduction | crafting components and modules | 2+ |
