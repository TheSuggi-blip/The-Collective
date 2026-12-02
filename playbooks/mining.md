# Mining (Zero) -- playbook

Purpose: gather the raw materials traders and crafters need. Miners do not sell; their output is an input.

## Does
- `mine-network` picks a belt by: our bases' open needs first, then crafter inputs with a buyer, then high-value ore with deep bids.
- Deposits into faction storage at the nearest lockbox hub.

## Rules
- Never mine a good the fleet already holds for more than 10 days of use or sale.
- Relocate at most 8 jumps; at most 4 miners per belt.
- Pirate sighting closes a system for 2 h.

## KPIs
- Guarded value of materials delivered per ship-hour (valuation.py at delivery).
- Share of delivered units that a need, a crafter or a bid actually takes within 7 days (target > 80%).
- Fuel cr per 1,000 cr of value delivered.
- Time at the belt vs travelling vs idle (game activity).

## Data (computed, never read by hand)
- Read the scoreboard (MCP `scoreboard`, `hive.py scoreboard`); change settings with MCP `knob`, ship caps with `fill lift`.
- Every item value comes from `game/fleet/valuation.py` (market guard fair value, external bids only, depth-capped, 0 without a guarded bid).
- Data older than its freshness limit is not acted on: books 6 h, fleet state 2 min, read copy 5 min.
