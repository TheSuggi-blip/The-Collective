# Other -- the store's handbook

Written by `python3 -I -B scripts/handbook.py` from the code; never edited by hand.
Up: [game/handbook.md](../handbook.md): how the data flows, and every call of this subject under Where to ask what.
One table alone: `hive.py handbook <table>`; its rows: `hive.py sql "SELECT ..."` (the tool sql).

## cltv_sell_orders

now: active Collective Bursar open sell orders mirrored from fleet/bursar_sells.json (pilot, base, item, qty, price, value_cr, t)

- Kind: snapshot
- Columns: pilot, base, item, qty, price, value_cr, t, src; one row per pilot, base, item
- Kept: while its file stands: a file's rows are replaced when it changes and go when it goes
- Refreshed: the store's pass (every 60 s), when a file changed (size or mtime): loader `cltv_sell_orders`, cltv_sell_order_files
- Total active Collective sell listings value by station: `SELECT base, COUNT(*) AS orders, SUM(qty) AS units, SUM(value_cr) AS total_cr FROM cltv_sell_orders GROUP BY base ORDER BY total_cr DESC LIMIT 15`
- Active Collective sell listings grouped by pilot: `SELECT pilot, COUNT(*) AS orders, SUM(qty) AS units, SUM(value_cr) AS total_cr FROM cltv_sell_orders GROUP BY pilot ORDER BY total_cr DESC LIMIT 15`
- Top items listed for sale by Collective Bursars: `SELECT item, COUNT(*) AS hubs, SUM(qty) AS units, SUM(value_cr) AS total_cr FROM cltv_sell_orders GROUP BY item ORDER BY total_cr DESC LIMIT 15`

## station_telemetry

now: live zero-tick station_info + get_base telemetry for owned bases (refuel_price_each, repair_price, market_fee_bps, power, life_support, condition, satisfaction_pct, appeal, gate_json) and docked rival stations

- Kind: snapshot
- Columns: base, name, system, tag, faction, is_own, kind, public_access, build_access, allow_outsider_facilities, auto_buy_fuel, refuel_price_each, repair_price_per_hull, market_fee_bps, fuel, max_fuel, hull, max_hull, shield, max_shield, armor, weapon_dps, condition, satisfaction_pct, satisfied_count, total_service_infra, power_supply, power_draw, power_efficiency, life_supply, life_demand, life_plants, dining_points, leisure_points, appeal, tourism_revenue, services, gate_json, t, src; one row per base
- Kept: while its file stands: a file's rows are replaced when it changes and go when it goes
- Refreshed: the store's pass (every 60 s), when a file changed (size or mtime): loader `station_telemetry`, station_telemetry_files
- Owned vs rival station refuel prices, condition, appeal, and lifetime tourism revenue: `SELECT is_own, tag, name, system, refuel_price_each, market_fee_bps, condition, satisfaction_pct, appeal, tourism_revenue FROM station_telemetry ORDER BY is_own DESC, tourism_revenue DESC LIMIT 25`
- Rival stations charging lowest refuel prices across the galaxy: `SELECT tag, name, system, refuel_price_each, market_fee_bps, condition, appeal FROM station_telemetry WHERE is_own = 0 AND refuel_price_each IS NOT NULL ORDER BY refuel_price_each ASC, tourism_revenue DESC LIMIT 20`
- Owned station power grid, life support, fuel tank, and defense readiness: `SELECT name, system, refuel_price_each, fuel, max_fuel, power_draw, power_supply, life_demand, life_supply, satisfaction_pct FROM station_telemetry WHERE is_own = 1`

## ranch_status

now: live zero-tick ranch_status herd, capacity, feed cycles, cull target, domestication state, and live harvest yields for owned wildlife ranches

- Kind: snapshot
- Columns: facility_id, facility_name, base, base_name, species, species_name, level, herd, capacity, fed_fraction, range_health, supplies_ok, cull_target, max_cull_per_cycle, growth_per_cycle, wild_population, domestication_reserve, domestication_active, feed_json, produces_json, t, src; one row per facility_id
- Kept: while its file stands: a file's rows are replaced when it changes and go when it goes
- Refreshed: the store's pass (every 60 s), when a file changed (size or mtime): loader `station_telemetry`, station_telemetry_files
- Live wildlife ranch herd, feed health, and domestication progress: `SELECT base_name, species_name, herd, capacity, fed_fraction, supplies_ok, cull_target, domestication_active FROM ranch_status ORDER BY base_name, species_name`
- Ranches with low feed or supply shortages needing hauler restock: `SELECT base_name, species_name, herd, fed_fraction, supplies_ok, feed_json FROM ranch_status WHERE supplies_ok = 0 OR fed_fraction < 0.9`
- Total domesticated livestock headcount and capacity by outpost: `SELECT base_name, COUNT(*) AS ranches, SUM(herd) AS total_herd, SUM(capacity) AS total_cap FROM ranch_status GROUP BY base_name`
