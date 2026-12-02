# Military (Apophis) -- playbook

Purpose: hunt wildlife for valuable drops (inputs for crafters and supply contracts) and protect our ships and bases.

## Does
- `hunt-network`: solo and pack hunts on the herd whose drops are worth the most through the guard; escorts on request.
- Loot goes to faction storage for traders and crafters.

## Rules
- A species' loot is valued only through valuation.py; a supply mission adds a capped bonus, never a market price.
- Pirate sighting closes a system for 2 h (a heavy pack 6 h); flee below 40% hull.
- Relocate at most 8 jumps.

## KPIs
- Guarded value of loot delivered per ship-hour.
- Share of loot taken by a need, a crafter or a bid within 7 days (target > 80%).
- Ships lost per day (target 0); fuel per 1,000 cr of loot.
- Time hunting vs travelling vs idle.

## Data (computed, never read by hand)
- Read the scoreboard (MCP `scoreboard`, `hive.py scoreboard`); change settings with MCP `knob`, ship caps with `fill lift`.
- Every item value comes from `game/fleet/valuation.py` (market guard fair value, external bids only, depth-capped, 0 without a guarded bid).
- Data older than its freshness limit is not acted on: books 6 h, fleet state 2 min, read copy 5 min.
