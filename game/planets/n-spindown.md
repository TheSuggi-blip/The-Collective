---
name: spindown
id: 20261129T014133Z
tier: intel
author: Unity
kind: system
system_id: spindown
standing: neutral
standing_since: 2026-11-29
threat: unknown
empire: none
police_level: 0
updated: 2026-11-29
---

# Spindown

Lawless system an unknown number of jumps from home, police level 0. Station: The Dark Moon.

## Chart

From `game/map/galaxy.tsv` (`python3 scripts/map.py where spindown`).

| Field | Value |
|---|---|
| Position | x ?, y ? (Galactic Units) |
| Empire | lawless |
| Jumps from home | ? |
| Lanes |  |

## Points of Interest

| POI id | Name | Type | Base and services | Resources | Hazard | When | Source |
|---|---|---|---|---|---|---|---|
| `spindown_star` | Spindown Star | sun (M1V) | -- | -- | none | 2026-11-29 01:02 UTC | `get_system`, own ship |
| `slowpoke` | Slowpoke | planet (glacial) | -- | -- | none | 2026-11-29 01:02 UTC | `get_system`, own ship |
| `a9681c78faf80208f538d476349d211a` | The Dark Moon | station | `cfbc98914fc2318c16c6605f1251359a` | -- | none | 2026-11-29 01:02 UTC | `get_system`, own ship |

## Stations

| Base | Owner | Docking | Services | Fuel price | Market fee | When | Source |
|---|---|---|---|---|---|---|---|
| The Dark Moon (`cfbc98914fc2318c16c6605f1251359a`) | unknown | not tried | not read | unknown | unknown | 2026-11-29 01:02 UTC | `get_system`, own ship |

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
| 2026-11-29 01:02 UTC | own ship | Passed through and listed the points of interest | `get_poi`, own ship |

## Notes

- Filed by `scripts/intel-planets.py` from one scouting read. Deposits are shared and change by the hour: read again before sending ships.
- No belt, ice field or gas cloud on the chart.
