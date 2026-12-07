"""Counts for comparing router outputs: one board, or many candidates for one board.

Moved from wl-sync a49ee29 (hardware/breakout/bakeoff/count_drc.py), where it made the
counts behind that repository's router bake-off report (bakeoff-report.md §2 and §3). The
breakout's own geometry (the J45_Y line, the J45 and optocoupler-field regions), its plane
nets and its file names were fixed there; here they are the caller's.

Run with KiCad's Python (it needs pcbnew and kicad-cli), the directory holding wl_pcbr on
PYTHONPATH (wl_pcbr.kicad.run_module does this):

    python -m wl_pcbr.count_drc --project-dir DIR --name NAME \\
        [--plane-net NET ...] [--length-region NAME=x0,y0,x1,y1 ...] \\
        [--drc-region NAME=x0,y0,x1,y1 ...] [--link REL=TARGET ...] [--no-drc] BOARD...

For each board it prints one JSON object:

- `tracks_by_layer`: track pieces per copper layer, by layer id under KiCad's canonical
  name. An outside router may rename the inner layers (Quilter's export calls In1.Cu and
  In2.Cu "Ground Layer 1" and "Power Layer 2"); the id does not change. Also `vias`.
- `inner_signal_mm`: signal track length on In1.Cu and In2.Cu, every net but the
  `plane_nets`, split among the `length_regions` (below) and `elsewhere`, each track
  clipped at the regions' edges.
- `rule_areas`: each rule area's copper layers.
- `drc`: KiCad's DRC with the board's own rules, staged as wl-sync's judge stages a board:
  the board copied in as NAME.kicad_pcb beside copies of NAME.kicad_pro, NAME.kicad_dru and
  the library tables (fp-lib-table, sym-lib-table; a missing one is warned of on stderr),
  with each `links` entry made as a symlink (wl-sync's breakout needs `../lib`), and run
  as `kicad-cli pcb drc --severity-all --refill-zones`. Its `classes` count every
  violation by type; its `clearance` entries are counted by the rule they name, and by the
  first `drc_regions` entry holding the first item's position (or `elsewhere`). KiCad's
  count moves a little with the zone refill, so a re-run can differ by a few.

REGIONS are named rectangles, (name, (x0, y0, x1, y1)) in board mm, each side None for
unbounded, half-open ([x0, x1) by [y0, y1)), and taken in order: a point or a piece of
track belongs to the first region that holds it, so the regions never overlap, and
`elsewhere` is the rest. wl-sync's breakout, for example, counted its clearance entries
with [("j45", (None, 226, None, None)), ("opto_field", (55, None, None, 226))] and split
its inner lengths with [("j45", (None, 226, None, None))].
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CLI = shutil.which("kicad-cli") or "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"
ELSEWHERE = "elsewhere"
INNER = ("In1.Cu", "In2.Cu")


def _bounds(rect):
    x0, y0, x1, y1 = rect
    inf = math.inf
    return (-inf if x0 is None else float(x0), -inf if y0 is None else float(y0),
            inf if x1 is None else float(x1), inf if y1 is None else float(y1))


def place(x: float, y: float, regions=()) -> str:
    """The first region holding (x, y), half-open; ELSEWHERE if none does."""
    for name, rect in regions:
        x0, y0, x1, y1 = _bounds(rect)
        if x0 <= x < x1 and y0 <= y < y1:
            return name
    return ELSEWHERE


def _clip(p, q, rect):
    """The parameter interval (t0, t1) of segment p -> q inside `rect` (Liang-Barsky), or
    None. A segment running along an upper edge is outside, as a point there is."""
    x0, y0, x1, y1 = _bounds(rect)
    t0, t1 = 0.0, 1.0
    dx, dy = q[0] - p[0], q[1] - p[1]
    for d, lo, hi, v in ((dx, x0, x1, p[0]), (dy, y0, y1, p[1])):
        if d == 0:
            if not (lo <= v < hi):
                return None
            continue
        a, b = (lo - v) / d, (hi - v) / d
        if a > b:
            a, b = b, a
        t0, t1 = max(t0, a), min(t1, b)
        if t0 >= t1:
            return None
    return (t0, t1)


def _subtract(intervals, cut):
    out = []
    for a, b in intervals:
        if cut[1] <= a or cut[0] >= b:
            out.append((a, b))
            continue
        if a < cut[0]:
            out.append((a, cut[0]))
        if cut[1] < b:
            out.append((cut[1], b))
    return out


def split_length(p, q, length: float, regions=()) -> dict:
    """A straight track's `length` shared among `regions` in order and ELSEWHERE, by the
    fraction of p -> q each claims first. Every name is present, zero or not."""
    free = [(0.0, 1.0)]
    out = {}
    for name, rect in regions:
        iv = _clip(p, q, rect)
        got = 0.0
        if iv is not None:
            for a, b in free:
                lo, hi = max(a, iv[0]), min(b, iv[1])
                if hi > lo:
                    got += hi - lo
            free = _subtract(free, iv)
        out[name] = out.get(name, 0.0) + length * got
    out[ELSEWHERE] = out.get(ELSEWHERE, 0.0) + length * sum(b - a for a, b in free)
    return out


_RULE = re.compile(r"rule '([^']+)'|netclass '([^']+)'")


def tally(violations, regions=()) -> dict:
    """DRC violations (kicad-cli's JSON `violations`) counted by type, and the clearance
    entries by the rule they name and by the region of their first item."""
    classes, rules = {}, {}
    places = {name: 0 for name, _ in regions}
    places[ELSEWHERE] = 0
    for v in violations:
        classes[v["type"]] = classes.get(v["type"], 0) + 1
        if v["type"] != "clearance":
            continue
        m = _RULE.search(v["description"])
        r = (m.group(1) or f"netclass {m.group(2)}") if m else v["description"]
        rules[r] = rules.get(r, 0) + 1
        p = v["items"][0]["pos"]
        places[place(p["x"], p["y"], regions)] += 1
    return {"classes": classes, "clearance_by_rule": rules, "clearance_by_place": places}


def staged_drc(board: Path, project_dir: Path, name: str, regions=(), links=None) -> dict:
    """kicad-cli's DRC on `board` with the project's rules beside it (the module docstring's
    `drc`), tallied."""
    work = Path(tempfile.mkdtemp(prefix="count-drc-"))
    try:
        b = work / "stage" / "board"
        b.mkdir(parents=True)
        for rel, target in (links or {}).items():
            link = Path(os.path.normpath(b / rel))
            link.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(Path(target).resolve(), link)
        for fn in (f"{name}.kicad_pro", f"{name}.kicad_dru"):
            shutil.copyfile(Path(project_dir) / fn, b / fn)
        for fn in ("fp-lib-table", "sym-lib-table"):
            if (Path(project_dir) / fn).exists():
                shutil.copyfile(Path(project_dir) / fn, b / fn)
            else:
                # wl-sync's breakout always had both; a board without one is DRC'd without
                # it, and a footprint or symbol it would have resolved may be reported
                print(f"count_drc: no {fn} in {project_dir}; DRC runs without it",
                      file=sys.stderr)
        pcb = b / f"{name}.kicad_pcb"
        shutil.copyfile(board, pcb)
        out = b / "drc.json"
        subprocess.run([CLI, "pcb", "drc", "--severity-all", "--refill-zones", "--format",
                        "json", "-o", str(out), str(pcb)], check=True, capture_output=True)
        d = json.loads(out.read_text())
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return tally(d["violations"], regions)


def count(board: Path, project_dir: Path, name: str, plane_nets=(), length_regions=(),
          drc_regions=(), links=None, drc: bool = True) -> dict:
    import pcbnew
    b = pcbnew.LoadBoard(str(board))
    mm = pcbnew.ToMM
    canon = {pcbnew.F_Cu: "F.Cu", pcbnew.In1_Cu: "In1.Cu", pcbnew.In2_Cu: "In2.Cu",
             pcbnew.B_Cu: "B.Cu"}
    planes = frozenset(plane_nets)
    tracks, vias = {}, 0
    names = [n for n, _ in length_regions] + [ELSEWHERE]
    inner = {ln: {k: 0.0 for k in names} for ln in INNER}
    for t in b.GetTracks():
        if t.GetClass() == "PCB_VIA":
            vias += 1
            continue
        ln = canon.get(t.GetLayer(), b.GetLayerName(t.GetLayer()))
        tracks[ln] = tracks.get(ln, 0) + 1
        if ln in inner and t.GetNetname() not in planes:
            p = (mm(t.GetStart().x), mm(t.GetStart().y))
            q = (mm(t.GetEnd().x), mm(t.GetEnd().y))
            for k, v in split_length(p, q, mm(t.GetLength()), length_regions).items():
                inner[ln][k] += v
    areas = {}
    for z in b.Zones():
        if z.GetIsRuleArea():
            areas[z.GetZoneName()] = sorted(canon[l] for l in canon if z.GetLayerSet().Contains(l))
    out = {"board": str(board), "tracks_by_layer": dict(sorted(tracks.items())), "vias": vias,
           "inner_signal_mm": {k: {kk: round(vv, 1) for kk, vv in v.items()}
                               for k, v in inner.items()},
           "rule_areas": dict(sorted(areas.items()))}
    if drc:
        out["drc"] = staged_drc(board, project_dir, name, drc_regions, links)
    return out


def _region(text: str):
    name, _, rest = text.partition("=")
    vals = [None if v.strip() in ("", "-") else float(v) for v in rest.split(",")]
    if not name or len(vals) != 4:
        raise argparse.ArgumentTypeError(f"a region is NAME=x0,y0,x1,y1 ('-' unbounded): {text}")
    return (name, tuple(vals))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("boards", nargs="+", type=Path)
    ap.add_argument("--project-dir", type=Path, required=True,
                    help="the directory holding NAME.kicad_pro and NAME.kicad_dru")
    ap.add_argument("--name", required=True, help="the board's file stem")
    ap.add_argument("--plane-net", action="append", default=[])
    ap.add_argument("--length-region", action="append", type=_region, default=[])
    ap.add_argument("--drc-region", action="append", type=_region, default=[])
    ap.add_argument("--link", action="append", default=[],
                    help="REL=TARGET: a symlink beside the staged board (wl-sync: ../lib=hardware/lib)")
    ap.add_argument("--no-drc", action="store_true")
    a = ap.parse_args(argv)
    links = dict(x.split("=", 1) for x in a.link)
    for board in a.boards:
        print(json.dumps(count(board.resolve(), a.project_dir, a.name, a.plane_net,
                               a.length_region, a.drc_region, links, not a.no_drc),
                         indent=1), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
