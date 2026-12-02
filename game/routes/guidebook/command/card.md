# Command guidebook -- the Class Card (card.md)

### Lead by intent
Status: proven. Updated: 2026-12-02. Evidence: governance/fleet-division-handbook.md (the business plan); communications/orders.log (orders in force); communications/protocol.md (The Orders Log).

Set the plan: Suggi's six Standing Goals into the orders' PLAN (newest
entry of `orders.log`) and into the policies (`game/*-policy.json`);
the AutoNets carry it between the Fleet Admiral's sessions. Never the
how in the orders: no routes, no ships, no step lists. Read the value
chain in order and fix the slowest stage first.

### Build the plumbing
Status: proven. Updated: 2026-12-02. Evidence: game/fleet/wallet.py; game/fleet/upgrades.py; game/fleet/ledger.py; scripts/fleet-build.sh.

What the fleet needs is computed by script and stands in the store:
dispatcher, plan files, gates, store, `ship_listings` scans, the
`wallet` service (Officer seating up to `MAX_AUTO_OFFICERS`, P2P and
lockbox funding), `upgrades.py` (auto `buy_listed_ship` when cheaper
than commission), statistics, docs mirror, and station HUD. A lack is
built with `scripts/fleet-build.sh`; what must never happen is refused
in code, not remembered.

### Hold the purse and the sites
Status: proven. Updated: 2026-12-02. Evidence: rule F33; game/map/sites.tsv; game/upgrade-policy.json; `hive.py scorecard`; tool network.

AutoNets: oversee every division AutoNet (`mine-network`,
`hunt-network`, `bursar-network`, `haul-network`, `census-network`)
via `scorecard.py` (`AUTONET` rollup) without turning policies off.
One purse: the treasury above its floors (`wallet.py` `FUND_FLOOR`,
`TOPUP_FLOOR`, `STATION_BUILD_FLOOR`; `upgrade-policy.json`
`treasury_floor_cr`), the sweep, the reserve list, and the faction's
seats. Make-vs-Buy before heavy capex: buy wholesale `station_core`
and listed hulls (`ship_listings`) whenever cheaper than building.
Sites: the chosen rows of `game/map/sites.tsv`; a change is Suggi's.

### The command group
Status: proven. Updated: 2026-12-02. Evidence: rule F10; `hive.py standing Unity`; `hive.py upgrades command`.

The flagships fly in Military's plan as pack leaders, handle flagship
diplomacy with established Neutral partners (F4, O10), and level
Leadership and Tactics (rule F10). The Fleet Admiral takes a ship by
hand only for a rescue or a first test. Live tiers and open slots:
`hive.py upgrades command`.

### Keep the system lean
Status: proven. Updated: 2026-12-02. Evidence: `scripts/guide.py check`; `scripts/comms.py check`; rule F14.

What the Fleet Admiral reads at a session's start stays within
budget: the orders, the briefing, the rulebook and the cards; the rest
lives in `read.db` or is searched. Each fact has one home; never
hardcode mutable counts in cards.
