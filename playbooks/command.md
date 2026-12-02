# Command (Unity) -- playbook

Purpose: turn the fleet's profit into better hulls, modules and stations; keep every ship at work.

## Does
- Owns the treasury, upgrades (hulls, modules) and station/outpost builds.
- Runs the 10 flagships; seats and officers in the faction.
- Decides where ships go between divisions (ship caps per route).

## Rules
- Upgrades run continuously: T1 hulls above 1.5M treasury, T2+ above 2M; modules by `fit-network`.
- Worker wallets keep a 10k float, haulers 25k, traders 50k, desks 100k; the rest sweeps to the treasury.
- Founding or dismantling a station needs Suggi's explicit yes.
- No recurring jobs that wake the operator; the fleet corrects itself.

## KPIs
- Fleet net cr per hour, last whole UTC hour (target 500k-1M).
- Treasury vs the upgrade floors; hulls and modules bought per day.
- Ships at their job (game activity, not "holds an order"): target > 85%; travelling < 15%; idle < 3%.
- Station revenue per hour (resort, outposts).

## Data (computed, never read by hand)
- Read the scoreboard (MCP `scoreboard`, `hive.py scoreboard`); change settings with MCP `knob`, ship caps with `fill lift`.
- Every item value comes from `game/fleet/valuation.py` (market guard fair value, external bids only, depth-capped, 0 without a guarded bid).
- Data older than its freshness limit is not acted on: books 6 h, fleet state 2 min, read copy 5 min.
