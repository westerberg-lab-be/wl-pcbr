# wl-pcbr v0: report

Built 2026-12-07. A local repository; no remote, nothing pushed.

## What was copied, and from where

Every file came from wl-sync's public main at **a49ee29aa32b450192996dac60505ea4941e5253**,
read with `git -C wl-sync show a49ee29:<path>`. Nothing was read from wl-sync's working tree
or from its `breakout-rev-b` branch. The first commit after the scaffold (a5689ad) holds the
copies verbatim, so `git diff a5689ad` shows every change made since.

| wl-pcbr | wl-sync a49ee29 |
|---|---|
| `wl_pcbr/kicad_sch.py` | `hardware/gen/kicad_sch.py` |
| `wl_pcbr/kicad_pcb.py` | `hardware/gen/kicad_pcb.py` |
| `wl_pcbr/silk_art.py` | `hardware/gen/silk_art.py` |
| `wl_pcbr/export_fab.py` | `hardware/gen/export_fab.py` |
| `wl_pcbr/zone_fill.py` | `hardware/gen/zone_fill.py` |
| `wl_pcbr/route/{grid,search,negotiate,stage,rules,board_io,plane_necks}.py` | `hardware/gen/route/` (same names) |
| `wl_pcbr/route/__init__.py` | `hardware/gen/route/__init__.py` |
| `wl_pcbr/driver.py` | `hardware/gen/route_breakout.py` |
| `wl_pcbr/count_drc.py` | `hardware/breakout/bakeoff/count_drc.py` |
| `LICENSE` | `LICENSE` (Apache-2.0) |
| tests (ported, see below) | `tests/hardware/test_route_engine.py`, `test_route_negotiate.py`, `test_route_breakout.py` (driver part and two stage-11 neck tests), `test_silk_art.py`, `test_export_fab.py` |

New: `wl_pcbr/__init__.py`, `wl_pcbr/kicad.py` (the KiCad-Python boundary),
`tests/fixtures/tiny/` (a synthetic four-layer board, its rules and generator), the tests
listed below, `pyproject.toml`, the two CI workflows, `wl.yaml`, `CLAUDE.md` and the docs.

From wl-shook (local main 4a6fdfa), as separate commits after the move, at the controller's
instruction: four export_fab fixes (22a401d, 0f58962, fe8cb53). See `docs/porting.md`.

Nothing in the repository is a datasheet, a key or a private path. The only absolute path in
the code is KiCad's standard install location on macOS.

## Behaviour changes

None changes a refusal or an output byte for a caller that passes the breakout's own values,
except the four wl-shook fixes, which change outputs on purpose for the inputs they name. One
of those inputs is the breakout's own: its parts map (wl-sync a49ee29, `jlc-parts.csv` rows 24
and 27) has two Specs on MPN 0603WAF1002T5E, both in use, so `export()` on the breakout now
stops with FabError. wl-sync must make the two Specs match before it switches
(`docs/porting.md`, wl-sync). Kept on purpose for byte-identity: the uuid seed namespace
`wl-sync:kicad_pcb:<seed>`, the generator name `wl-sync-gen`, the obstacle schema `wl-sync-route-obstacles` and the stamp
schema `wl-sync-route-built`. `Rules.sha256` for the breakout's rule files (stem `breakout`)
was checked equal to wl-sync's: 8068edc5bb0d.

Every change, by module:

1. **kicad_sch, kicad_pcb.** `LOCAL_SYMDIR` and `LOCAL_FPROOT` were wl-sync's `hardware/lib`
   (beside the module). They are `None` until the caller sets them; with `None`, only KiCad's
   stock libraries are searched. Why: the path was wl-sync's tree.
2. **export_fab.** `export()` and the CLI take the board, schematic, output directory and
   parts map as required arguments (they defaulted to the breakout's). Files are named after
   the board's stem (for `breakout.kicad_pcb`, the same names). `GERBER_FILES`,
   `DRILL_FILES` and `TOP_FILES` became functions of the name. One message: "no row of the
   parts map matches" (was "no row of jlc-parts.csv matches").
3. **export_fab, from wl-shook** (each its own commit, each with a test red then green):
   (a) two map rows on one MPN line with different Specs stop the run (wl-sync kept the
   first silently); (b) `footprint_layers()` and `has_back_parts()` added, reading each
   footprint's own layer by depth (wl-sync had neither; nothing in v0 calls them yet);
   (c) `KINDS` gains JP "Jumper" and RV "Trimmer"; (d) a PENDING marker in MPN or Status
   stops the run, and "NO MPN" is read as an empty MPN in PCBWay's BOM (JLCPCB's files
   read the MPN as wl-sync did).
