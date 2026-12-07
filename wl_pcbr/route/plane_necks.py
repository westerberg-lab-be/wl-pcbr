"""The planes' necks, measured as the judge measures them (task R12 fix round 1). KiCad's
Python only.

    python -m hardware.gen.route.plane_necks [--fills] PLACED OUT.json NET:LAYER[,...] ROUTE...

PLACED is the placed board (the generator's), each ROUTE a route file applied onto it in
order (board_io.apply_to, which fills the zones as the driver does). For each NET:LAYER the
pour's fill is eroded as judge_layout.Judge.neck() erodes it: the islands' union deflated by
half of each width (0.1 mm steps to 2.0 mm, then 2.5), round corners, the judge's MAXERR,
counting only pieces of NECK_PIECE_MM2 (the judge's, 5 mm2) or more. OUT.json holds, per
NET:LAYER, the base count of such pieces and every width up to 2.5 mm at which that count
rises, with the pieces other than the `base` largest: each piece's area and bounding box, mm.
A piece listed at width w hangs on the rest by a neck narrower than w. Each piece's
`necks` are what that erosion step took away near it; its `joins` (task R13's final fix) are
the true necks among them: the parts taken away that touched both the piece and another piece
of NECK_PIECE_MM2 or more, which is where the piece was joined to the rest. A piece listed
again at a wider step, having split off at a narrower one, has no joins unless it splits
again there.

A stage calls it through `measure()` (the engine's Python, which has no pcbnew), with its
route result written beside the earlier stages' route files. With --fills (`fills()`, task R13)
OUT.json holds each NET:LAYER's fill instead: its islands as rings of [x, y], mm.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

STEPS = [round(0.1 * k, 1) for k in range(1, 21)] + [2.5]
NECK_PIECE_MM2 = 5.0          # judge_layout.Judge.NECK_PIECE_MM2 (checked in main())
MAXERR_NM = 5000              # judge_layout.MAXERR
ROOT = Path(__file__).resolve().parents[3]
KICAD_PY = Path(os.environ.get(
    "WL_KICAD_PYTHON",
    "/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/"
    "bin/python3"))


def _pieces(poly, pcbnew, index: bool = False) -> list:
    """The outlines of NECK_PIECE_MM2 or more, largest first; with `index`, each with its
    outline's index in `poly` as "k"."""
    out = []
    for k in range(poly.OutlineCount()):
        a = poly.Outline(k).Area() / 1e12
        if a >= NECK_PIECE_MM2:
            bb = poly.Outline(k).BBox()
            mm = pcbnew.ToMM
            out.append({"mm2": round(a, 1), "box": [round(mm(bb.GetLeft()), 2),
                                                    round(mm(bb.GetTop()), 2),
                                                    round(mm(bb.GetRight()), 2),
                                                    round(mm(bb.GetBottom()), 2)]}
                       | ({"k": k} if index else {}))
    return sorted(out, key=lambda p: -p["mm2"])


def necks_of(b, specs) -> dict:
    """{NET:LAYER: {"base": n, "splits": [{"width": w, "pieces": [...]}]}} on a filled board."""
    import pcbnew
    out = {}
    for spec in specs:
        net, layer = spec.split(":")
        lid = b.GetLayerID(layer)
        poly = pcbnew.SHAPE_POLY_SET()
        for z in b.Zones():
            if z.GetIsRuleArea() or z.GetNetname() != net or not z.IsOnLayer(lid):
                continue
            fp = pcbnew.SHAPE_POLY_SET(z.GetFilledPolysList(lid))
            fp.Unfracture()
            for i in range(fp.OutlineCount()):
                poly.Append(fp.UnitSet(i))
        base = len(_pieces(poly, pcbnew))
        splits = []
        prev = None
        for w in STEPS:
            d = pcbnew.SHAPE_POLY_SET(poly)
            d.Deflate(pcbnew.FromMM(w / 2), pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, MAXERR_NM)
            ps = _pieces(d, pcbnew, index=True)
            if len(ps) > base:
                big = [pc["k"] for pc in ps]
                for pc in ps[base:]:
                    pc["necks"] = _necks(prev, d, pc["box"], pcbnew)
                    pc["joins"] = _joins(prev, d, pc["k"], big, pc["box"], pcbnew)
                splits.append({"width": w, "pieces": ps[base:]})
            for pc in ps:
                pc.pop("k")
            prev = d
        # every island of the fill, of any size, with its area and box (the judge's island
        # count; task R12c: a 1 mm2 island beside a header pin is no neck at all)
        isl = []
        for k in range(poly.OutlineCount()):
            bb = poly.Outline(k).BBox()
            isl.append({"mm2": round(poly.Outline(k).Area() / 1e12, 2),
                        "box": [round(pcbnew.ToMM(v), 2) for v in (
                            bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom())]})
        out[spec] = {"base": base, "splits": splits,
                     "islands": sorted(isl, key=lambda i: -i["mm2"])}
    return out


def _necks(before, after, box, pcbnew) -> list:
    """Where a piece that splits off between two erosions was joined: the parts of the
    earlier erosion (`before`) that the later one (`after`, grown back by 0.1 mm to take up
    the 0.05 mm by which every edge moved) no longer covers, near the piece's box. Each is
    given by its bounding box's centre, mm."""
    if before is None:
        return []
    mm, nm = pcbnew.ToMM, pcbnew.FromMM
    grown = pcbnew.SHAPE_POLY_SET(after)
    grown.Inflate(nm(0.1), pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, MAXERR_NM)
    gone = pcbnew.SHAPE_POLY_SET(before)
    gone.BooleanSubtract(grown)
    x0, y0, x1, y1 = box
    out = []
    for k in range(gone.OutlineCount()):
        bb = gone.Outline(k).BBox()
        cx, cy = mm(bb.Centre().x), mm(bb.Centre().y)
        if gone.Outline(k).Area() / 1e12 > 0.002 and x0 - 1.0 <= cx <= x1 + 1.0 \
                and y0 - 1.0 <= cy <= y1 + 1.0:
            out.append([round(cx, 2), round(cy, 2)])
    return sorted(out)


