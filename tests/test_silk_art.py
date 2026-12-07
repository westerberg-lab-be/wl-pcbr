"""wl_pcbr/silk_art.py. Ported from wl-sync a49ee29 (tests/hardware/test_silk_art.py): its
geometry tests as they were, and its reading tests on a synthetic SVG written here rather
than the lab's lockup (wl-sync vendors that file for its board; nothing here depends on
it). No KiCad needed.
"""
from __future__ import annotations

import math
import random

import pytest

from wl_pcbr import kicad_pcb
from wl_pcbr import silk_art as sa

# A synthetic artwork in the outlined lockups' vocabulary: a filled circle, an open circle,
# the square, and one glyph, an "O"-like ring drawn as two contours (the counter wound the
# other way) with quadratic curves, under translate() + scale().
SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 40">
  <circle cx="10" cy="20" r="5" fill="#000"/>
  <circle cx="30" cy="20" r="4" fill="none" stroke="#000" stroke-width="2"/>
  <rect x="42" y="15" width="10" height="10"/>
  <path transform="translate(60, 5) scale(1, 1)"
        d="M 15 0 Q 30 0 30 15 Q 30 30 15 30 Q 0 30 0 15 Q 0 0 15 0 Z
           M 15 8 Q 8 8 8 15 Q 8 22 15 22 Q 22 22 22 15 Q 22 8 15 8 Z"/>
</svg>
"""


@pytest.fixture(scope="module")
def art():
    return sa.parse(SVG, 0.025)


def test_reads_every_shape_the_lockups_hold(art):
    assert (art.width, art.height) == (100.0, 40.0)
    assert art.disks == [(10.0, 20.0, 5.0)]
    assert art.rings == [(30.0, 20.0, 4.0, 2.0)]
    assert art.rects == [(42.0, 15.0, 10.0, 10.0)]
    (glyph,) = art.glyphs
    assert len(glyph) == 2                                   # the outline and its counter
    xs = [x for c in glyph for x, _ in c]
    assert min(xs) == pytest.approx(60.0) and max(xs) == pytest.approx(90.0)


def test_refuses_what_it_does_not_read():
    for bad in ('<svg viewBox="0 0 10 10"><ellipse cx="1" cy="1" rx="1" ry="2"/></svg>',
                '<svg viewBox="0 0 10 10"><path d="M 0 0 C 1 1 2 2 3 3 Z"/></svg>',
                '<svg viewBox="0 0 10 10"><rect x="0" y="0" width="1" height="1" '
                'transform="rotate(5)"/></svg>',
                '<svg viewBox="1 0 10 10"></svg>'):
        with pytest.raises(sa.ArtError):
            sa.parse(bad, 0.025)


def test_curves_are_flattened_within_the_tolerance():
    p0, p1, p2 = (0.0, 0.0), (5.0, 10.0), (10.0, 0.0)
    pts = [p0] + sa._quad(p0, p1, p2, 0.01)
    for a, b in zip(pts, pts[1:]):
        # the curve's point half way between the chord's ends, by parameter
        t0 = a[0] / 10
        t1 = b[0] / 10
        t = (t0 + t1) / 2
        mid = (10 * t, 20 * t * (1 - t))
        chord = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        assert math.dist(mid, chord) <= 0.01 + 1e-12


def test_counters_are_cut_as_nonzero_fill_paints_them(art):
    """What silk_art writes, each outline with its counters cut in, read even-odd, must
    paint exactly what SVG's nonzero rule paints, at every sampled point."""
    rng = random.Random(7)
    checked = holes = 0
    for g in art.glyphs:
        regs = [sa.fracture(o, h) for o, h in sa.fill_regions(g)]
        xs = [p[0] for c in g for p in c]
        ys = [p[1] for c in g for p in c]
        for _ in range(2000):
            p = (rng.uniform(min(xs), max(xs)), rng.uniform(min(ys), max(ys)))
            want = sa.winding(p, g) != 0
            got = any(sa.inside(p, r) for r in regs)
            assert got == want, p
            checked += want
            holes += math.dist(p, (75.0, 20.0)) < 6.5
    assert checked > 800 and holes > 50                   # both ink and counter were hit


def test_a_self_crossing_contour_is_painted_by_nonzero():
    """A bow tie wound one way, and a square with a same-way square over it: their union."""
    bow = [(0, 0), (2, 2), (2, 0), (0, 2)]
    loops = sa.nonzero_loops([bow])
    assert len(loops) == 2 and all(abs(sa.area(c)) == pytest.approx(1) for c in loops)
    a = [(0, 0), (2, 0), (2, 2), (0, 2)]
    b = [(1, 1), (3, 1), (3, 3), (1, 3)]
    (u,) = sa.nonzero_loops([a, b])
    assert sa.area(u) == pytest.approx(7)
    hole = [(0.5, 0.5), (0.5, 1.5), (1.5, 1.5), (1.5, 0.5)]
    (reg,) = sa.fill_regions([[(0, 0), (2, 0), (2, 2), (0, 2)], hole])
    assert len(reg[1]) == 1
    f = sa.fracture(*reg)
    assert not sa.inside((1, 1), f) and sa.inside((0.25, 1), f)


def test_the_back_reads_from_the_back():
    """Mirrored: art x runs toward smaller board x."""
    assert sa.to_board((10, 5), (100, 50), 0.2, mirror=True) == (98.0, 51.0)
    assert sa.to_board((10, 5), (100, 50), 0.2, mirror=False) == (102.0, 51.0)


def test_board_shapes_reach_the_board_file(art):
    """board_shapes() and kicad_pcb.Board.silk_shapes() together: one graphic per shape on
    the back silkscreen, the polygon closed with its counter cut in, the art mirrored."""
    shapes = sa.board_shapes(art, (50.0, 10.0), 0.1, mirror=True)
    assert sorted(s[0] for s in shapes) == ["disk", "poly", "rect", "ring"]
    (disk,) = [s for s in shapes if s[0] == "disk"]
    assert disk[1:] == pytest.approx((49.0, 12.0, 0.5))
    kicad_pcb.seed_uuids("silk")
    b = kicad_pcb.Board("silk", 60, 30)
    b.silk_shapes(shapes, "B.SilkS")
    text = b.render()
    kicad_pcb.seed_uuids(None)
    assert text.count('(layer "B.SilkS")') == 4
    assert text.count("(gr_poly") == 1 and text.count("(gr_circle") == 2
    assert "(fill no)" in text                               # the open circle
