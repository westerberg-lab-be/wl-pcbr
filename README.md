# wl-pcbr

The Westerberg lab's PCB design engine. It generates KiCad schematics and boards from Python
and routes a board in scripted stages, with every stage graded by a judge.

**What it is.** A framework for routing a board stage by stage. A person (or an agent) writes a
plan for each stage: which nets, on which layers, in what order, with which pours and which
fixed copper. The engine searches the plan on a grid built from the board's own KiCad rule
files. The driver turns the result into a route file and builds the board from the route files
alone. A judge (planned, see below) then grades the stage against what the stage declared it
would finish.

**What it is not.** It is not a push-button autorouter. Nothing here decides the routing
strategy for you. A stage that cannot route says so and writes nothing. Copper never comes from
anywhere but a route file, so nobody edits copper in pcbnew.

v0 (2026-12-07) is the code moved out of wl-sync a49ee29, where it built the sync box's
breakout board, cut loose from that board, plus four export_fab fixes carried from wl-xtilt.
wl-xarcade's carrier uses `wl_pcbr.route.negotiate`, pinned at b0f0358 (its `wl.yaml`); the other
boards still carry copies. `docs/porting.md` says how each lab repository that carries copies
would switch, and `docs/v0-report.md` says what v0 holds.

**Designing a board?** Follow `docs/board-protocol.md`: the gates from idea to order.

## Modules

| Module | What it does | Runs in |
|---|---|---|
| `wl_pcbr.kicad_sch` | Writes `.kicad_sch` files: stock symbols on a grid, connectivity by global label | any Python |
| `wl_pcbr.kicad_pcb` | Writes `.kicad_pcb` files: stock footprints placed, each pad on its net, seeded uuids | any Python |
| `wl_pcbr.silk_art` | Turns wl-style's outlined lockups into filled silkscreen polygons | any Python |
| `wl_pcbr.export_fab` | Gerbers, drill, position file, JLCPCB BOM/CPL, PCBWay turnkey BOM/centroid | any Python + kicad-cli |
| `wl_pcbr.zone_fill` | Fills zones one by one in KiCad's priority order, so fills repeat byte for byte | KiCad's Python |
| `wl_pcbr.route.rules` | Reads a board's `.kicad_dru` and `.kicad_pro` into the clearances and widths the engine uses | any Python |
| `wl_pcbr.route.grid` | The board's obstacles as clearance fields on a grid | numpy |
| `wl_pcbr.route.search` | A* search for one connection, with layer costs and preferred directions | numpy |
| `wl_pcbr.route.negotiate` | Negotiated congestion (rip-up and reroute) over a set of connections | numpy |
| `wl_pcbr.route.stage` | The obstacle and route-file schemas, `RouteResult`, pruning, net ordering, locality check | any Python |
| `wl_pcbr.route.board_io` | Extracts obstacles from a placed board; applies route files; fills | KiCad's Python |
| `wl_pcbr.route.plane_necks` | Measures a plane's necks by erosion | KiCad's Python |
| `wl_pcbr.driver` | `build` and `route N`: the route-file protocol and its refusals | numpy + KiCad's Python (subprocess) |
| `wl_pcbr.count_drc` | Counts for comparing router outputs on one board | KiCad's Python + kicad-cli |
| `wl_pcbr.kicad` | Runs a module in KiCad's Python | any Python |

## Two Pythons

KiCad's `pcbnew` exists only in the Python bundled with KiCad (on macOS,
`/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3`,
Python 3.9, no numpy). The engine needs numpy and the driver needs Python 3.13 or later. So the
work is split at one boundary:

- The engine and the driver run in your Python.
- `board_io`, `zone_fill`, `plane_necks` and `count_drc` run in KiCad's Python. The driver
  calls them through `wl_pcbr.kicad.run_module()`, which puts only this package on KiCad's
  `PYTHONPATH`, never your site-packages.
- Set `WL_KICAD_PYTHON` if KiCad's Python is somewhere else.

Modules that run inside KiCad's Python are kept 3.9-safe.

## A board project

A board needs four things: a generator that places it, its rule files, a project file and
stage modules.

```
myboard/
  pcbr.toml
  gen/gen_board.py          # writes OUT/board.kicad_pcb and copies the rule files beside it
  hw/board.kicad_pro        # the board's net classes and board-level rules
  hw/board.kicad_dru        # its custom rules
  hw/routes/                # route files; the driver writes these
  hw/stages/s01_power.py    # one module per stage
```

`pcbr.toml`:

```toml
[project]
name = "board"
board_dir = "hw"
routes = "hw/routes"
stages = "hw/stages"
build = "build/route"
place = ["{python}", "gen/gen_board.py", "--out", "{out}"]
command = "wl-pcbr-route --project pcbr.toml"
```

`hw/stages/s01_power.py`:

```python
STAGE = 1
NAME = "power"
DUE = []                      # judge check IDs that must PASS from this stage on


def nets(board_nets):
    return [n for n in board_nets if n in ("+5V", "GND")]


def zones():
    return [{"net": "GND", "layer": "In1.Cu", "name": "gnd_plane",
             "outline": [[1, 1], [39, 1], [39, 29], [1, 29]],
             "priority": 0, "connect": "thermal", "min_width": 0.25}]


def layers(net):
    return ("F.Cu", "B.Cu")


def order(nets):
    return sorted(nets)


def fixed():
    return []
```

Then:

```
wl-pcbr-route --project pcbr.toml route 1     # search stage 1, write its route file, build
wl-pcbr-route --project pcbr.toml build       # rebuild from the route files alone
```

The driver refuses to build if a route file was routed on another placement or under other
rules, if a route file was edited by hand, or if the committed board holds copper the route
files do not. Each refusal says what to do. The module docstring of `wl_pcbr/driver.py` has the
whole protocol. `tests/fixtures/tiny/` is a complete small project, used by the tests.

## The judge

wl-sync's judge (`hardware/gen/judge_layout.py`) grades each stage of the breakout. Its
generic machinery is not in v0. `docs/judge-plan.md` is the plan for moving it here, and
`docs/judge-requirements.md` lists what the lab has learned a judge must do.

## Tests

```
pip install -e ".[dev]"
python -m pytest -q
```

Tests that need KiCad 10's Python and `kicad-cli` skip without them. That includes CI, which
runs the rest on Python 3.13. To run the KiCad-side tests under KiCad's own Python,
install pytest into a directory and put it on `PYTHONPATH`:

```
K=/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3
$K -m pip install --target /tmp/kicad-site pytest
PYTHONPATH=/tmp/kicad-site:. $K -m pytest -q
```

Every fixture is synthetic. No test reads another repository's board.

## Licence

Apache-2.0.
