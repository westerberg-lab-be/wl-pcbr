# What a judge must do: lessons the lab has paid for

A judge grades a board, or one stage of one, and its verdict is what lets a stage be accepted
without a person reading the copper. The lessons below were each paid for on a lab board. They
are requirements for wl-pcbr's judge framework (`docs/judge-plan.md`), and each says which
part of v0 meets it today. Most are not met yet, because the judge framework is not in v0.

Sources, read 2026-12-07:

- **[witness]** wl-xreward (then wl-juicer) `docs/verifying-the-witness.md`, branch `wl-juicer-build` at
  134ff0a (westerberg-lab-be/wl-juicer). Its table "The one thing that has gone wrong,
  seventeen times" and its section "What follows from that" (rules 1 to 6).
- **[shook]** wl-shook `docs/lessons-for-future-projects.md`, local main 4a6fdfa, sections
  §1, §3, §3a, §5, §5a, §6, §6a, §7 and §10a.
- **[shook-fab]** wl-shook fab-prep: `docs/superpowers/plans/2026-12-06-wl-shook-fab-prep.md`
  (its constraints list), `hardware/gen/gen_shook_pcb.py` (`FAB_REF_MIN_MM`,
  `fab_references()`), `hardware/gen/export_fab.py` and `tests/test_export_fab.py`, all at
  4a6fdfa. The fab-output lessons the controller listed under §10a are, in the committed
  file, partly in §10a and partly only in these files; each is cited where it is written.
- **[wl-sync]** wl-sync a49ee29, `hardware/gen/judge_layout.py` and its tests.

## 1. Check the real property, not a proxy

> "Every defect that survived into a commit survived because a check encoded the same
> assumption as the claim it was checking." [witness, "The one thing that has gone wrong"]

The witness's isolation test asserted net membership (no MCU on the net named `WITNESS_OUT`);
the property was reachability, and the MCU reached the line through two buffers.
[witness, rows "Wrong property"]

For a board this means:

- **Isolation is geometry and connectivity on every layer.** A barrier holds when there is a
  geometric gap of the required width and no copper path across it, on every copper layer,
  inner planes and zones included. A check on outer-layer tracks alone, or on net names, is a
  proxy. The nearest copper to an edge or a hole is often an inner plane [shook §10a,
  "Measure clearances to the line ... and say which copper"].
- **A keep-out checked on F.Cu only is not checked.** A rule area's layers are part of the
  rule; the check must read them from the board and test each.
- **A courtyard is not an extent, and a pad's size is a bounding box, not copper.** A BNC's
  9.65 mm body hole sat 12.7 mm from its pin, outside its own courtyard, and landed on two
  op-amps; the courtyard-overlap check passed. A circular pad fills π/4 of its `size`, so
  tracks ended up to 0.4 mm off copper. [shook §3, §3a] Each check names which extent it uses.
- **A pour is a plane only once it is filled and checked as one connected region.** On two
  layers, preferred-direction tracks cut the pour into eight pieces; a ground pad joined to a
  10 mm² island is open. The fill, not a prediction of it, is the authority:
  route, fill, repair, fill, check. [shook §7]

v0: `route/plane_necks.py` measures a filled pour's pieces and necks by erosion, on the fill
KiCad makes. `zone_fill.py` makes fills repeat. Nothing yet checks isolation, keep-out layers
or courtyard-versus-pad extents.

## 2. Keep what is expected independent of what is judged

The expected connectivity must come from a source the board's generator did not write: the
schematic, exported to a netlist by kicad-cli. A check that reads both sides through the
repository's own parser shares that parser's mistakes. wl-shook's enclosure was mirrored in Y
for months and every test passed, "because each read the board through the same mirrored
map"; the check that held exported the board with kicad-cli and required each boss to fall in
a hole and its mirror image not to. [shook §10a, first item]

Rank and accept only on the independent checker (KiCad's DRC, plus the fab's DFM rules),
never on the router's own report. wl-shook's router reported "0 of 82 nets unrouted"; DRC
found 54 missing connections, because ground-pad failures were recorded in a field the
summary did not read. [shook §1]

