# preload_rewrite · measurement and check scripts

Copies of the scripts this program used, for S5 to merge. They still expect the development-root layout they were written in (`s0/`, `s1/`, `s2b/`, `s3/` under `conductor-preload-VSDYWR/`). Running one from here without that layout fails on its data paths; that is not a logic change.

| folder | what |
|---|---|
| `s0/` | session extract, atlas, load costs, population, trigger scan |
| `s1/` | segment calibration, token counts, validation |
| `s2b/` | draft size and literal checks |
| `s3/` | mapping, indexes, the load estimate, `check_node.py` |
| `measure_shadow_load.py` | provisional load from the shadow notes as measured (prints the table only) |

A normal success prints its report and nothing else. `measure_shadow_load.py` does. The copied scripts print what they printed in the development root.
