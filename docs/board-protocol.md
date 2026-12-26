# The board protocol: gates from idea to order

How the lab takes a board from an idea to an order. Each gate has a check that must pass before
the next step starts. The lab owner asked for it on 2026-12-25.

Most of it is what the lab's boards already do. Checks A to E are new as fixed steps. Some were
prompted by the published method of commercial tools; the wording, limits and checks here are our
own. Do not copy another product's prompts, rules or software into this repository, and do not
use such a service to build these checks.

**This is a protocol, not a program.** The table says which checks have code in wl-pcbr. Where
there is none, do the check by hand, write down how, and say so in the board's report.

## The gates

| # | Gate | Passes when | Code here |
|---|---|---|---|
| 1 | Requirements | Each has a number or a yes/no test. Open questions are listed. Check E's limits are declared | none |
| 2 | Parts | Every value and pin is read from the maker's datasheet. Check A passes | none |
| 3 | Schematic | ERC is clean, and the netlist matches an expected list written independently of the generator | none; per board |
| 4 | Placement | Unique references; no overlapping courtyards or pads; no part over another part's hole; each package matches its footprint; repeated groups stand in pin order. Check B passes | none for the checks ([judge-requirements.md](judge-requirements.md) §5); B's engine is in `route/` |
| 5 | Routing | Each stage comes from a route file and is graded, and every pad still open can still get out. Rules C and D | driver and engine, **four copper layers**; **no judge here**, each board needs its own ([judge-plan.md](judge-plan.md)) |
| 6 | Finished copper | Zones are refilled **and saved**. KiCad's DRC on that file, with the board's own rules shown to be loaded (a planted fault is caught), finds nothing unconnected and no violation, except those on a written list with a reason each. No copper lies under mounting hardware (below). Check E passes | `count_drc.py` counts and gives no verdict; `route/plane_necks.py` measures necks; none for E |
| 7 | Release | See below | `export_fab.py`: every copper layer the board declares. No read-back |

**Gate 7 passes when**
- every check has passed on the exact saved board the files are made from;
- the files have been read back with a tool other than the exporter: every copper layer of the
  board is there, drills line up with pads, and each part's side, rotation and pin 1 are right;
- if the board goes in an enclosure: the board is exported with `kicad-cli pcb export step`,
  each boss meets a drilled hole, **and its mirror image does not** (if the hole pattern is
  symmetric, use a feature that is not, such as a connector opening);
- a separate reviewer has signed;
- check A has passed again on the day of the order. If the assembler buys the parts, its
  written confirmation, dated, for this quantity, the exact order code and no substitution,
  counts instead of the distributor's **stock** figure. Life cycle is still checked.

`export_fab.py` reads the copper layers from the board, compares their number with KiCad's own
count, and refuses a stack it cannot name. **Older copies may plot a fixed list of four, so a
six-layer board loses two without a warning: check yours.** It does not refill zones or run DRC. The
lab has paid for the layer list once (wl-sync `docs/learnings.md`, "An exporter's layer list goes
stale when the board gains layers") and for a mirrored enclosure once (wl-xtilt
`docs/lessons-for-future-projects.md`, "Tests that share a mistake all pass").

**Gate 7, parts on the bottom.** In KiCad 10.0.5's position file a part's angle runs
counterclockwise seen from above, on both sides. A bottom part is mirrored top to bottom first, then
turned. The board file already holds its pads that way; the library's pads are not mirrored yet. A
reader that mirrors the board file's pads again puts them wrong (1.9 mm on a SOT-23). The check
needs two controls, both a bottom part at an odd angle with pin 1 known: one turned wrongly, which
must be caught, and one that is right, which must pass. Parts at 0 degrees on the top prove nothing
about it. (Found by wl-xarcade and wl-xcon, 2026-12-26; repeated here on six SOT-23 parts, both
sides, at 0, 30 and 90 degrees.)

**Before paying,** a person looks at the assembler's placement preview: every bottom part and every
polarized one. How a board house reads the angles shows only there. PCBWay's help page does not
state the positive direction, the 0-degree pose or pin 1 (reported by wl-xcon, 2026-12-26).

**Gate 6, mounting hardware.** On both faces, no copper lies under a screw head, washer or standoff,
taken at its largest size and off-center by the hole's play, plus the board's clearance. The only
exception is copper of the net the hardware is meant to join. Solder mask does not count as
insulation. Best: put a keep-out of that size in the hole's footprint, so that DRC checks it.
KiCad's rules see only the hole, unless the footprint carries such a keep-out. wl-xarcade's carrier,
revision 1, passed DRC and a review with a +12 V track under a metal screw head (reported by
wl-xarcade, 2026-12-26).