4. **route.rules.** `Rules.load(directory, name)` (was `load(breakout_dir)`, which read
   `breakout.kicad_*`). `rules_digest()` takes the stem for its labels; for `breakout` the
   labels and the digest are wl-sync's. `Rules.panel_nets` (the breakout's N-13) became
   `nets_named_by(prefix)`, which refuses a prefix that names no rule or more than one. One
   message names the file read rather than `breakout.kicad_pro`.
5. **route.grid.** `Grid(..., rules=None)` loaded the breakout's rules; it now raises
   `TypeError`. Why: a library cannot default to one board's rules.
6. **route.board_io, plane_necks.** Run as `wl_pcbr.route.*` modules through
   `wl_pcbr.kicad.run_module()`. plane_necks no longer imports wl-sync's judge to assert that
   its `NECK_PIECE_MM2` (5.0) and `MAXERR` (5000) equal the module's; the module owns them
   (`MAXERR_NM`), and a judge must assert them itself (`docs/porting.md`).
7. **driver** (was route_breakout.py). Paths and hooks come from a `Project`. Messages name
   the project's `command` and stem instead of `route_breakout.py` and `breakout.kicad_dru`;
   the hand-edit refusal says "move a part in the generator" (was "the generator's
   ANCHORS"). With no `due_keys` (no judge named), a stage's DUE is recorded but not
   checked, and `route` prints that it was not checked; wl-sync always checked it against
   its judge. Retired contract files are a `Project` field (`retired`, default none);
   wl-sync's driver removed its retired `routed.nets` itself.
8. **count_drc.** The breakout's regions, plane nets, file names and `../lib` link became
   arguments (the breakout's call is in the docstring). Its inner-length keys are the region
   names and `elsewhere`: with the breakout's regions, wl-sync's `outside_j45` and `j45`
   become `elsewhere` and `j45`. Tracks are clipped at a region's edges in x and y (wl-sync
   cut at one line of y). One edge case differs: a track lying exactly on y = 226 counted as
   outside J45 in wl-sync's `split_at` and counts as J45 here, which is what wl-sync's own
   `place()` did for a point on that line. The order of `inner_signal_mm`'s keys changes
   with it: the regions in the order given, then `elsewhere` (wl-sync's was `outside_j45`,
   then `j45`); a reader that compares the dictionaries is unaffected, one that compares
   the JSON text is not. A project directory without `fp-lib-table` or `sym-lib-table` is
   staged without it, with a warning on stderr (wl-sync's breakout always had both, and
   copied them unconditionally, so a missing one stopped the run). `--no-drc` is new: it
   counts lengths only, without kicad-cli.

## Tests

| File | Ported from (wl-sync a49ee29) | What it covers | Needs |
|---|---|---|---|
| `test_route_engine.py` | `test_route_engine.py` up to the U11 fan-out exemption | rules, grid, search, pruning, ordering, locality | numpy |
| `test_route_negotiate.py` | `test_route_negotiate.py` | negotiated congestion | numpy |
| `test_driver.py` | `test_route_breakout.py`, driver part and fill order | build, route, every refusal, stage contract, stamp, extract | KiCad, numpy for `route` |
| `test_driver_unit.py` | new | project file, top-level blocks and digests, contract | none |
| `test_plane_necks.py` | stage 11's pocket control | the neck check finds a planted pocket | KiCad |
| `test_silk_art.py` | `test_silk_art.py`, on a synthetic SVG | parsing, flattening, nonzero fill, mirroring | none |
| `test_export_fab.py` | `test_export_fab.py`, the module's own logic | assignment, BOM merging, PCBWay rules, the four fixes; end to end on the tiny board, twice, byte for byte | kicad-cli for the end-to-end test |
| `test_kicad_files.py` | new | local libraries; schematic and board agree through kicad-cli and pcbnew | KiCad for one test |
| `test_count_drc.py` | new | regions, clipping, tally; counts on the tiny board | KiCad for one test |

Engine fixtures use `tests/fixtures/tiny/tiny.kicad_dru`, a small rule set shaped like the
breakout's: width rules, an outer-layer pair clearance, a panel-nets clearance with a fan-out
exemption (the breakout's N-13 at U11 becomes C-2 at U7), and a via-to-SMD-pad rule. The
breakout's own tests (its 577 footprints, its committed board, every stage's acceptance test,
its stage helpers such as pad_vias) stay in wl-sync.

Results, 2026-12-07, on this machine:

- **System Python 3.13.9** (numpy 2.3.5, pytest 9.0.2), KiCad 10.0.5 installed:
  `python3 -m pytest -q` gives **123 passed**, none skipped, in 479 s (the machine was
  shared with other work; alone it took 252 s). The run began before the last code commit
  (count_drc's `clearance_by_place` key); `tests/test_count_drc.py` was run again after it:
  4 passed.
- **KiCad's Python 3.9.13** (pytest installed to a scratch directory on `PYTHONPATH`):
  **35 passed, 4 skipped**. The skips are by design: `test_route_engine.py` and
  `test_route_negotiate.py` need numpy, which KiCad's Python lacks; `test_driver.py` and one
  test of `test_driver_unit.py` need `tomllib` (3.11), because the driver runs under the
  engine's Python, never KiCad's.
- **Testing the history.** The fix commits e821ff0 to 087101a cannot be tested at their
  own shas: their tests import `tests/helpers.py`, which arrives in 4405177. Each fix's red
  (the test failing with the fix reverted) and green were confirmed on HEAD instead.
- **CI** (`.github/workflows/ci.yml`, Python 3.11 and 3.13, no KiCad) has not run: the
  repository has no remote. Locally, without KiCad, the KiCad tests skip through
  `needs_kicad` as in wl-sync.

## wl-check

```
wl.yaml: no findings
```

## What remains

**The judge framework.** Not in v0. `docs/judge-plan.md` is the plan: what moves from
judge_layout.py, what stays in wl-sync, the board spec a board passes, and eight steps, the
last being an equivalence run against wl-sync's judge on the committed breakout.
`docs/judge-requirements.md` lists what the judge must do.

**The driver.** Generic and tested on the tiny project. What remains:

- wl-sync's `route_breakout.py` becoming a thin wrapper over it has not been tried; nothing
  has run the generic driver on the breakout. That run (build, then compare the board, the
  contract and `built.json` with wl-sync's committed ones) is the proof the move kept
  behaviour, and it belongs to wl-sync's switch.
- `due_keys` imports a module from the project's directory; a judge in `wl_pcbr` would
  provide a standard one.
- The format names (`wl-sync-gen`, `wl-sync-route-*`) stay until every board that relies on
  byte-identity has moved; renaming them is a coordinated change.

**export_fab.** wl-shook's PCBWay-only pieces: the lower-left origin for every file, the
origin guard, the assembly drawing, PCBWay's own plot settings (`docs/porting.md`).

**Router features** wl-shook has that the engine does not: listed, with what the core already
supports, in `docs/porting.md`.

## Review fixes, 2026-12-08

An independent review of v0 found nothing critical. These fixes are new commits on top of
c3d613d, and no history was rewritten:

- b729757: the breakout's own parts map is a case of the two-Specs refusal. Rows 24 and 27
  of wl-sync a49ee29's `jlc-parts.csv` both carry 0603WAF1002T5E, with Specs "10.0k ohm, ..."
  and "10k ohm, ...". wl-sync must make the two Specs match before it switches. Both this
  report and `docs/porting.md` say so.
- ca60f10: `jlc_mpn()` is wl-sync's again. The NO MPN reading applies to PCBWay's BOM only,
  as in wl-shook.
- 075ccd3: `Project.__post_init__` resolves the root and makes the other paths
  root-relative. The `due_keys` import puts the project root on `sys.path` for that import
  only. The driver's docstring now states the differences from wl-sync: DUE is not checked
  without `due_keys`, and `routed.nets` is retired only when `retired` lists it.
- 18e44e2: KiCad-free tests of `check_fresh()` (stale placement, stale rules) and
  `check_route_files()` (a hand-edited route file). Each refusal sits beside a control that
  passes, so CI exercises them.
- c7fc8f5: `count_drc` warns on stderr when a library table is missing. That change, the
  new `--no-drc` and the order of `inner_signal_mm`'s keys are recorded under Behaviour
  changes, item 8.
- 3178b38: the tiny end-to-end export is skipped, not failed, where KiCad's stock
  footprints are not at `kicad_pcb.FPROOT` (for example, kicad-cli on Linux).
- 49481ab: a stale `Rules.panel_nets` reference in `route/rules.py` is fixed, and the
  internal brief is removed from `docs/judge-plan.md`.
- 06939b4: the export-fab `what` entry in `wl.yaml` says wl-shook's fixes are carried. What
  remains is PCBWay-only. `lifecycle` stays `scaffolded`.
- This section, plus the note under Tests that e821ff0..087101a cannot be tested at their
  own shas.

Re-run after the last code commit:

- **System Python 3.13.9:** 127 passed, none skipped, in 177 s.
- **KiCad's Python 3.9.13:** 38 passed, 5 skipped. The skips are the four by design listed
  above, plus the new `due_keys` test, which needs `tomllib`.
- **wl-check:** `wl.yaml: no findings`.