v0: `tests/test_kicad_files.py` checks a generated schematic and board against each other
through kicad-cli's netlist and pcbnew, not through this package's own reading. `count_drc`
counts KiCad's DRC with the board's own rules. The driver's connectivity line is KiCad's
count after a fill. The judge framework will take expected connectivity from an exported
netlist (plan, step 3).

## 3. Every check has a negative control that fails without its fix and does not pass for free

> "Every negative control must fail without its fix, and must not pass for free. ... Check
> both directions — disable the fix, and disable everything else." [witness, rule 4]

Two witness controls were passing by accident, because a different mechanism refused the case
anyway. The eleventh instance was caught only by running a control with its fix removed.
[witness, rule 4 and the closing section]

v0: wl-sync's judge proves its rules were loaded with a control (DRC-RULES: one track only a
custom rule can flag) [wl-sync judge_layout.py `drc_gates`]; the plan keeps it, with the
control rule a parameter. The ported tests follow the pattern: the driver's refusals each
have a control that builds (`tests/test_driver.py`), the neck check finds a planted pocket
(`tests/test_plane_necks.py`), and each wl-shook export_fab fix was red before it was green.

## 4. Find the missing axes

A 260-configuration sweep reported 0 % under-delivery where the build lost up to 46.5 %,
because every configuration sat at one phase. [witness, rows "Missing axis"] For a judge the
axes that go missing are what it was not asked to look at:

- **Refuse stale or unfilled zones.** A judged fill must be the one the board's rules make
  now. The judge fills before DRC with the ordered fill [wl-sync `prefill`]; it must refuse a
  board whose fills are missing rather than judge empty pours.
- **Partial mode must say exactly what it judged.** Judging a stage, the judge sets aside
  unconnected items on nets the stage has not finished; it must print how many it set aside,
  on which nets, and where DRC's own 499-item cap may hide one [wl-sync `drc_gates`].
- **Tell "the geometry forbids it" from "the search lost".** Ten pads could not escape an
  empty board, from half a cell of conservatism; eight passes were spent tuning the search.
  Ask whether the objective is achievable with the soft constraints removed, and use
  single-obstacle ablation before changing placement. [shook §6, §6a] A plateau at a
  constant number is a signal [shook §5a].
- **A benchmark inherits every bug present when it ran.** [shook §5a]

v0: the driver's stage contract (`complete.nets`, `touched.nets`, `due.txt`) is what a
partial judge reads, and `count_drc` stages DRC with `--refill-zones`. The judge itself is
planned.

## 5. Pre-route invariants

Checked on the placed board, before any routing, every time:

- **Reference designators are unique across sheets.** A cross-sheet collision passed ERC, the
  netlist contract tests and the reachability walk, because "it had always been true".
  [witness, row "Unchecked invariant"]
- **Every courtyard encloses its own pads, no two parts' pads overlap, nothing sits in
  another part's hole.** The first is the precondition every courtyard check depends on.
  [shook §3]
- **A part number's package matches the footprint placed.** [shook §3, "Related"]

v0: none of these is checked by wl-pcbr. wl-sync's placement checks are board-specific
(`check_breakout_placement.py`); the plan makes these three a generic pre-route gate.

## 6. Recompute counts from the source every run

> "Count parts every time, do not copy the count." [witness, rule 6]

A package count drifted from 34 to 44 across three rounds with nobody adding it up, and two
documents carried stale figures. A budget that sums currents into a node read one comparator
input where the netlist had three. [witness rule 6; shook §10a, "Count every input"]

v0: the driver's connectivity, stamp counts and contract are recomputed each build; the tests
derive expected counts from the fixture.

## 7. Prefer structural checks to tuned thresholds

> "When a fix needs a number tuned, the property has not been found yet." [witness, rule 5]