**At every gate**
- A separate reviewer, person or agent, gets the files and not the designer's conclusions. An
  open serious finding blocks the next gate.
- Try a change on a copy first. The board changes only when the copy passes.
- A new check ships with a control: a planted fault it must catch.
- A figure measured from a layout names the board file it was measured on. At gate 7 all of them
  are measured again on the released file.
- Passing every check does not prove how a board behaves. Build one, test it, then build the rest.

## The new checks and rules

### A. Stock and life cycle, for every order code
At gate 2 and again on the day of the order, record for each order code: the date, the
distributor, the stock against the number needed plus spares, the life cycle status, and a second
source or "none".

**Fail** on obsolete, not recommended for new designs, or too little stock. A lookup that fails or
returns nothing is also a fail. An exception names what will be bought instead and where; a
substitute has its pinout, footprint and ratings checked against its own datasheet.

"None" as the second source is allowed if the stock covers the need plus spares and the lab owner
is told before the order. The report lists every such part.

### B. The wiring trial, while parts can still move
Before a placement is approved, route the board roughly on a copy. The copper is thrown away; only
the report counts.
- Use the real clearances, layers and keep-outs. A trial with easier rules proves nothing.
- Try every net **together**, power included, in one trial stage: `driver.py route N` stops at the
  first stage that fails. The engine here models four copper layers.
- Test each pad's way out on the bare board first. A pad that fails there shows a fault of the
  test, not a wall.
- At each narrow place, compare the tracks that must pass with the tracks that fit.

**Pass:** nothing fails. If the wires cannot fit, move parts and run the trial again; a plan is
not enough. If the search failed though there is room, show the room, and the reviewer decides.

*Why:* on the sync box's breakout board, the longest routing delays were places where the wires
could not fit, found only during routing. A better router does not get past such a wall.

### C. Supply ways first, then hardest first, and one list of relaxed rules
- First lay or reserve a way out for each supply pin. A reserved way must be the one the later
  stage will really use.
- Then route by how few ways a connection has, not by how easy it is: matched and sensitive nets,
  crossings between grounds, dense connectors.
- Keep one list of every rule that was relaxed: where, from what to what, why, and who allowed
  it. The release review reads it. Nothing is relaxed silently.

### D. A blocked wire is explained
"No path" is not a report. Name the pad that is shut in, what shuts it in (net, layer, distance),
and whether that is fixed (a part, a hole, a rule) or movable (a track, a later stage). Then say
which change would open it.

*Code:* partly. `route/negotiate.py` names what walls a connection in. It does not give the
distance, say whether the blocker can move, or suggest a change. The driver names only nets and
pads.

### E. Voltage drop and heat in the finished power copper
From the real copper, zones filled, for each supply net **and its return**, with all loads that
can run together at their worst case:
- the voltage at the worst pin, from the lowest input voltage, counting copper, vias and every
  part in series (connector, fuse, protection, ferrite), against the minimum supply voltage of
  the load at that pin;
- the current density and temperature rise at **every** neck and via group that carries real
  current, not only the narrowest. Vias in a group do not share equally;
- each hot part's temperature, from the air temperature inside the enclosure, against its limit;
- that the copper survives a fault for as long as the fuse needs to open;
- faults **below** the fuse's current. Take the largest current the fuse, or a faster limit, may
  carry without ever opening, and the power it can put into one spot at that rail's voltage. Say
  what ends it (a limit, a sensor, software, a person) and after how long. It is an open finding
  if the copper or a part passes its declared temperature limit before then. (From wl-xreward's
  fast pump circuit, where a simulated short of 1 to 3 ohm may never open the fuse.)

Use copper's resistance when hot (about 0.39 % more per °C), the minimum finished thickness of
each layer and the minimum via plating. Check one result by hand with a different method. The
control is a neck cut into a plane. A width rule or a power budget does not replace this: neither
sees such a neck.

## For a board that is already under way
Do not restart it. Do A, E and gate 7 before the order. Keep C's list and follow D from now on.
Do B only if parts can still move. If it is skipped, say so in the report; gate 7 does not then
need it.

## To be built here
Each with controls: E; A; B; and D's distance, movable or fixed, and suggested change. Until then, a board that
writes one of these declares it under `tools:` in its `wl.yaml`, so the others can find it.
