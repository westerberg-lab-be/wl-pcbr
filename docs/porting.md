# Porting: the copies, and how each repository would switch to wl-pcbr

Four lab repositories carry copies of the code wl-pcbr v0 now holds. This page lists each
copy, where it came from, how far it has drifted, and what switching would take. Every claim
was read from that repository's own files on 2026-12-07: its `wl.yaml` (`tools`,
`forked_from`), the copy's own header, and `git show` of the commits named. Nothing here has
been changed in those repositories.

## The rule for moving a copy's provenance

From the orchestrator, to be followed by each repository when it acts:

1. A copy's `forked_from` moves to wl-pcbr only when that repository reconciles with a
   wl-pcbr commit whose file matches. Until then each copy keeps pointing at its old wl-sync
   commit.
2. A board that imports wl-pcbr declares `requires: wl-pcbr` in its `wl.yaml`, with
   `pinned_at` and a `why`, and drops its copies.
3. While wl-sync's breakout rev B is in flight, wl-sync's in-tree copies become forks of
   wl-pcbr at v0's sha (`forked_from: {package: wl-pcbr, at: ..., commit: <v0 sha>}`).

`wlo forks --of wl-pcbr` will list the forks once they point here.

## What changed between wl-sync a49ee29 and wl-pcbr v0

