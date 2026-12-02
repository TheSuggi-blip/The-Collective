# Intel (Oracle) -- playbook

Purpose: keep the market books, fields and herds fresh so every other division acts on live data.

## Does
- `census-network`: scouts read books, fields and herds on a rotation, hubs most often.
- Rival and pirate sightings feed the 2 h safety window.

## Rules
- A book older than 6 h is not used for any decision; hubs are read at least hourly.
- Refuel only where fuel can actually be drawn; never strand dry.

## KPIs
- Share of order books younger than 1 h at the hubs we trade (target > 90%).
- Fields and herds read within 6 h.
- Fuel per census run; scouts lost per day (target 0).

## Data (computed, never read by hand)
- Read the scoreboard (MCP `scoreboard`, `hive.py scoreboard`); change settings with MCP `knob`, ship caps with `fill lift`.
- Every item value comes from `game/fleet/valuation.py` (market guard fair value, external bids only, depth-capped, 0 without a guarded bid).
- Data older than its freshness limit is not acted on: books 6 h, fleet state 2 min, read copy 5 min.
