# Plan: the judge framework, from wl-sync's judge_layout.py

Status: planned, not built. v0 holds no judge code. This page is the plan for moving the
judge's generic machinery out of wl-sync, written so the work can start without reading
judge_layout.py first. The board readings stay in wl-sync.

## Why it is not in v0

`hardware/gen/judge_layout.py` at wl-sync a49ee29 is 3481 lines, and the generic machinery is
tangled with the breakout throughout:

- It imports the breakout's placement checker as `cbp` (`check_breakout_placement.py`) and
  reads 17 of its names: `REPO`, `read_board`, `run_checks`, `PANEL`, `STRADDLERS`,
  `MOUNTING_HOLES`, `REGIONS`, `SPLIT_X`, `INTAN_LINE_Y`, `SEED_DOMAIN`, `derive_domains` and
  others.
- The DRC gate's rules-loaded control is the breakout's own: a 0.5 mm track on `P5_RAW` that
  only the rule "N-1 INLET track width" can flag. The accepted DRC set is the breakout's (24
  `silk_edge_clearance`, all on its straddlers).
- `CLASSES` (which clauses are prohibitions and which requirements, and the nets each
  requirement needs) is one table for the breakout's checks, read by the generic
  partial-mode logic in `Judge.classify()`.
- `FIXED` compares the breakout's fixed parts (`cbp.PANEL`, `cbp.STRADDLERS`, `NT1`, `J1`)
  and lets mounting-hole keep-outs be added.

Moving it in a few hours would have meant moving it broken or moving the breakout with it.
Items 1 to 3 of v0 were done instead, and this plan written.

## What moves, and what stays

Moves to `wl_pcbr/judge/` (generic):