A copy taken from wl-sync at a49ee29 (or at a commit whose file equals a49ee29's) switches by
changing its imports and these calls. `docs/v0-report.md` has the full list and the reasons.

| Module | Change a caller must make |
|---|---|
| `kicad_sch` | `kicad_sch.LOCAL_SYMDIR = <the repo's lib dir>` before use. It was `hardware/lib` beside the module; it is now `None`. |
| `kicad_pcb` | `kicad_pcb.LOCAL_FPROOT = <the repo's lib dir>` before use (same as above). |
| `silk_art`, `zone_fill` | None (docstrings only). |
| `export_fab` | `export(board, sch, out, parts_map)`: all four required, no defaults. Files are named after the board's stem. `GERBER_FILES`, `DRILL_FILES`, `TOP_FILES` become `gerber_files(name, copper)`, `drill_files(name)`, `top_files(name)`; `expected_files(name, copper)`; `bom_cpl(..., name)`, `pcbway(..., name)`, `zip_gerbers(..., name, copper)`, with `copper` from `copper_layers(board_text)` (since 2026-12-26). The CLI's four path flags are required. Plus the four wl-shook fixes below. |
| `route.rules` | `Rules.load(directory, name)` (was `Rules.load(breakout_dir)`); `rules_digest(dru, net_settings, board, stem)`; `Rules.panel_nets` becomes `Rules.nets_named_by("N-13 ")`. The digest for stem `breakout` is unchanged. |
| `route.grid` | `Grid(..., rules=...)` is required (it defaulted to the breakout's rules). |
| `route.board_io` | Run as `python -m wl_pcbr.route.board_io` (or through `wl_pcbr.kicad.run_module`). |
| `route.plane_necks` | No longer asserts that wl-sync's `judge_layout.Judge.NECK_PIECE_MM2` and `MAXERR` equal its own. A judge that measures necks must assert `plane_necks.NECK_PIECE_MM2 == 5.0` and `MAXERR_NM == 5000` itself. |
| `route_breakout.py` | Becomes `wl_pcbr.driver` with a `Project` (a `pcbr.toml`, or built in Python by a thin wrapper that calls `driver.main(argv, project=...)`). Messages name the project's `command` and stem. |
| `count_drc.py` | `count(board, project_dir, name, plane_nets, length_regions, drc_regions, links)`. The breakout's call is in the module docstring. |

Output bytes are unchanged for a caller that passes the breakout's values: the uuid seed
namespace (`wl-sync:kicad_pcb:<seed>`), the generator name (`wl-sync-gen`), the obstacle
schema name and the stamp schema name (`wl-sync-route-built`, a `Project` field) are kept.

## wl-sync

wl-sync is where everything in v0 came from (public main a49ee29). Its in-tree copies are the
originals: `hardware/gen/{kicad_sch,kicad_pcb,silk_art,export_fab,zone_fill}.py`,
`hardware/gen/route/{grid,search,negotiate,stage,rules,board_io,plane_necks}.py`,
`hardware/gen/route_breakout.py` and `hardware/breakout/bakeoff/count_drc.py`.

How it would switch: per the rule above, while rev B is in flight its copies are declared as
forks of wl-pcbr at v0's sha, and stay in tree. When rev B settles:

- `route_breakout.py` becomes a wrapper: a `Project` with the breakout's paths, `place` =
  `gen_breakout_pcb.py --out {out}`, `due_keys` = the judge's key list, then
  `wl_pcbr.driver.main(argv, project=...)`.
- `gen_breakout_pcb.py` sets `kicad_pcb.LOCAL_FPROOT` and `kicad_sch.LOCAL_SYMDIR` to
  `hardware/lib`.
- Every `Rules.load(BREAKOUT)` becomes `Rules.load(BREAKOUT, "breakout")`, and
  `rules.panel_nets` becomes `rules.nets_named_by("N-13 ")`.
- `judge_layout.py` asserts `plane_necks.NECK_PIECE_MM2` and `MAXERR_NM` (above).
- The stage modules (`hardware/gen/route/stages/`) stay in wl-sync. So do the stage-specific
  helpers that are not in v0 (pad_vias and the rest) and the judge's board readings.
- `export_fab.py`'s callers pass the breakout's four paths.

The four export_fab fixes below change wl-sync's outputs where its parts map has two Specs on
one MPN line, a PENDING marker, a "NO MPN" marker, or a JP/RV part. **wl-sync's map has the
first case today.** At a49ee29, rows 24 and 27 of `hardware/breakout/fab/jlc-parts.csv`
(the values "10.0k" and "10k") both carry MPN 0603WAF1002T5E, with Specs "10.0k ohm, 1%,
1/10 W, 0603 thick-film chip resistor" and "10k ohm, 1%, ...". Both are in use (R2 and R4;
R24 and eight others), and both land on one PCBWay line (line 32 of the committed
`breakout-bom-pcbway.csv`, eleven parts). wl-pcbr's `pcbway()` refuses that line. **wl-sync
must make the two Specs match before it switches**; it has not been changed here.

## wl-shook

Source: wl-shook local main 4a6fdfa. Its `wl.yaml` declares four copies, each with
`forked_from` at wl-sync:

| Tool | `forked_from.commit` | State of the copy |
|---|---|---|
| `kicad-sch` | 4668c98 | Reconciled 2026-12-07 (fab-prep Task 7) with 4668c98. Below its header it is a49ee29's file without two features it chose not to carry, `merge_max_refs()` (d9ea88d) and `place(dnp=)` (4668c98); no local code (read by diff, 2026-12-07). |
| `kicad-pcb` | 6f7267a | Diverged on purpose. Its header records: a four-layer Sig/GND/GND/Sig stack-up emitted by hand (2026-09-13); `four_layer_stackup()` back-ported from 85a902b with optional `mask_color`/`silk_color`, keeping `(general (thickness 1.6))`; `silk_stroke_min`, `_widen_silk()`, `ref_angle` back-ported from 2a2df15, plus a local `ref_hide`; `silk_shapes()` and silk_text's `justify` from 6f7267a; a keyed `uid(key)` instead of wl-sync's `seed_uuids()` (b79debe, not carried); 1720695's helpers not carried. |
| `silk-art` | 6f7267a | Verbatim below its header (its header says so; the diff against a49ee29 is the header alone). |
| `export-fab` | 6548c0a | A port, not a copy: PCBWay only. Its header lists ten local changes. |

How it would switch:

- `silk_art`: import `wl_pcbr.silk_art`. Nothing else.
- `kicad_sch`: import `wl_pcbr.kicad_sch`, set `LOCAL_SYMDIR`. wl-pcbr has the two features
  wl-shook did not carry; they are additive.
- `kicad_pcb`: not a drop-in. wl-shook's keyed `uid(key)` and wl-pcbr's counter-seeded
  `seed_uuids()` are two different ways to make a board reproducible, and a board's bytes
  depend on which. Switching changes every uuid in wl-shook's board, so its committed board
  and anything hashed from it change once. `ref_hide` and the stack-up colours would first
  have to be offered to wl-pcbr (its header calls both back-port candidates).
- `export_fab`: needs the PCBWay-only pieces below to land in wl-pcbr first.

### export_fab: carried into v0, and next

Carried into v0, each as its own commit after the verbatim move, each with a test that failed
before the fix:

| Fix | wl-shook commit | v0 commit subject |
|---|---|---|
| `pcbway()` refuses two map rows on one MPN line whose Spec differs | 22a401d | export_fab: refuse one MPN line with two Specs |
| `footprint_layers()` reads each footprint's own `(layer ...)` by depth; `has_back_parts()` built on it | 22a401d | export_fab: read each footprint's own layer by depth |
| `KINDS` gains JP "Jumper" and RV "Trimmer" | 0f58962 | export_fab: JP is a Jumper and RV a Trimmer |
| `read_map()` refuses PENDING in MPN or Status; "NO MPN" is read as an empty MPN in PCBWay's files (JLCPCB's are wl-sync's) | fe8cb53 | export_fab: refuse PENDING, read NO MPN as no MPN |

wl-sync a49ee29 has no `has_back_parts()`: wl-shook added it with its assembly drawing. v0
carries the fixed version so the drawing can use it; nothing in v0 calls it yet.

Next step, not in v0:

- PCBWay's lower-left frame for every file: the board's aux origin at its lower-left corner,
  every file plotted from it, the drill file with `--drill-origin plot` (c2510b6).
- The origin guard, `check_place_origin()`, which refuses a board whose origin is elsewhere
  (c2510b6).
- The top assembly drawing (`assembly()`, `fix_pdf_stamp()`): Edge.Cuts and F.Fab only,
  autoscaled, no drill marks, then without the drawing sheet (c2510b6, 22a401d, 6915257).
- PCBWay's own Gerber and drill settings (its KiCad 9.0 guide), and a PCBWay-only mode that
  writes no JLCPCB files (fe8cb53). In wl-pcbr this would be a choice of fab house, not a fork.

### Router features wl-shook has that the engine must be able to support

Not ported. wl-shook's router is `hardware/gen/shook_router.py` (with `router_methods.py`,
`router_bench.py`, `router_compare.py`), a separate, board-wide router, not wl-sync's staged
engine. Each feature below, and whether wl-pcbr's core already supports it:

