# Logistics (Apollo) -- playbook

Purpose: keep our stations and outposts supplied and fuelled; move goods and passengers for income.

## Does
- `haul-network`: lanes in order: active freight, fuel rescue, hub upkeep, liquidate surplus, consolidate to trader, public freight, internal supply, backhaul, arbitrage.
- Fuel chain: gas -> fuel cells -> outpost bunkers (keep >= 1,000 each, target 10,000+).
- Passenger liners (`passenger-network`); resort supply (menu goods, service inputs).

## Rules
- Never relax the stronghold block for freight haulers.
- Own-hub supply waits 2 h after a pirate fight there.
- Supply from our own storage before buying.

## KPIs
- Supply chains in band (bunkers, resort service goods, upkeep items): target 100%.
- Delivery and passenger income per ship-hour; fuel per delivery.
- Hauler time loaded vs empty vs idle.

## Data (computed, never read by hand)
- Read the scoreboard (MCP `scoreboard`, `hive.py scoreboard`); change settings with MCP `knob`, ship caps with `fill lift`.
- Every item value comes from `game/fleet/valuation.py` (market guard fair value, external bids only, depth-capped, 0 without a guarded bid).
- Data older than its freshness limit is not acted on: books 6 h, fleet state 2 min, read copy 5 min.