| Piece | judge_layout.py at a49ee29 | Becomes |
|---|---|---|
| Board model | `Model`, `Seg`, `Via`, `Pad`, `Island`, `_arc_points`, geometry helpers (`mst_length`, `seg_point_dist`, `rect_poly`, `overlap_mm2`, `bbox_hit`), `MAXERR` | `judge/model.py`. Unchanged but for imports. `MAXERR` asserted equal to `route.plane_necks.MAXERR_NM`. |
| Net graph | `NetGraph` (pads, tracks, vias, zone islands as nodes; `shortest`, `path`, `is_contact`) | `judge/graph.py` |
| Results | `Result`, PASS/FAIL/N/A/NOT CHECKED/PENDING, `reading_mark()`, `as_dict()` | `judge/result.py` |
| Partial mode | `Judge.classify`, `_due`, `state`, `na_if`, `check_class`, `clause_keys`; `--complete-nets`, `--touched-nets`, `--due` | `judge/partial.py`, with `CLASSES` a parameter: the board passes its table |
| DRC staging | `stage()`, `run_drc()`, `prefill()` (ordered fill), `split_unconnected()`, `DRC_NET` | `judge/drc.py`. `stage()` takes the project directory, the stem and links, as `count_drc.staged_drc` already does; one staging function serves both. |
| DRC-RULES control | the control half of `drc_gates()` | `judge/drc.py`: a `RulesControl(net, layer, width, rule_name)` the board supplies; the gate fails unless DRC flags that track under that rule |
| DRC gate | the class comparison in `drc_gates()` | Accepted set a parameter (`{type: count}`), with an optional per-class predicate (the breakout's "only on straddlers") |
| Gates | `connectivity_gate`, `net_lists_gate`, `region_gate`, `listed_unconnected` | `judge/gates.py` |
| FIXED | `Judge.fixed()` | `judge/fixed.py`: refs to hold, edges, rule areas, and a predicate for rule areas that may be added |
| Neck measure | `Judge.neck()` | Uses `route.plane_necks` (one implementation, not two) |
| CLI and exit codes | `main()`: board, `--baseline`, `--reference`, `--nets`, `--region`, partial flags, `--json`, `--skip-drc`, `--allow-not-checked`; exit 0 only when every gate and check is PASS or N/A (or PENDING in partial mode); 2 on a bad argument | `judge/cli.py`, taking a board spec (below) |

Stays in wl-sync: every board reading (G-*, N-*, K-*, B-*, S-*, P-*, X-*), `READINGS` and the
user's acceptance of them, `CLASSES`'s entries, `NOT_JUDGED`, the breakout's constants
(`SPLIT_X`, `CORRIDOR_Y`, `PLANE_NETS`, ...), `check_breakout_placement.py`, and the
kicad-happy layer (advisory, and tied to one installed plugin path).

## The board spec

What a board gives the framework, as a Python object its own judge module builds:

```python
JudgeSpec(
    name="breakout",                        # the stem
    project_dir=Path("hardware/breakout"),  # .kicad_pro, .kicad_dru, library tables
    links={"../lib": "hardware/lib"},       # beside the staged board
    rules_control=RulesControl("P5_RAW", "B.Cu", 0.5, "N-1 INLET track width"),
    accepted_drc={"silk_edge_clearance": 24},
    accepted_drc_where={"silk_edge_clearance": on_straddlers},
    fixed=FixedSpec(refs=[...], may_add_rule_area=is_mounting_hole_keepout),
    placement_gate=run_placement_checks,    # optional: the board's own pre-route checks
    checks=[Check("G-1", "title", fn, cls=PROHIBITION, needs=...), ...],
    classes=CLASSES,
)
```

## Steps

Each step lands with tests on the tiny board (`tests/fixtures/tiny`), and each check with a
negative control that fails without it (`docs/judge-requirements.md` §3).

1. **Model, graph, result.** Move them. Tests: the tiny board's segments, vias, pads and
   islands counted from pcbnew independently; `NetGraph.shortest` on a hand-routed net.
2. **DRC staging and DRC-RULES.** One staging function for the judge and `count_drc`. Tests:
   the control (a 0.4 mm track on `PWR_MID`, which only the tiny rules' `W-3` width rule can
   flag) is flagged with the rules loaded, and the gate FAILs when the staged `.kicad_dru` is
   left out.
3. **Connectivity and NET-LISTS.** Expected connectivity from the schematic's netlist,
   exported by kicad-cli (`docs/judge-requirements.md` §2), not from the board. KiCad's count
   after the ordered fill. Refuse a board whose zones are unfilled or stale (§4). Tests: the
   tiny project's stage files; a dropped track is counted; copper on a net in neither list
   fails NET-LISTS.
4. **Partial mode.** `classify()` with `CLASSES` passed in. Tests: a requirement PENDING
   until its nets are complete; a DUE clause judged on present copper; the print says how
   many unconnected items were set aside and on which nets.
5. **FIXED.** Tests: a moved part, a changed outline and a changed rule area each fail; an
   allowed added rule area passes.
6. **Generic pre-route gate** (new; `docs/judge-requirements.md` §5): unique references,
   courtyards that enclose their pads, no pad overlaps, nothing in another part's hole. Each
   with a planted violation as its control.
7. **CLI.** `python -m wl_pcbr.judge --spec module:SPEC BOARD [...]`, the same flags and exit
   codes. JSON output unchanged in shape.
8. **Equivalence with wl-sync.** wl-sync's judge rebuilt on the framework (its readings and
   spec in wl-sync), run on wl-sync's committed board at each committed stage, must give the
   same JSON as judge_layout.py at the same commit, check by check. This is the step that
   proves the move. It is wl-sync's work, after rev B settles (`docs/porting.md`).

Then the requirements that are new rather than moved: the isolation check (gap plus no copper
path, every layer), keep-out layers read from the rule area, and length and distance
measurements per net (wl-juicer's CK and ES rules).

## Estimate

Steps 1 to 5 move code that exists and has tests in wl-sync; most of the time is cutting the
`cbp` and `BREAKOUT` references and porting the tests to the tiny board: two to three days.
Steps 6 and 7: a day. Step 8 depends on rev B. The new checks after it are their own tasks.
