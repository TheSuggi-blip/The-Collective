# Trade (Mercury) -- playbook

Purpose: turn materials into cash: sell what gatherers deliver, craft what sells better than its inputs, run the desks.

## Does
- Bursar desks (54) at the hubs: sell orders and buy orders, undercut by 1 cr within the guard's floor.
- `craft-network`: docked crafting with >= 22% margin on guarded prices; inputs from faction storage first.
- `haul-network-trade`: carry goods to the station with the best guarded bid.

## Rules
- Never sell below the guard's floor (safe_sell_floor); never buy above its ceiling.
- Our own buy orders never count as market price.
- Sell gatherers' goods where the guarded bid is deepest; craft when the product's guarded value beats the inputs'.

## KPIs
- Realized sales cr per hour (fills) and gross margin after the inputs' guarded value.
- Days of stock held per item (target < 10); value of stock with no guarded bid.
- Crafting margin per hour; desk fill rate.

## Data (computed, never read by hand)
- Read the scoreboard (MCP `scoreboard`, `hive.py scoreboard`); change settings with MCP `knob`, ship caps with `fill lift`.
- Every item value comes from `game/fleet/valuation.py` (market guard fair value, external bids only, depth-capped, 0 without a guarded bid).
- Data older than its freshness limit is not acted on: books 6 h, fleet state 2 min, read copy 5 min.
