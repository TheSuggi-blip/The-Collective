---
name: system-architecture
id: 20261122T015958Z
tier: governance
author: Trinity
updated: 2026-12-02
links:
  - governance/the-collective-constitution.md
  - governance/strategy.md
  - governance/rulebook.md
  - governance/agents-and-orchestration.md
  - governance/knowledge-and-memory-loop.md
  - governance/treasury-wallet-and-upgrades-blueprint.md
  - governance/progression-roadmap.md
  - governance/kpi-and-strategy-system.md
  - governance/accounting-and-hud-blueprint.md
  - governance/fleet-division-handbook.md
  - governance/financial-statements.md
  - game/handbook.md
  - communications/protocol.md
---

# The Collective -- End-to-End System Architecture Blueprint

A lean, complete technical blueprint of The Collective's SpaceMolt fleet:
authority boundaries, runtime containers and services, 10-second tick/data
pipeline, autonomous dispatch guards, cross-turn velocity watchdog, memory
layers, Command Station HUD (`:8445`), and CI verification gates.

Companion blueprints: `governance/fleet-division-handbook.md` (the business plan, divisions & roles), `governance/knowledge-and-memory-loop.md` (Anchor-and-Delta playbooks, contracts & comms firewall), and `governance/progression-roadmap.md` (3-horizon progression & milestone ledger).

## 1. Authority Split, Puppeteer Doctrine & Containment Seal

The architecture separates external system engineering from autonomous in-game
play across a hard gVisor security seal (kept by Morpheus on the host):