Where a rule leaves a number open, the judge states its reading and marks it as the judge's
(wl-sync's `[judge's reading]`), so a reading is never mistaken for a sourced value.

## 8. Fab outputs

- **One origin for every file.** wl-shook sets the board's aux origin at the lower-left
  corner, PCBWay's centroid frame, and plots every file from it, the drill file included
  (`--drill-origin plot`); `check_place_origin()` refuses any other origin. [shook-fab,
  export_fab.py header item 4] Not in v0 (`docs/porting.md`).
- **No fab-layer reference text on parts that are not on the BOM.** Mounting holes and test
  pads lose their F.Fab `${REFERENCE}`: H1's overstruck U5's on the assembly drawing.
  [shook-fab, `fab_references()`]
- **F.Fab references at least 0.5 mm**, so the autoscaled A3 drawing prints each at least
  1.5 mm tall. [shook-fab, `FAB_REF_MIN_MM`]
- **A test that the drawing's references do not overlap**, read back from the PDF
  (pdftotext with bounding boxes), with a control that must find the collisions.
  [shook-fab, tests/test_export_fab.py; shook §10a, "Hidden silk references"]
- **Byte-for-byte determinism**: two runs give the same bytes. v0: `export_fab` rewrites
  every write-time stamp, and `tests/test_export_fab.py` exports the tiny board twice and
  compares every file.
- **The generator rewrites `.kicad_pro`; restore it, do not commit it.** [shook-fab, fab-prep
  plan, constraints: "two runs must be byte-identical, with `shook.kicad_pro` restored from
  git and never committed"] In wl-sync and in v0's driver the generator writes the project
  file into the build directory and the driver copies it back only when it differs; a
  project should keep its committed `.kicad_pro` the source.

## 9. Constraints wl-xreward's layout will need expressed

Recorded so the engine and the judge can express them. Not built. Rule IDs are wl-juicer's
design spec's (`docs/superpowers/specs/2026-09-12-wl-juicer-design.md` at 134ff0a, "Rules
that become placement constraints at layout").

| Constraint | Source | Engine | Judge |
|---|---|---|---|
| Four layers (SU-001) | spec, same section | Yes: 4-layer grid, per-net layers | n/a |
| Part count: none stated. wl-juicer's counts differ by method (BOM-export rows, unique sheet references, symbol references); per §6, a count is cited only with its method and commit | | Not a limit known to bind | Counts from source (§6) |
| A copper gap under each of U6 and U9 on every layer, between pins 1-2 and 3-4: no plane, pour, track or via of either side crosses the package centre line, and the gap width and layers checked are recorded. The cable side is a `CHASSIS` island on every plane layer with `GND` pulled back behind that gap | the gap: wl-juicer plan `docs/superpowers/plans/2026-09-12-wl-juicer.md` Task 12 Step 9f (ruling R-L60, spec §7.2); the `CHASSIS` island and `GND` pull-back: spec BE-003 | A keep-out on every layer, per part: rule areas exist; a per-part gap is drawn by the generator | Isolation check (§1): gap plus no copper path, all layers |
| `GND_ISO` island at least 8 mm from side-1 copper, inner planes cut back under it; no copper between the isolator's pin rows (ISO-KO) | spec, ISO-KO | Clearance rule between net groups, every layer; zones cut back | Same isolation check; refuses an inner plane under the island |
| The motor drive, its bulk capacitance and its heatsinks in one corner with their own return, joined to logic ground at a single point | wl-juicer plan Task 12 Step 1 (a layout instruction, no rule ID); the spec's single-point rule, §7.2/GP-005, is the separate `GND`–`CHASSIS` bond through R13 | Net tie or a fixed copper join | Reachability: exactly one join between the two domains |
| Step clock on an inner layer, net under 100 mm, every segment at least 10 mm from either BNC (CK-001/002/003) | spec, CK row | `layers(net)`; length is a search outcome, not a constraint | Length and distance measurement per net |
| ESD parts within 10 mm of the connector they protect (ES-001) | spec, ES-001 | Placement, the generator's | Distance from part to connector |