def _joins(before, after, k, big, box, pcbnew) -> list:
    """The true necks of `after`'s outline `k` (a piece that splits off between two erosions):
    each part that the step took away (as _necks() finds them) which touches both outline k
    and another of the outlines `big` (the pieces of NECK_PIECE_MM2 or more), given by its
    bounding box's centre, mm. A part that touches only the piece is a sliver of its own edge
    gone, and one that touches only a fragment under NECK_PIECE_MM2 joins nothing the judge
    counts."""
    if before is None:
        return []
    mm, nm = pcbnew.ToMM, pcbnew.FromMM
    grown = pcbnew.SHAPE_POLY_SET(after)
    grown.Inflate(nm(0.1), pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, MAXERR_NM)
    gone = pcbnew.SHAPE_POLY_SET(before)
    gone.BooleanSubtract(grown)
    # each counted outline, grown a little past the 0.1 mm above so that a part taken away
    # overlaps the outlines it lay between
    outs = {}
    for j in big:
        o = pcbnew.SHAPE_POLY_SET()
        o.AddOutline(after.Outline(j))
        o.Inflate(nm(0.12), pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, MAXERR_NM)
        outs[j] = (o, o.BBox())
    x0, y0, x1, y1 = box
    out = []
    for g in range(gone.OutlineCount()):
        if gone.Outline(g).Area() / 1e12 <= 0.002:
            continue
        bb = gone.Outline(g).BBox()
        cx, cy = mm(bb.Centre().x), mm(bb.Centre().y)
        if not (x0 - 1.0 <= cx <= x1 + 1.0 and y0 - 1.0 <= cy <= y1 + 1.0):
            continue
        part = pcbnew.SHAPE_POLY_SET()
        part.AddOutline(gone.Outline(g))
        touch = set()
        for j, (o, obb) in outs.items():
            if obb.Intersects(bb):
                c = pcbnew.SHAPE_POLY_SET(part)
                c.BooleanIntersection(o)
                if c.OutlineCount():
                    touch.add(j)
        if k in touch and len(touch) >= 2:
            out.append([round(cx, 2), round(cy, 2)])
    return sorted(out)


def fills_of(b, specs) -> dict:
    """{NET:LAYER: [[outline, hole, ...], ...]}: each island of the pour's fill as rings of
    [x, y] in mm (task R13: where a via of the net reaches its plane)."""
    import pcbnew
    out = {}
    for spec in specs:
        net, layer = spec.split(":")
        lid = b.GetLayerID(layer)
        polys = []
        for z in b.Zones():
            if z.GetIsRuleArea() or z.GetNetname() != net or not z.IsOnLayer(lid):
                continue
            f = pcbnew.SHAPE_POLY_SET(z.GetFilledPolysList(lid))
            f.Unfracture()
            for k in range(f.OutlineCount()):
                rings = [f.Outline(k)] + [f.Hole(k, h) for h in range(f.HoleCount(k))]
                polys.append([[[round(pcbnew.ToMM(r.CPoint(i).x), 4),
                                round(pcbnew.ToMM(r.CPoint(i).y), 4)]
                               for i in range(r.PointCount())] for r in rings])
        out[spec] = polys
    return out


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(ROOT / "hardware" / "gen"))
    import judge_layout as jl
    assert jl.Judge.NECK_PIECE_MM2 == NECK_PIECE_MM2 and jl.MAXERR == MAXERR_NM, \
        "plane_necks no longer measures as the judge does"
    from hardware.gen.route.board_io import _load, apply_to
    want_fills = argv[0] == "--fills"
    placed, out, specs, *routes = argv[1:] if want_fills else argv
    b = _load(Path(placed))
    apply_to(b, [Path(f) for f in routes])
    got = fills_of(b, specs.split(",")) if want_fills else necks_of(b, specs.split(","))
    Path(out).write_text(json.dumps(got, indent=1) + "\n")
    return 0


def measure(placed: Path, route_files: list, specs: list) -> dict:
    """Run main() in KiCad's Python; route_files may hold RouteResult objects, written to
    temporary files in order."""
    return _run(placed, route_files, specs, [])


def fills(placed: Path, route_files: list, specs: list) -> dict:
    """fills_of() on the placed board with the route files applied (main(), --fills)."""
    return _run(placed, route_files, specs, ["--fills"])


def _run(placed: Path, route_files: list, specs: list, flags: list) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        files = []
        for k, f in enumerate(route_files):
            if not isinstance(f, (str, Path)):
                p = Path(tmp) / f"r{k:02d}.json"
                p.write_text(f.to_json())
                f = p
            files.append(str(f))
        out = Path(tmp) / "necks.json"
        p = subprocess.run([str(KICAD_PY), "-m", "hardware.gen.route.plane_necks", *flags,
                            str(placed),
                            str(out), ",".join(specs), *files], cwd=ROOT, capture_output=True,
                           text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
        if p.returncode != 0:
            raise RuntimeError(f"plane_necks failed:\n{p.stderr[-3000:]}")
        return json.loads(out.read_text())


def first_split(m: dict):
    """The narrowest width at which a NET:LAYER's measure splits, or None up to 2.5 mm."""
    return m["splits"][0]["width"] if m["splits"] else None


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
