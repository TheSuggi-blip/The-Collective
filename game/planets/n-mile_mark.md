---
name: mile_mark
id: 20261129T014134Z
tier: intel
author: Unity
kind: system
system_id: mile_mark
standing: neutral
standing_since: 2026-11-29
threat: unknown
empire: none
police_level: 0
updated: 2026-11-29
---

# Mile Mark

Lawless system an unknown number of jumps from home, police level 0. Station: To Stellar Leap.

## Chart

From `game/map/galaxy.tsv` (`python3 scripts/map.py where mile_mark`).

| Field | Value |
|---|---|
| Position | x ?, y ? (Galactic Units) |
| Empire | lawless |
| Jumps from home | ? |
| Lanes |  |

## Points of Interest

| POI id | Name | Type | Base and services | Resources | Hazard | When | Source |
|---|---|---|---|---|---|---|---|
| `mile_mark_star` | Mile Mark Star | sun (K1V) | -- | -- | none | 2026-11-29 01:01 UTC | `get_system`, own ship |
| `mile_rock` | Mile Rock | planet (arid) | -- | -- | none | 2026-11-29 01:01 UTC | `get_system`, own ship |
| `thunderhead` | Thunderhead | planet (jovian) | -- | -- | none | 2026-11-29 01:01 UTC | `get_system`, own ship |
| `84b651282b911b4bf8c7d35af0834019` | To Stellar Leap | station | `30a26d82ef3dd8e30253c8b314a56512` | -- | none | 2026-11-29 01:01 UTC | `get_system`, own ship |

## Stations

| Base | Owner | Docking | Services | Fuel price | Market fee | When | Source |
|---|---|---|---|---|---|---|---|
| To Stellar Leap (`30a26d82ef3dd8e30253c8b314a56512`) | unknown | not tried | not read | unknown | unknown | 2026-11-29 01:01 UTC | `get_system`, own ship |

## Threats

| When | What | Source |
|---|---|---|
| 2026-11-29 | None seen on one pass. Police level 0: Lawless (no police protection) | `get_system`, own ship |

## Standing History

Append-only, newest last.

| Date | Standing | By | Reason |
|---|---|---|---|
| 2026-11-29 | neutral | Unity | Not judged; filed from a scouting read |

## Visits

Append-only, newest last.

| When | By | What was done or seen | Source |
|---|---|---|---|
| 2026-11-29 01:01 UTC | own ship | Passed through and listed the points of interest | `get_poi`, own ship |

## Notes

- Filed by `scripts/intel-planets.py` from one scouting read. Deposits are shared and change by the hour: read again before sending ships.
- No belt, ice field or gas cloud on the chart.