| Feature (wl-shook) | In wl-pcbr v0? |
|---|---|
| Two searched layers with poured inner planes | Yes. A stage's `layers(net)` limits the search to the layers it names, and `zones()` pours the planes. The tiny fixture and wl-sync's breakout both do this. |
| Ground pads dropped to the pour through a via (`drop_to_pour()`) | Partly. `search.ViaSite` is a goal of "any cell where the net may place a via", which is the primitive. There is no ready-made pass: a stage writes it in `route(ctx)`, as wl-sync's stage modules do with their own helpers. |
| Escape-first net ordering | Partly. A stage's `order(nets)` decides the order. `stage.net_order()` (power first, then shortest span, after wl-shook's own) is provided; an escape-first order is not. |
| Moving vias out of SMD pads after routing (`escape_vias_from_smd_pads()`), with an SMD-pad keepout during search (`smd_pad_via_keepout()`) | Keepout: yes, when the rule files say so. The grid enforces a via-to-SMD-pad clearance read from the `.kicad_dru` (the tiny rules' V-1, the breakout's N-16; `tests/test_route_engine.py::test_via_pad_web`). Moving vias afterwards: no. |
| Pruning dangling pour tails (`prune_pour_tails()`) | Yes, more generally. `stage.prune_dangling()` removes track ends that touch nothing and vias joined on fewer than two layers, repeated until nothing changes; the driver runs it on every stage. |
| Rip-up repair with N attempts (`repair_failures()`) | Partly. `route.negotiate` is negotiated congestion (rip-up and reroute with history costs) over a set of connections, with a round limit. A fixed-N repair loop over the default per-net loop is not provided. |
| Guard: switching nets stay local | Yes: `stage.assert_stayed_local()` (after wl-shook's `assert_switching_nets_stayed_local()`). |
| Guard: quiet-node separation (`quiet_node_separation()`) | No. A clearance rule in the `.kicad_dru` keeps copper apart during search, but there is no after-the-fact measurement. It belongs in the judge. |
| Guard: route only a freshly generated board (`assert_freshly_generated()`) | Yes, more strictly. The driver places a fresh board every build and refuses stale route files, hand-edited route files and hand edits on the committed board. |
| A routing report (`write_routing_report()`) | No. The driver prints connectivity per build; there is no report file. |
| A method bench that ranks variants on DRC, not on the router's own report (`router_bench.py`) | Partly. `count_drc` counts DRC (staged with the board's own rules) and copper for any number of candidate boards. Ranking and the bench loop are not provided. |

## wl-xreward (wl-juicer when this was written)

Source: wl-juicer's local checkout, branches `main` (4bb2aa0) and `wl-juicer-build` (fcaaeda;
134ff0a is on it). Neither branch's `wl.yaml` declares any tool, so its copies have no
`forked_from`.

| Copy | `main` | `wl-juicer-build` |
|---|---|---|
| `hardware/gen/kicad_sch.py` | Vendored from wl-sync 92714ce (22fde80, 2026-09-12); equal to 92714ce below its header | Re-synced to wl-sync 9a5fc30 (1dcef22), then 2a2df15 (3c5d4f4); equal to a49ee29 below its header |
| `hardware/gen/kicad_pcb.py` | Same, 92714ce | Same, 2a2df15; equal to a49ee29 below its header |

No local changes on either branch: the headers' "do not edit locally" held.

How it would switch: on `wl-juicer-build`, import `wl_pcbr.kicad_sch` and `wl_pcbr.kicad_pcb`
and set `LOCAL_SYMDIR`/`LOCAL_FPROOT` to its own library directory, if it has one; the bytes
it generates are unchanged. On `main`, the copies are three months older (92714ce), so its
generators would first need what `wl-juicer-build` already did. Either way, it should first
declare the copies under `tools:` with `forked_from` (at 2a2df15 for the build branch), which
it does not do today.

wl-juicer has no layout yet. `docs/judge-requirements.md` records the constraints its layout
will need the engine and the judge to express.

## wl-touchtrain

Source: main 90d1a7e. Its `wl.yaml` declares `kicad_sch` and `kicad_pcb`, both
`forked_from` wl-sync 2a2df15, and `requires: wl-sync` (for the reduced sync module, not for
these). Both copies equal wl-sync 2a2df15 below their headers, and so equal a49ee29 (neither
file changed in wl-sync between them). No local changes.

How it would switch: import `wl_pcbr.kicad_sch` and `wl_pcbr.kicad_pcb`, set
`LOCAL_SYMDIR`/`LOCAL_FPROOT` if it has a library of its own, declare `requires: wl-pcbr`
with `pinned_at` and a `why`, and drop the copies. Its generated files are unchanged. Its
`piosim` copy is not PCB code and is not affected.