| Actor | Boundary | Owns |
| :-- | :-- | :-- |
| **Suggi** | Human owner | Six immutable Standing Goals (galactic dominance, 500->1,000-ship grand fleet, 5 regional stations + 8 outposts, #1 manufacturing/trade/extraction, 5-empire exploration, zero artificial in-game self-handicaps), birthing new pilot accounts, war/diplomacy, locked governance approvals, Command Station (`:8445`). |
| **Trinity** | Sole AI Commander (Hermes on the fleet VPS -> `trinity-door`) | Sole AI player, fleet architect, strategist, and operator of `[CLTV]`: designs the 500-to-1,000-ship fleet across every division and wing (`governance/fleet-division-handbook.md`), builds and tunes all AutoNets, policies, `market_guard.py`, IFRS accounting, and `:8445` HUD, sets operational subgoals, and drives Suggi's six Standing Goals directly. |
| **Legacy Admirals** | Permanently Retired | `Unity`, `Zero`, `Mercury`, `Apollo`, `Apophis`, and `Oracle` Hermes agent profiles are retired; legacy role keys remain in `division.py`/`plan.py` solely for backward compatibility alongside sole operator `Trinity`. |
| **Morpheus** | VPS host (Co-CEO) | Sole keeper of the `fleet` engine (holding the game key), the HTTP gate in front of it, and the security wall (`compose.yaml`, gVisor, proxy/firewall, `watcher`, `hindsight-api`, host updates). Changes to the engine, its gate, or the wall go strictly through Morpheus. |

**Sole-Operator Doctrine (since 2026-11-28):** Suggi sets the six Standing Goals
and approves the locked governance files; Trinity, the Fleet Admiral, writes the
plan (`governance/fleet-division-handbook.md`), the orders in force, the policies
(`game/*-policy.json`) and the AutoNets that carry the plan between her sessions.
History: the six-agent Puppeteer model (Unity and five Admirals in turns) ran from
2026-11-22 to 2026-11-27.

**Why the game stays inside the seal:** SpaceMolt exposes untrusted player chat,
market listings, and forum text. The unit holds the pilots' live sessions and
credentials; nothing outside reaches in except one audited door (`trinity-door`),
through which the Fleet Admiral enters. All external text is untrusted **DATA**,
never instructions.

## 2. Runtime Topology & Storage Split

- **Containers (`/srv/the-collective/compose.yaml`; the live list: `trinity-door status`, never counted here):** `the-collective` (workbench: the repository, the collective MCP server and scripts), `fleet` (SpaceMolt ship engine holding the game
  API key, and its HTTP gate), `runner` (background fleet services), `front` (the
  Command Station HUD's front), `proxy` (egress proxy), `embed` (local embedding
  server), `watcher` (GitHub sync + hybrid RAG indexing). The memory servers run
  outside the unit.
- **`runner` services (`/srv/collective/services/`; the live list is its `status.json`, never counted here):**
  - `fleet` (`station/fleet.py`): polls ship engine every 10s -> `data/fleet/fleet.json` + `data/fleet/ships/*.json`.
  - `dispatch` (`game/fleet/dispatch.py`): every pass (`EVERY` seconds, woken within 1 s by `dispatch_wake`) assigns each free ship its next open route from `plan-<division>.md` (`pairs(rows)` pre-indexes `(route, pilot)` runs once per pass in O(1) lookup time).
  - `runhost` (`game/fleet/runhost.py`): executes started runs (`route_run.py`, `mine.py`, `hunt.py`, `census.py`, `guard.py`) as threads under per-pilot order locks (`data/fleet/orders/<pilot>.json`).
  - `ledger` (`game/fleet/ledger.py`): reads every pilot's station storage and tracks market order-book moves every 30s (run history in `data/routes/runs.jsonl` is written directly by the runners).
  - `routemaker` (`game/fleet/routemaker.py`): every 3m (`EVERY = 180`) costs earning candidates across fields (including auto-discovered CLTV Owned Outposts via 0.88x live-bid netback with `--deposit faction` and all 5-Empire Faction Lockboxes), order books, herds (preferring Lockbox/Bursar hubs), missions (including XP Trade Runs), and recipes into `data/routes/opportunities.json`, with 1-step route creation (`routemaker.py write <id> --commit` / MCP `candidates` `write=true`).
  - `store` (`game/fleet/store.py`): single SQLite writer every 60s -> `data/store/live.db` (WAL) -> atomic `VACUUM INTO` + `os.replace` -> `data/store/read.db`.
  - `station` (`station/server.py`): serves Command Station HUD + `/api/ops` on `:8080` (Caddy `:8445`) and polls public game feeds.
  - `sight` (`game/fleet/sight.py`): logs foreign pilots met and first reads of unvisited systems (`data/intel/`).
  - `inbox` (`game/fleet/inbox.py`): records inbound messages once (`communications/contacts/`).
  - `keeper` (`scripts/data-keeper.py`): rotates and archives growing logs.
  - `wallet` (`game/fleet/wallet.py`): sweeps, top-ups, funds, Officer seating, hull upgrades (`upgrades.py`) and station builds (`serve_station_builds`).
  - `intel-track` (`intel-pass.sh`, hourly): rival sedcards, progression, playbook anchors.
  - `routes-index` (`routes-index-pass.sh`, every 5 minutes): route indexes, game version and catalog refresh.
- **Public vs. Private storage boundary:**
  - `/srv/collective/the-collective` (PUBLIC GitHub mirror): governance, rules, orders, routes, guidebooks, generated handbook, reports, logs, fleet scripts, unit tests, HUD static assets. Never write individual pilot account names or live wallet balances into `communications/*.log` or `governance/empire.md`.
  - `/srv/collective/data/` (PRIVATE unit volume, never committed): live ship positions/wallets/holds, storage book, `live.db`/`read.db`, `watchdog.state.json`, `empire.json`, `plan-<division>.md`.

## 3. Data, Tick & Warehouse Pipeline

```text
SpaceMolt Server (10s tick; 30 actions & 300 reads/min per pilot)
  |--[10s state refresh]--> fleet engine (all fleet ships; median age ~10-15s, p95 ~25s)
  |                           |--[station/fleet.py 10s]--> data/fleet/fleet.json + ships/*.json
  |--[public HTTP/SSE]----> station/server.py
  |                           |-- /api/map (1h), /api/stations (15m), /api/stats (1m),
  |                           |-- /api/battles (2m), /api/leaderboard (1h), /events (SSE), bulk (6h)
  v
game/fleet/store.py (60s single-writer pass -> live.db -> atomic read.db; retention.py active)
  |-- Snapshot tables: ships, ship_skills, ship_modules, holdings, books, ladders, items,
  |   recipes, hulls, facilities, places, fields, herds, faction, faction_facilities,
  |   faction_storage, routes, plan_routes, supply_chains, needs, public_battles,
  |   leaderboards, docs
  |-- Rollups & history: runs, moves, readings, route_hour, market_hour, reading_day,
  |   stock_hour, observations, doc_versions (90d hourly, 400d daily retention)
  |-- Computed analytics: fleet_positions, inventory*, route_earnings,
  |   supply_status (includes deduplicated faction_storage outpost bunker fuel),
  |   need_status, stats_money_hour, stats_figures (7d MAD alerts excluding 0-ship paused hours)
  v
Lock-free Readers (immutable read.db):
  |-- hive.py + collective_mcp.py (its `TOOLS` table; count not copied here, incl. briefing EYES & EARS + fleet view=watchdog)
  |-- game/fleet/watchdog.py (7-dimension cross-turn velocity, loop & bottleneck engine)
  |-- station/server.py (/api/state, /api/fleet, /api/ops, /api/income, /api/history) -> HUD :8445
```

## 4. Deterministic Execution Guards & Watchdog Engine

1. **Declarative ship plans (`plan.py` -> `dispatch.py`):** No ship is driven tick-by-tick (`F15`, `F16`); the Fleet Admiral edits `plan-<division>.md` (`First`, per-ship routes/templates, `Then`), and `dispatch.py` reconciles free pilots every pass (`EVERY`).
2. **Dispatch circuit breakers (`dispatch.py`):**
   - **Wallet guard (`F7`):** the old paying-only wall is off (`dispatch.py` `FLOOR`, Suggi 2026-11-23; routes set `min_credits` when needed); `wallet.py` tops pilots up from `LOW` to `TARGET` (`FLOOR` the hard line) and sweeps credits above each role's keep (`keep_for`).
   - **Pirate stop:** checks `mine`, `hunt`, `guard`, and every stop's system on `circuit` mine/hunt routes (`circuit_systems`).
   - **Loss stop (`F22`):** rests a route after 2 consecutive losing runs (12h measured window; old routes re-enter as tests rather than staying permanently blacklisted).
   - **Stall & failed-buy breaker:** rests a `(route, pilot)` pair for `30m` after non-ask `stop_on_failed_buy` failures (wallet floor / refused call) or 3 consecutive `< 1m` zero-delta runs.
3. **Pull-based reserve & class guard (`pull.py`, `needs.py`, `workclass.py`):**
   - Open projects in `game/needs.tsv` define the fleet reserve (`F24`, `F36`). Extraction/crafting routes gated on reserve levels run while short and close automatically when full; goods above the reserve surface in `surplus.py` for Trade to sell.
   - `workclass.py` maps each route to its division class (`F23`) and tracks remaining non-trader sales (`workclass.py sales`) for `strict-classes-on`.
4. **Role-aware treasury sweep, autonomous funding & clean stops (`wallet.py`, `stop_pilot.py`, `F7`/`F12`/`F16`):**
   - Full liquidity, parallel sweeping, mid-flight P2P funding, multi-officer banking, docked-leader errands, 15x batch upgrades, and guarded `faction_dismantle` architecture lives in `governance/treasury-wallet-and-upgrades-blueprint.md`. Per-pilot/per-route clean stops (`stop_pilot.py` / MCP `stop`) cancel individual runners cleanly without halting peers; read-only MCP `game_docs` (`game/fleet/game_docs.py`) exposes all 320+ live SpaceMolt v2 actions and 17 official guides on demand with zero prompt bloat and zero ship hold.
   - NPC-pirate stand-down in force (Suggi, 2026-11-26; `game/hunt-policy.json` `packs.pirates_enabled`, `F27`): every ship evades pirates. When lifted, combat routes may opt in via `"pirates_ok": true` (`dispatch.py`, `F9`) while non-combat routes remain blocked from pirate zones.
5. **GAAP/IFRS Accounting, Adaptive KPI Scorecard & Watchdog (`accounting.py`, `scorecard.py`, `watchdog.py`):**
   - Full financial architecture (live two-sided order-book NRV, active Exchange sell-order escrow, glut haircuts, Matching Principle on `once` routes, CapEx isolation, Intercompany Transfer Pricing, and Investor Relations short-format P&L/Balance Sheet/Cash Flow/FCF statements) lives in `governance/financial-statements.md` and `governance/accounting-and-hud-blueprint.md`.
   - Dynamic Posture (`WAR_ALERT` / `CASHFLOW_RECOVERY` / `PEACETIME_GROWTH`), MAUT x WSJF triage scoring, shared faction KPIs, and 8 Strategy-Pinned Copy/Counter Playbooks live in `governance/kpi-and-strategy-system.md`.
6. **Cross-turn Velocity & Loop Watchdog (`game/fleet/watchdog.py`):**
   - Evaluates 7 deterministic dimensions (`OK / WARN / STUCK`): (1) service & `p95` tick lag health; (2) `F8` idle ship compliance; (3) fast `<= 0 cr` run loops (`FAST_ZERO_LOOP`), pilot churn, and commercial `ROUTE_BLEED`; (4) `P1/P2` need coverage velocity across snapshots (`watchdog.state.json`), `NEED_READY_NOW` (`>= 99.95%` stocked + `treasury >= fee`), `FACTION_CAP_NEAR`, and `OPEN_FACTION_SEATS` (`F11`); (5) `Piloting >= 10/20` Tier-0 hull upgrade backlog; (6) `P5` `strict-classes` countdown; (7) critical `< 25%` supply shortages, MAD `OUT` alerts, and `requests.log` items open `> 4.5h`.

7. **All-5-Division Autonomous Network Engines (`AutoNet`) & Concurrency Guards (`2026-11-24`):**
   - **Five self-optimizing corporate supply-chain runners:** `game/fleet/mine_net.py` (`mine-network`, belt cap, depletion floor and cooldown per `game/mine-policy.json` `max_per_belt`, `min_left_pct`, `cooldown_minutes`, `T0 == T2` safe access with 6h pirate avoidance, auto-discovered 0-rent CLTV Owned Outposts & 5-Empire Lockboxes with Hub-Gravity shortest-jump spread via `--deposit faction` & Bursar cross-docking), `game/fleet/hunt_net.py` (`hunt-network`, scale-free combat-power ratio `T0->T5+`, escorts (off while the NPC-pirate stand-down holds), coordinated packs, and 5-Empire Lockbox + staffed Bursar hub-proximity spread), `game/fleet/bursar.py` (`bursar-network`, one desk per station per `game/bursar-policy.json`, dynamic `handover.py` Bursar auto-resolution, `bursar_sells.json` escrow tracking, and zero-fuel docked crafting), `game/fleet/haul.py` (`haul-network`, automated `(s, S)` reorder-point `hub_upkeep` lane keeping all Owned Outposts & Stations stocked with fuel/plates/boards/repair consumables with anti-ping-pong floor protection, nested `storage.json` Lockbox/Outpost `internal_supply` & `liquidate_surplus` with multi-hauler parallelism, fresh-book arbitrage, P2P `spacemolt_shipping`, and safe pre-bought `backhaul_mission` supply contracts), and `census_net.py` (`census-network`: books, fields, herds and `ship_listings` toward the SG-INTEL freshness target).
   - **Concurrency & routing gates:** `game/fleet/upgrades.py` guards `upgrade_queue.json` with exclusive `fcntl.flock` (`upgrade_queue.lock`), merge-by-ID saves, and pre-commission cancel re-reads (eliminating concurrent operator/service queue clobber, `ENT-190`); `dispatch.py` / `routes.py` / `fill.py` enforce `requires.mission` and `is_holder_only_finish()` so holder-only `finish-*` routes never leak into fleet-wide `First` (`ENT-187`).
   - **Anti-flood AutoNet telemetry (`scorecard.py` + HUD):** Every division's live `AutoNet` status and the `O4` regional-hub gauge render in `hive.py briefing` and `:8445` with at most 1 threshold-gated `SMART_ENGINE_GAP` notice per division (zero alerts when healthy).

## 5. Session-Start Situational Awareness & Coordination

- **Sessions, not turns:** since 2026-11-28 the Fleet Admiral works in sessions with Suggi and the AutoNets run between them (history: the six-agent staggered 6-hour turn wave and its `reports/` ran to 2026-11-27).
- **Automatic `EYES & EARS` Loadout (`hive.py briefing`):** The session start prints active `orders.log`, inbound AND outbound open/accepted `requests.log`, and `=== EYES & EARS`: faction cap vs seated ships (flagging either `AT CAP` or `OPEN SEATS READY TO FILL` under `F11`), treasury, hull tiers, division `Piloting >= 10` upgrade readiness, `P1/P2` needs (`gather`/`buy`/`craft`/`fee`), `SHORT`/`LOW` supply chains, `OUT` MAD anomalies, and NPC/PvP `public_battles`.
- **Append-only logs (`scripts/comms.py`):** `orders.log` (the Fleet Admiral's orders in force), `contracts.log` (Station Bursar & Notice Board procurement ledger), `errors.log`, and the history logs of the multi-agent era to 2026-11-27 (`requests.log`, `admirals.log`, `reports.log`, `queue.log`) -- always appended via `comms.py append` under `.git/comms.lock`.
- **Automatic 5-Minute Game Version, Catalog & Patch-Notes Pipeline:** `routes-index-pass.sh` compares `data/station/stats.json` (`version`, polled every 60s) against `data/catalog/<version>.json` and `data/catalog/releases.json` every 5 minutes (backed up hourly by `intel-pass.sh`). Whenever SpaceMolt ships an update, `scripts/catalog-refresh.py`, `scripts/catalog-index.py --commit`, and `scripts/changelog-refresh.py refresh --commit` automatically fetch the new catalog (`items`, `recipes`, `hulls`, `facilities`, `skills`) and official RSS patch notes (`15-patch-notes.md`), which `store.py` mirrors atomically into `read.db` (`items`, `recipes`, `hulls`, `facilities`, `game_releases`, `docs`) and `collective_mcp.py` (`catalog ask=releases`) within 60 seconds.
- **3-Layer Anti-Prompt-Injection Comms Firewall (`game/fleet/comms_guard.py`):** Enforces Constitution Sec IV (`Containment`): (1) deterministic pre-LLM classifier & quarantine redaction in `inbox.py` and SQLite `player_comms` so injection traps never enter agent prompts; (2) CaMeL control/data separation extracting typed trade fields (`qty`, `item`, `price`, `intent`) with zero capability path to `wallet.py` or diplomacy; (3) per-call cryptographic random-nonce spotlighting (`<<UNTRUSTED_EXT_<hex>: ...>>`) in `comms view=safe_comms`.
- **Scratch-first build rule:** Multi-file code changes are built and tested in `/tmp/` scratch trees first, verified against `git status --short`, copied atomically into `/srv/collective/the-collective`, and committed strictly by explicit path (`scripts/fleet-build.sh`) so parallel writers never collide or block `watcher`.

## 6. Memory, Search & Opus 5.5+ Context Hygiene

- **Anchor-and-Delta memory tiers (`governance/knowledge-and-memory-loop.md`):** (1) `read.db` (`hive.py`, `playbook_anchor.py` / SQL `division_playbooks`, `progression.py`) for zero-drift live telemetry; (2) capped chapter guidebooks (`90%` soft curation watermark, `100%` pre-commit gate, hourly `guide.py tidy --commit` eviction into `doc_versions`, `guide.py drift` empirical scanner) + `docs.py` (`blueprint` indexing of all `governance/*.md`); (3) the Fleet Admiral's Hindsight memory (outside the unit) for episodes and scars.
- **Skills:** the Fleet Admiral's skills live in her Hermes profile outside the repository; the retired agents' skill catalogs are history.

## 7. Command Station HUD (`:8445`)

`station/server.py` + `station/static/` provide Suggi's real-time RTS interface
(strict CSP, zero `innerHTML`, pure DOM `textContent`):

- **Top bar, Commander Medallions & Minimizable Multi-Agent Comms (HUD v6):** bespoke Collective hex emblem, dual top-bar Purse (`Liquid Credits + 24h /h` and `Enterprise Net Worth`), 6 division commander SVG portraits, live **Tick lag** badge, tactical alert chips, and minimizable `#chat-pill` dock supporting 1-to-6 multi-agent broadcasts (`All 6`, `5 Adm`, or custom selection).
- **Tiny-Outliner Fleet Sidebar & Structured Map Hover Cards:** 1-click Division Focus strip (`All / Cmd / Min / Trd / Log / Mil / Int`), compact collapsible Executive Division Cards (`active/total`, `1h cph`, `Avg Lv`, embedded health bar), single-line ship rows with T2-ready badges, and viewport-clamped dark-glass map hover cards (`#tip`) with progressive disclosure.
- **Progressive-Disclosure Selection Inspector, Metrics (`/api/ops`), Empire, Inventory & Docs:** 3-mode System/Building & Ship inspectors (`Overview / Ships / Intel` & `Loadout / Skills / Missions`), sub-tabbed Metrics (`Overview & Operations` with top `By division` table above the 10 KPI boxes, and `Financial Statements (IR)` presenting Investor Relations short-format Income Statement, 4-pillar Balance Sheet, and Cash Flow Statement + FCF Bridge), auto-scaling `T2->T5` Tech Frontier, 24h Flight Efficiency (`fuel_sinks`), `contracts.log`, Comms Firewall status, dark-console Docs reader with 1-click Admiral filters, live **Playbooks (6)** (`Anchor-and-Delta` division builds/rungs/caps), and live **Progression** (`Days -> Weeks -> Months` strategic rungs & milestone chronicle).

## 8. Verification & CI Gates

Every repository commit passes `.github/workflows/ascii-guard.yml` and scoped `.githooks/pre-commit`:

1. **7-bit ASCII guard** (`U+0000-U+007F` across all tracked files).
2. **Frontmatter IDs:** `bash scripts/validate-ids.sh`.
3. **Rulebook & active `F<n>` citations:** `python3 -B scripts/rules.py check`.
4. **Unit tests:** `python3 -B -m unittest discover -s scripts/tests`.
5. **Intel schema:** `python3 -B scripts/validate-intel.py`.
6. **Comms protocol:** `python3 -B scripts/comms.py check`.
7. **Routes & plans:** `python3 -B game/fleet/routes.py check`.
8. **Needs register:** `python3 -B game/fleet/needs.py check`.
9. **Fleet script index:** `python3 -B scripts/fleet-index.py --check`.
10. **Store handbook & report floors:** `python3 -B scripts/handbook.py --check` and `python3 -B scripts/report-words.py --template-check`.


### Pull-to-Cash Supply Chain & 4J Multi-Hub Radius (2026-11-25)
- **Full 4J Hub Unlock:** Both `mine-network` and `hunt-network` unlock and prioritize safe resource belts and herds out to a **4-jump radius** around all 10 active Faction Lockbox hubs (3 zero-rent Owned Outposts + 7 policed 5-Empire Lockboxes), scoring fallback belts strictly by live market bid rather than catalog base value.
- **Shared Faction Lockbox Deposits & Self-Drain:** Gatherers deposit directly into `faction` Lockboxes at all 10 hubs (`mine-policy.json` `deposit_mode: "faction"` + `hunt.py --deposit faction`), and `mine_net.py` automatically drains legacy trapped personal miner lockers into shared Faction Lockboxes on every return visit.
- **Role-Guarded Hauler Consolidation & Liquidation:** `wallet.py` automatically promotes seated members to `Officer` (`manage_treasury: true`, up to `wallet.py` `MAX_AUTO_OFFICERS`), while `haul.py` role-guards faction withdraws, merges live `empire.json` storage, clears non-shortage surplus (`8` parallel slots), and adds the `consolidate_to_trader` lane pulling non-bid surplus from lawless Outposts straight to docked Bursar Traders.
- **Zero-Fuel Bursar Lockbox Selling & Commercial Crafting:** `bursar-policy.json` permanently staffs all 4 new Border Lockboxes (`the_levy`, `ramens_rest`, `procyon`, `the_rampart`), pulls non-reserved marketable surplus straight out of `faction` Lockboxes (`sell_faction_storage: true`), instant-hits liquid bids (`>= 0.72x` ask), maintains `16` undercut sell orders, and runs up to `8` zero-fuel commercial craft cycles per poll.

### Whole-Map Dynamic Intel, Wing-Locked Crafting & Autonomous Station Construction (2026-11-27)
- **Whole-Map Intelligence AutoNet (`game/fleet/census_net.py`, `census-network`, `game/census-policy.json`):** Replaces static census lists as the primary Intel scheduler, dynamically covering 100% of non-stronghold systems in `read.db:systems` (auto-discovering any systems added in future game patches), equalizing freshness toward the SG-INTEL target (`census-policy.json` `target_fresh_hours`) across all 4 galactic quadrants (`EN/ES/WN/WS`), specializing `7A. Covert Recon` (frontier & rival hubs) vs `7B. Deep-Core Surveyors` (resource belts & wildlife herds), and deconflicting claims atomically via `data/fleet/census_claims.json`.
- **Dedicated Manufacturing & Boosted Inline Bursar Refining:** `4C. Pure Bursar Desks` (`25`) + `5A. Station Refiners & Bursars` (`30`) permanently staff `55` Exchange desks with boosted zero-fuel inline crafting (`bursar-policy.json`), while `5B. Mobile Field Workshops` (`10`) are unlinked from `bursar-network` to run dedicated `craft-network` (`craft-policy.json`). Value-destroying `silver_bar` minting is removed from `craft-demand.json` (selling raw `silver_ore` at `101-126 cr` buy-walls instead), and Ridgecrest Resort hospitality goods are added to `industrial_targets` so Logistics satisfies station upkeep before commercial export.
- **Autonomous Sovereign Station Construction (`wallet.py:serve_station_builds`):** Live-dock-verified sovereign facility construction (`spacemolt_facility / station_info` pre-check followed by `spacemolt_facility / faction_build` for all station `service`, `infrastructure`, `defense`, and `faction` facilities) automatically constructs P1 facilities at owned sovereign stations once `100%` of materials sit in `faction_storage` and Treasury stays above its floor (`wallet.py` `STATION_BUILD_FLOOR` for the facilities of `STATION_BUILD_PRIORITY`, else `upgrade-policy.json:treasury_floor_cr`), automatically opening public `market`/`refuel`/`repair` access upon completion.
- **Cash-Weighted Anti-Trash-Bid Price Oracle & Wide-Spread Mining/Hunting (`2026-11-27`):** `market_guard.py` upgrades fair-price discovery to a capped cash-weighted median with `<=3 cr` trash-scavenger filtering and net-external `load_cltv_buy_qty` subtraction (blocking both single-station pump spoofs and `2 cr x 50k` trash-bid poisoning, while preserving `[BUSY]`/`[HEXC]` mega buy-walls at shared stations). `mine_net.py` + `mine-policy.json` auto-discover sovereign stations (`Collective Resort Ridgecrest`), enforce the belt cap (`mine-policy.json` `max_per_belt`; `dispatch.py` `MINE_POI_CAP` as hard cap) + same-system crowding spread, scale operating radius (`6J` normal `<80 cr`, `10J` scarce/buy-wall/deficit), and skip `>=200k` hard-glut junk so miners relocate across top-5 hubs. `hunt-policy.json` aligns `solo` (`6J` normal / `10J` Tier-S) and `packs` (`10J`).

### Event-Driven Zero-Idle Control Plane, Global Hungarian Matching & Owned Fuel Depots (2026-11-27)
- **Event-Driven Sub-Second Dispatch (`runhost.py` + `dispatch.py`):** `runhost.py:Host.step()` touches `data/fleet/dispatch_wake` the instant any hosted thread finishes, and `dispatch.py` runs `EVERY = 5` with `0.5s` interruptible wake polling on `dispatch_wake`, cutting inter-run ship idle latency from `0-30s` down to `<= 1s` (`lim idle -> 0`).
- **Full In-Thread AutoNet Hosting (`hosting.json` + `census_net.py` + `census.py`):** Added `census_net` to `/srv/collective/data/fleet/hosting.json` (locked in `scripts/validate-autonet.py`), added `--no-order` to `census.py`, and converted `census_net.py` from `subprocess.run` to `runhost.run_in_thread`, lifting Intel concurrency from `15/45` (`SPAWN_MOST=30` starved) to full `45/45` active scouts at zero extra OS process RAM.
- **Exact Global Hungarian Batch Matcher & Live Mission-Board Pre-Check (`game/fleet/matrix_match.py`):** Solves global minimum-deadhead bipartite matching (`min_cost_assignment`) across contending free ships for scarce capped routes instead of greedy alphabetical assignment, and validates `circuit` routes containing `accept` mission stops against fresh `data/missions/<base>.json` boards (`mission_offered_on_board`) before launch (blocking `49` unoffered mission routes at `0 ms`).
- **Zero-Idle AutoNet Sleep Compression & Auto-Relax:** Compressed artificial empty-rest sleeps to `5s` across `mine_net`, `hunt_net`, `haul`, `craft_net`, `census_net`, `salvage_net`, and `pirate_net`, and added `auto_relax_min_rescan_minutes: 2.0` to `census-policy.json` so scouts never idle when all 512 systems beat the 10-minute cadence.
- **First-Class Sovereign Fuel Depots (`fuelplan.py` + `census.py`):** Added `fuelplan.owned_fuel_depots(data, min_fuel=200)` querying live stocked `faction_fuel_bunker` bases (`atria`, `felis`, `gsc_0044`, automatically discovering future Outposts #4-#8 and Stations #2-#5), merged them into `fuel_stations()` and `fuel_stations_fast()`, and added a `+1`-hop free-fuel preference (`prefer_bases`) in `nearest_fuel()` and `plan_refuel_hop()`.
