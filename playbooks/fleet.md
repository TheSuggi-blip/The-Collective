# Fleet playbook -- how the divisions work together

Goal: 500k-1M cr/h net, every ship at its job, profit turned into better hulls, modules and stations.

## The chain
- **Intel** keeps the map and market books fresh (hubs < 1 h, fields and herds < 6 h) so every decision runs on live data.
- **Mining** and **Military** gather what is wanted: our bases' needs first, then crafter inputs, then high-value goods with deep guarded bids. They deliver to faction storage; they do not sell.
- **Trade** turns materials into cash: crafts when the product beats its inputs, sells at the guarded best bid, runs the desks.
- **Logistics** keeps stations and outposts supplied and fuelled, moves goods to where they sell, carries passengers.
- **Command** reinvests: hulls, modules, stations; moves ship caps between divisions toward the best value per ship-hour.

## One rule for value
- Every item value comes from valuation.py (market guard, external bids, depth-capped). Gatherers are judged by the guarded value they deliver and how much of it is used or sold; sellers by realized cash and margin.

## How the operator works
- Read the scoreboard; change knobs and ship caps; nothing by hand.
- Act only on fresh data; stale data is a red flag, not an input.
- Short turns: one goal, one tested change, done.

## Files
- playbooks/command.md, mining.md, military.md, trade.md, logistics.md, intel.md.
