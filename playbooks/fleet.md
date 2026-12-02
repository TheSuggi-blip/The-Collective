# Fleet playbook -- how the divisions work together

Goal: 500k-1M cr/h net, every ship at its job, profit turned into better hulls, modules and stations.

## The chain
- **Intel (7A, 7B)** keeps the map and market books fresh (hubs < 1 h, fields and herds < 6 h) so every decision runs on live data.
- **Gatherers (2B, 3A-3D)** gather what is wanted: our bases' needs first, then crafter inputs, then high-value goods with deep guarded bids. They deliver to faction storage; they do not sell.
- **Trade (4A-4C) and crafters (5A, 5B)** turn materials into cash: crafts when the product beats its inputs, sells at the guarded best bid, runs the desks.
- **Logistics (6A-6C)** keeps stations and outposts supplied and fuelled, moves goods to where they sell, carries passengers.
- **Defense (1C)** guards bases and convoys; **Resort & Fuel (8A)** earns from stations.
- **Command** reinvests: hulls, modules, stations; moves ship caps between divisions toward the best value per ship-hour.

## One rule for value
- Every item value comes from valuation.py (market guard, external bids, depth-capped). Gatherers are judged by the guarded value they deliver and how much of it is used or sold; sellers by realized cash and margin.

## How the operator works
- Read the scoreboard; change knobs and ship caps; nothing by hand.
- Act only on fresh data; stale data is a red flag, not an input.
- Short turns: one goal, one tested change, done.

## Wings (one file each in playbooks/)
- 1C Defense & Task Forces
- 2B Hunters (Heavy & Fast)
- 3A Ore -- Precision
- 3B Ore -- Bulk
- 3C Deep-Core & Rad
- 3D Gas Harvesters
- 4A Express Arbitrage
- 4B Bulk Trade Haulers
- 4C Pure Bursar Desks
- 5A Station Refiners & Bursars
- 5B Mobile Field Workshops
- 6A Supply Bulk Haulers
- 6B Passenger & Resort Liners
- 6C Fuel & Salvage Tenders
- 7A Covert Recon
- 7B Deep-Core Surveyors
- 8A Resort & Fuel Network
- 0 Command (treasury, upgrades, stations, ship caps)
