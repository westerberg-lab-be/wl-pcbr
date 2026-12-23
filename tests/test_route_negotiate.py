"""wl_pcbr/route, negotiated congestion. Ported from wl-sync a49ee29
(tests/hardware/test_route_negotiate.py, tasks N1 to N3, 2026-12-01), onto the synthetic
rule set in fixtures/tiny/.

N1, soft copper in `Grid`: copper added under a negotiation group. `masks(..., soft=group)`
leaves the group's other-net copper out of the walls; `occupancy(..., soft=group)` counts it
instead, per cell, as the number of distinct other group nets that would block there, by
the same thresholds.

N2, per-cell costs in the search: `route_connection(..., congestion=Congestion(...))` walls
only hard copper and prices each step by the history and occupancy of the cell it enters.
`congestion=None` is today's search exactly (RF-3); the coarse pass pools each block's
minimum multiplier, so it stays optimistic (RF-4).

N3, the loop, `negotiate()`: route, find contested cells and checks' hotspots, raise their
history, rip up, re-route. Its synthetic benchmark is the crossing bundles below, which the
sequential router fails in either bundle order.

The fixtures are tests/helpers.py's (the obstacle schema of stage.py).
"""
from __future__ import annotations

import importlib
import math

import pytest

np = pytest.importorskip("numpy")

from wl_pcbr.route import Grid, RouteResult, ViaSite, route_connection  # noqa: E402
from wl_pcbr.route import search  # noqa: E402
from wl_pcbr.route.grid import LI  # noqa: E402
from wl_pcbr.route.search import Congestion  # noqa: E402
# the module itself, for monkeypatching: `wl_pcbr.route.negotiate` is the function once
# the package exports it
negotiate_mod = importlib.import_module("wl_pcbr.route.negotiate")
from wl_pcbr.route.negotiate import Connection, Hotspot, negotiate  # noqa: E402
from wl_pcbr.route.stage import pads_of  # noqa: E402

from tests.helpers import (PANEL_RULE, grid_for, obstacles, pad, rect,  # noqa: E402
                           tiny_rules)

ALL = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
# Cells x 10..30 mm, y 5..15 mm: well inside the 40 x 20 mm board, so neither the board
# edge nor the window's frame reaches the copper placed below.
BOX = (200, 100, 600, 300)


@pytest.fixture(scope="module")
def rules():
    return tiny_rules()


def track(net, rules, pts, layer="F.Cu"):
    return {"net": net, "layer": layer, "width": rules.width(net),
            "pts": [list(p) for p in pts]}


def via(net, rules, at):
    size, drill = rules.via
    return {"net": net, "at": list(at), "size": size, "drill": drill}


def result(tracks=(), vias=()):
    return RouteResult(tracks=list(tracks), vias=list(vias))


def blank(rules):
    return grid_for(obstacles(), rules)


def q(g, net, rules, soft=None, layers=ALL, via=True):
    """masks() over BOX for `net` at its own width, with a via, all four layers."""
    v = rules.via if via else None
    return g.masks(net, rules.width(net), BOX, layers, v, soft=soft)


def occ(g, net, rules, soft="g", layers=ALL, via=True):
    v = rules.via if via else None
    return g.occupancy(net, rules.width(net), BOX, layers, v, soft)


# ---- the brief's tests --------------------------------------------------------------------
def test_soft_copper_is_not_a_wall(rules):
    g = blank(rules)
    g.add_copper(result([track("SIG_A", rules, [(15.0, 10.0), (25.0, 10.0)])]), group="g",
                 key="a1")
    blk, vblk = q(g, "SIG_B", rules)
    sblk, svblk = q(g, "SIG_B", rules, soft="g")
    cell = (g.iy(10.0) - BOX[1], g.ix(20.0) - BOX[0])
    assert blk[LI["F.Cu"]][cell] and vblk[cell]
    assert not sblk[LI["F.Cu"]][cell] and not svblk[cell]
    # with nothing else on the board, soft="g" is the empty board
    eblk, evblk = q(blank(rules), "SIG_B", rules)
    for L in eblk:
        assert np.array_equal(sblk[L], eblk[L])
    assert np.array_equal(svblk, evblk)
    # a group of another name is still a wall
    oblk, _ = q(g, "SIG_B", rules, soft="other")
    assert np.array_equal(oblk[LI["F.Cu"]], blk[LI["F.Cu"]])


def _assert_occupancy_is_the_difference(g, net, rules):
    blk, vblk = q(g, net, rules)
    sblk, svblk = q(g, net, rules, soft="g")
    o, ov = occ(g, net, rules)
    assert set(o) == set(blk)
    for L in blk:
        assert o[L].dtype == np.uint8 and o[L].shape == blk[L].shape
        assert np.array_equal(o[L] > 0, blk[L] & ~sblk[L]), L
    assert ov.dtype == np.uint8
    assert np.array_equal(ov > 0, vblk & ~svblk)
    return o, ov


def test_occupancy_matches_masks_thresholds(rules):
    g = blank(rules)
    g.add_copper(result([track("SIG_A", rules, [(15.0, 10.0), (25.0, 10.0)])]), group="g",
                 key="a1")
    o, ov = _assert_occupancy_is_the_difference(g, "SIG_B", rules)
    assert o[LI["F.Cu"]].any() and ov.any()
    assert not o[LI["B.Cu"]].any()                     # an F.Cu track blocks no B.Cu cell
    # a panel net sees the same track at C-2's 0.6 mm: the field of the same object,
    # thresholded wider
    panel = sorted(rules.nets_named_by(PANEL_RULE))[0]
    op, _ = _assert_occupancy_is_the_difference(g, panel, rules)
    assert op[LI["F.Cu"]].sum() > o[LI["F.Cu"]].sum()


def test_own_net_soft_copper_is_free(rules):
    """RF-1: a net with several connections never contests its own copper."""
    g = blank(rules)
    g.add_copper(result([track("SIG_A", rules, [(15.0, 10.0), (25.0, 10.0)])],
                        [via("SIG_A", rules, (25.0, 10.0))]), group="g", key="a1")
    o, ov = occ(g, "SIG_A", rules)
    assert all(not a.any() for a in o.values())
    assert not ov.any()


def test_remove_soft_removes_only_that_key(rules):
    """RF-2: rip-up removes exactly the ripped connection's soft copper."""
    a1 = result([track("SIG_A", rules, [(15.0, 8.0), (25.0, 8.0)])])
    a2 = result([track("SIG_A", rules, [(15.0, 12.0), (25.0, 12.0)])],
                [via("SIG_A", rules, (25.0, 12.0))])
    g = blank(rules)
    g.add_copper(a1, group="g", key="a1")
    g.add_copper(a2, group="g", key="a2")
    n = len(g.objs)
    g.remove_soft("g", "SIG_A", "a1")
    assert len(g.objs) == n                            # tombstoned: indices stay put
    only = blank(rules)
    only.add_copper(a2, group="g", key="a2")
    o, ov = occ(g, "SIG_B", rules)
    want, wantv = occ(only, "SIG_B", rules)
    for L in want:
        assert np.array_equal(o[L], want[L]), L
    assert np.array_equal(ov, wantv)
    # and the hard masks no longer see it either
    blk, vblk = q(g, "SIG_B", rules)
    wblk, wvblk = q(only, "SIG_B", rules)
    for L in wblk:
        assert np.array_equal(blk[L], wblk[L]), L
    assert np.array_equal(vblk, wvblk)


def test_blockers_name_hard_copper(rules):
    g = blank(rules)
    g.add_copper(result([track("SIG_A", rules, [(15.0, 10.0), (25.0, 10.0)])]),
                 origin="stage-07")
    g.add_copper(result([track("SIG_C", rules, [(15.0, 10.3), (25.0, 10.3)])]), group="g",
                 key="c1", origin="stage-11")
    assert g.blockers([("F.Cu", 20.0, 10.0)], "SIG_B", rules.width("SIG_B")) == \
        [("SIG_A", "stage-07")]
    assert g.blockers([("B.Cu", 20.0, 10.0)], "SIG_B", rules.width("SIG_B")) == []
    assert g.blockers([("F.Cu", 20.0, 10.0)], "SIG_A", rules.width("SIG_A")) == []


# ---- around them --------------------------------------------------------------------------
def test_occupancy_counts_distinct_nets(rules):
    """Two objects of one net count once; a second net counts again. A via's copper and its
    drill are one net."""
    g = blank(rules)
    g.add_copper(result([track("SIG_A", rules, [(15.0, 10.0), (20.0, 10.0)]),
                         track("SIG_A", rules, [(20.0, 10.0), (25.0, 10.0)])],
                        [via("SIG_A", rules, (20.0, 10.0))]), group="g", key="a1")
    cell = (g.iy(10.2) - BOX[1], g.ix(20.0) - BOX[0])
    o, ov = _assert_occupancy_is_the_difference(g, "SIG_B", rules)
    assert o[LI["F.Cu"]][cell] == 1 and ov[cell] == 1
    g.add_copper(result([track("SIG_C", rules, [(15.0, 10.4), (25.0, 10.4)])]), group="g",
                 key="c1")
    o, ov = _assert_occupancy_is_the_difference(g, "SIG_B", rules)
    assert o[LI["F.Cu"]][cell] == 2 and ov[cell] == 2


def test_occupancy_weights(rules):
    """Round 3: with weights, each other net adds its weight (1.0 if not named) where it
    would block, as float32, unsaturated; the cells that count are those without weights.
    A negative or non-finite weight is refused."""
    g = blank(rules)
    g.add_copper(result([track("SIG_A", rules, [(15.0, 10.0), (25.0, 10.0)])]), group="g",
                 key="a1")
    g.add_copper(result([track("SIG_C", rules, [(15.0, 10.4), (25.0, 10.4)])],
                        [via("SIG_C", rules, (20.0, 12.0))]), group="g", key="c1")
    plain, vplain = occ(g, "SIG_B", rules)
    v = rules.via
    got, vgot = g.occupancy("SIG_B", rules.width("SIG_B"), BOX, ALL, v, "g",
                            weights={"SIG_A": 3.5, "SIG_X": 9.0})
    only_a = blank(rules)
    only_a.add_copper(result([track("SIG_A", rules, [(15.0, 10.0), (25.0, 10.0)])]),
                      group="g", key="a1")
    a, va = occ(only_a, "SIG_B", rules)
    for L in plain:
        assert got[L].dtype == np.float32
        assert np.array_equal(got[L] > 0, plain[L] > 0)
        want = plain[L].astype(np.float32) + 2.5 * a[L].astype(np.float32)
        assert np.allclose(got[L], want), L
    assert np.allclose(vgot, vplain.astype(np.float32) + 2.5 * va.astype(np.float32))
    for bad in (-1.0, math.inf, math.nan):
        with pytest.raises(ValueError, match="weights"):
            g.occupancy("SIG_B", 0.2, BOX, ALL, v, "g", weights={"SIG_A": bad})


def test_soft_via_and_drill_match_masks(rules):
    """A soft via: its copper on every layer, and its drill (hole_clearance for a foreign
    track, hole_to_hole and hole_clearance for a foreign via), by the masks' thresholds."""
    g = blank(rules)
    g.add_copper(result(vias=[via("SIG_A", rules, (20.0, 10.0))]), group="g", key="a1")
    o, ov = _assert_occupancy_is_the_difference(g, "SIG_B", rules)
    assert all(o[L].any() for L in o) and ov.any()


def test_own_net_soft_drill_keeps_hole_to_hole(rules):
    """A drill is not a net (wl-xshook's lessons §8): a soft via of a net's other connection
    still holds that net's next via hole_to_hole away, as a hard one does. It is a wall, not
    a cost, since a net never contests its own copper."""
    g = blank(rules)
    g.add_copper(result(vias=[via("SIG_A", rules, (20.0, 10.0))]), group="g", key="a1")
    hard = blank(rules)
    hard.add_copper(result(vias=[via("SIG_A", rules, (20.0, 10.0))]))
    _, svblk = q(g, "SIG_A", rules, soft="g")
    _, hvblk = q(hard, "SIG_A", rules)
    _, evblk = q(blank(rules), "SIG_A", rules)
    assert np.array_equal(svblk, hvblk)
    assert (svblk & ~evblk).any()


def test_removed_soft_copper_can_be_added_again(rules):
    g = blank(rules)
    a1 = result([track("SIG_A", rules, [(15.0, 10.0), (25.0, 10.0)])])
    g.add_copper(a1, group="g", key="a1")
    before = occ(g, "SIG_B", rules)
    g.add_copper(a1, group="g", key="a1")              # deduped, as today
    assert np.array_equal(occ(g, "SIG_B", rules)[0][LI["F.Cu"]], before[0][LI["F.Cu"]])
    g.remove_soft("g", "SIG_A", "a1")
    assert not occ(g, "SIG_B", rules)[0][LI["F.Cu"]].any()
    assert all(g.objs[i].removed is False for i in g.objs_in(BOX))
    assert not g.copper_objs("SIG_A")
    g.add_copper(a1, group="g", key="a1")              # the key was forgotten
    after = occ(g, "SIG_B", rules)
    assert np.array_equal(after[0][LI["F.Cu"]], before[0][LI["F.Cu"]])
    assert np.array_equal(after[1], before[1])


def test_soft_and_hard_copies_are_separate(rules):
    """The same track added soft under two keys is two objects: removing one key leaves
    the other connection its copper (RF-2), and a hard copy is not removed at all."""
    g = blank(rules)
    t = result([track("SIG_A", rules, [(15.0, 10.0), (25.0, 10.0)])])
    g.add_copper(t, group="g", key="a1")
    g.add_copper(t, group="g", key="a2")
    g.remove_soft("g", "SIG_A", "a1")
    assert occ(g, "SIG_B", rules)[0][LI["F.Cu"]].any()
    h = blank(rules)
    h.add_copper(t)
    h.add_copper(t, group="g", key="a1")
    h.remove_soft("g", "SIG_A", "a1")
    blk, _ = q(h, "SIG_B", rules, soft="g")
    assert blk[LI["F.Cu"]][h.iy(10.0) - BOX[1], h.ix(20.0) - BOX[0]]


def test_blockers_report_edges_keepouts_and_vias(rules):
    ko = {"name": "fence", "layers": ["F.Cu"], "forbids": ["tracks", "vias", "pours"],
          "polygon": [[9.0, 9.0], [11.0, 9.0], [11.0, 11.0], [9.0, 11.0]]}
    g = grid_for(obstacles(keepouts=[ko]), rules)
    g.add_copper(result(vias=[via("SIG_A", rules, (30.0, 10.0))]), origin="stage-05")
    w = rules.width("SIG_B")
    assert g.blockers([("F.Cu", 10.0, 10.0)], "SIG_B", w) == [("", "keepout:fence")]
    assert g.blockers([("F.Cu", 0.05, 10.0)], "SIG_B", w) == [("", "edge:outer")]
    assert g.blockers([("B.Cu", 30.0, 10.0)], "SIG_B", w) == \
        [("SIG_A", "hole:stage-05"), ("SIG_A", "stage-05")]
    assert g.blockers([("via", 30.0, 10.0)], "SIG_A", w) == [("SIG_A", "hole:stage-05")]
    assert g.blockers([("F.Cu", 10.0, 10.0), ("F.Cu", 0.05, 10.0)], "SIG_B", w) == \
        [("", "edge:outer"), ("", "keepout:fence")]


# ---- task N2: per-cell costs in the search ------------------------------------------------
def zero_congestion(g, group="g", p_fac=1.0):
    """A Congestion with no history: every multiplier is 1 where the group has no copper."""
    return Congestion(group=group,
                      history={L: np.zeros((g.ny, g.nx), dtype=np.float32) for L in range(4)},
                      via_history=np.zeros((g.ny, g.nx), dtype=np.float32), p_fac=p_fac)


def engine_fixtures(rules):
    """test_route_engine.py's straight, clearance and via-when-blocked fixtures, as
    (grid, net, sources, goals, layers)."""
    out = []
    a = pad("R1", "1", "SIG_A", 10.0, 10.0)
    b = pad("R2", "1", "SIG_A", 20.0, 10.0)
    g = grid_for(obstacles([a, b]), rules)
    out.append((g, "SIG_A", pads_of(g, "R1"), pads_of(g, "R2"), ("F.Cu",)))
    net = sorted(rules.nets_named_by(PANEL_RULE))[0]
    a = pad("R1", "1", net, 10.0, 10.0)
    b = pad("R2", "1", net, 30.0, 10.0)
    wall = pad("R3", "1", "OTHER", 20.0, 10.0, w=1.0, h=6.0)
    g = grid_for(obstacles([a, b, wall]), rules)
    out.append((g, net, pads_of(g, "R1"), pads_of(g, "R2"), ("F.Cu",)))
    a = pad("R1", "1", "SIG_A", 10.0, 10.0)
    b = pad("J1", "1", "SIG_A", 30.0, 10.0, w=1.7, h=1.7,
            layers=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"), smd=False)
    hole = {"at": [30.0, 10.0], "diameter": 1.0, "plated": True, "net": "SIG_A"}
    wall = {"name": "wall", "layers": ["F.Cu"], "forbids": ["tracks", "vias", "pours"],
            "polygon": rect(20.0, 10.0, 1.0, 20.0)}
    g = grid_for(obstacles([a, b], keepouts=[wall], holes=[hole]), rules)
    out.append((g, "SIG_A", pads_of(g, "R1"), pads_of(g, "J1"), ("F.Cu", "B.Cu")))
    return out


def test_congestion_none_is_identical(rules):
    """RF-3: congestion=None is the search with no keyword: equal cells and cost. And a
    Congestion whose group holds no copper and whose history is zero multiplies every step
    by exactly 1.0, so it too gives the same cells and the same float cost."""
    for g, net, src, dst, layers in engine_fixtures(rules):
        plain = route_connection(g, net, src, dst, layers)
        none = route_connection(g, net, src, dst, layers, congestion=None)
        assert plain is not None and none is not None
        assert none.cells == plain.cells and none.cost == plain.cost
        zero = route_connection(g, net, src, dst, layers, congestion=zero_congestion(g))
        assert zero.cells == plain.cells and zero.cost == plain.cost


def _soft_wall(rules):
    """SIG_A from (10, 10) to (30, 10) on F.Cu; a soft SIG_B track crosses the straight way
    at x = 20, from y = 6 to 14, and the way round its ends is open."""
    a = pad("R1", "1", "SIG_A", 10.0, 10.0)
    b = pad("R2", "1", "SIG_A", 30.0, 10.0)
    g = grid_for(obstacles([a, b]), rules)
    g.add_copper(result([track("SIG_B", rules, [(20.0, 6.0), (20.0, 14.0)])]), group="g",
                 key="b1")
    return g, pads_of(g, "R1"), pads_of(g, "R2")


def _occupied(g, path, rules):
    """The path's cells that sit where the group's other-net copper would block SIG_A."""
    full = (0, 0, g.nx - 1, g.ny - 1)
    o, _ = g.occupancy(path.net, path.width, full, ["F.Cu"], None, "g")
    return [c for c in path.cells if o[LI[c[0]]][g.iy(c[2]), g.ix(c[1])]]


def test_soft_track_is_crossed_at_a_price(rules):
    g, src, dst = _soft_wall(rules)
    hard = route_connection(g, "SIG_A", src, dst, ("F.Cu",))
    assert hard is not None and not _occupied(g, hard, rules)    # without: a wall, detoured
    free = route_connection(g, "SIG_A", src, dst, ("F.Cu",),
                            congestion=zero_congestion(g, p_fac=0.0))
    assert free is not None and _occupied(g, free, rules)        # p_fac 0: straight across
    assert all(9.5 <= y <= 10.5 for _, _, y in free.cells)      # within the pads' rows
    assert free.cost < hard.cost
    # at p_fac 0 the soft copper is not there at all: the cost is the empty board's
    empty = grid_for(obstacles([pad("R1", "1", "SIG_A", 10.0, 10.0),
                                pad("R2", "1", "SIG_A", 30.0, 10.0)]), rules)
    bare = route_connection(empty, "SIG_A", pads_of(empty, "R1"), pads_of(empty, "R2"),
                            ("F.Cu",))
    assert free.cells == bare.cells and free.cost == bare.cost
    dear = route_connection(g, "SIG_A", src, dst, ("F.Cu",),
                            congestion=zero_congestion(g, p_fac=100.0))
    assert dear is not None and not _occupied(g, dear, rules)    # p_fac 100: round the end
    assert dear.cells == hard.cells and dear.cost == hard.cost   # no occupied cell, all 1.0
    # in between, the crossing is taken and Path.cost is the multiplied total: dearer than
    # its length, by the occupied cells it enters
    mid = route_connection(g, "SIG_A", src, dst, ("F.Cu",),
                           congestion=zero_congestion(g, p_fac=0.5))
    n = len(_occupied(g, mid, rules))
    assert n > 0 and mid.cells == free.cells
    assert mid.cost == pytest.approx(free.cost + n * g.pitch * 0.5)


def test_history_steers(rules):
    a = pad("R1", "1", "SIG_A", 10.0, 10.0)
    b = pad("R2", "1", "SIG_A", 30.0, 10.0)
    g = grid_for(obstacles([a, b]), rules)
    src, dst = pads_of(g, "R1"), pads_of(g, "R2")
    straight = route_connection(g, "SIG_A", src, dst, ("F.Cu",))
    band = lambda x, y: 12.0 <= x <= 28.0 and abs(y - 10.0) <= 1.0  # noqa: E731
    assert any(band(x, y) for _, x, y in straight.cells)
    cg = zero_congestion(g)
    cg.history[LI["F.Cu"]][g.iy(9.0):g.iy(11.0) + 1, g.ix(12.0):g.ix(28.0) + 1] = 10.0
    path = route_connection(g, "SIG_A", src, dst, ("F.Cu",), congestion=cg)
    assert path is not None
    assert not any(band(x, y) for _, x, y in path.cells)
    # the via history is priced the same way: a high one where the via would go moves it
    # (the via-when-blocked fixture, whose via sits against the wall's west side)
    g, net, src, dst, layers = engine_fixtures(rules)[2]
    plain = route_connection(g, net, src, dst, layers)
    (v,) = plain.vias()
    cg = zero_congestion(g)
    vx = g.ix(v["at"][0])
    cg.via_history[:, vx - 40:vx + 41] = 100.0          # 2 mm either side of it
    moved = route_connection(g, net, src, dst, layers, congestion=cg)
    (v2,) = moved.vias()
    assert abs(v2["at"][0] - v["at"][0]) > 2.0


def test_coarse_with_costs_never_loses_a_path(rules, monkeypatch):
    """RF-4: a 1 mm gap in an F.Cu wall across the board is the only way, and its history is
    high. The window is large enough for the coarse pass; it must find a block path, and the
    fine search the path through the gap, at the gap's price."""
    a = pad("R1", "1", "SIG_A", 10.0, 5.0)
    b = pad("R2", "1", "SIG_A", 30.0, 15.0)
    walls = [{"name": "north", "layers": ["F.Cu"], "forbids": ["tracks", "vias", "pours"],
              "polygon": [[19.5, -1.0], [20.5, -1.0], [20.5, 9.5], [19.5, 9.5]]},
             {"name": "south", "layers": ["F.Cu"], "forbids": ["tracks", "vias", "pours"],
              "polygon": [[19.5, 10.5], [20.5, 10.5], [20.5, 21.0], [19.5, 21.0]]}]
    g = grid_for(obstacles([a, b], keepouts=walls), rules)
    src, dst = pads_of(g, "R1"), pads_of(g, "R2")
    seen = []
    real = search._coarse

    def spy(*args, **kw):
        got = real(*args, **kw)
        seen.append(got)
        return got
    monkeypatch.setattr(search, "_coarse", spy)
    plain = route_connection(g, "SIG_A", src, dst, ("F.Cu",))
    assert plain is not None and seen and not isinstance(seen[-1], search._Miss)
    cg = zero_congestion(g)
    gap = (slice(g.iy(9.0), g.iy(11.0) + 1), slice(g.ix(19.0), g.ix(21.0) + 1))
    cg.history[LI["F.Cu"]][gap] = 1000.0
    seen.clear()
    path = route_connection(g, "SIG_A", src, dst, ("F.Cu",), congestion=cg)
    assert seen and all(not isinstance(c, search._Miss) for c in seen)
    assert path is not None
    assert any(abs(x - 20.0) < 1e-9 and 9.5 < y < 10.5 for _, x, y in path.cells)
    assert path.cost > plain.cost + 1000.0 * 1.0 * g.pitch * 20   # it paid for the gap


def test_coarse_pools_the_minimum_multiplier():
    """RF-4, at the pooling itself: a block costs its cheapest free cell, never more, so a
    block path is never priced above a fine path through the same blocks' cheapest cells."""
    F = search.COARSE
    m = np.full((2 * F, 2 * F + 1), 50.0, dtype=np.float32)
    free = np.ones(m.shape, dtype=bool)
    m[1, 2] = 1.5                                       # block (0, 0): one cheap cell
    m[F + 1, F + 1] = 1.0                               # block (1, 1): a cheaper one, blocked
    free[F + 1, F + 1] = False
    p = search._pool_min(m, free)
    assert p.shape == (2, 3)
    assert p[0, 0] == np.float32(1.5)
    assert p[1, 1] == np.float32(50.0)                  # the blocked cell does not count
    assert p[0, 1] == p[1, 0] == np.float32(50.0)
    assert p[0, 2] == np.float32(50.0)                  # the ragged last column
    assert (p >= 1.0).all()
    none = np.zeros(m.shape, dtype=bool)
    assert (search._pool_min(m, none) == 1.0).all()     # an all-blocked block: unpriced


def test_congestion_refuses_a_multiplier_below_one(rules):
    """A multiplier under 1 would make the plain-distance heuristic overestimate."""
    g, net, src, dst, layers = engine_fixtures(rules)[0]
    cg = zero_congestion(g, p_fac=-0.5)
    with pytest.raises(ValueError, match="p_fac"):
        route_connection(g, net, src, dst, layers, congestion=cg)
    cg = zero_congestion(g)
    cg.history[LI["F.Cu"]][g.iy(10.0), g.ix(15.0)] = -0.5
    with pytest.raises(ValueError, match="history"):
        route_connection(g, net, src, dst, layers, congestion=cg)
    # fix round 1: inf x 0 is NaN, a silent wall; and the arrays must be the whole grid's
    with pytest.raises(ValueError, match="finite"):
        route_connection(g, net, src, dst, layers, congestion=zero_congestion(g, p_fac=math.inf))
    cg = zero_congestion(g)
    cg.history[LI["F.Cu"]][g.iy(10.0), g.ix(15.0)] = math.inf
    with pytest.raises(ValueError, match="history"):
        route_connection(g, net, src, dst, layers, congestion=cg)
    cg = zero_congestion(g)
    cg.history[LI["F.Cu"]] = cg.history[LI["F.Cu"]][:-1]
    with pytest.raises(ValueError, match="shape"):
        route_connection(g, net, src, dst, layers, congestion=cg)
    cg = zero_congestion(g)
    cg.via_history = cg.via_history[:, :-1]
    with pytest.raises(ValueError, match="via_history has shape"):
        route_connection(g, net, src, dst, ("F.Cu", "B.Cu"), congestion=cg)


def test_via_history_moves_viasite_end_via(rules):
    """Fix round 1 (review, Important 1): a ViaSite goal's end via pays its via multiplier's
    excess, so via history at the nearest via sites moves it. With no history it is the
    plain search's end via, at the plain cost (the excess is 0.0)."""
    g = grid_for(obstacles([pad("R1", "1", "SIG_A", 10.0, 10.0)]), rules)
    src = pads_of(g, "R1")
    plain = route_connection(g, "SIG_A", src, [ViaSite()], ("F.Cu",))
    assert plain is not None and plain.end_via and plain.cells[-1][1] < 11.0
    zero = route_connection(g, "SIG_A", src, [ViaSite()], ("F.Cu",),
                            congestion=zero_congestion(g))
    assert zero.cells == plain.cells and zero.cost == plain.cost and zero.end_via
    cg = zero_congestion(g)
    cg.via_history[:] = 1000.0
    cg.via_history[:, g.ix(14.0):] = 0.0               # vias cheap only from x = 14 east
    hot = route_connection(g, "SIG_A", src, [ViaSite()], ("F.Cu",), congestion=cg)
    assert hot is not None and hot.end_via
    (v,) = hot.vias()
    assert v["at"][0] >= 14.0 - 1e-9
    assert hot.cost < 1000.0                            # it went east, not paid the history
    assert hot.cost > plain.cost
    # a middling price: the end via pays exactly its excess, via_cost x (multiplier - 1)
    cg = zero_congestion(g)
    cg.via_history[:] = 0.5
    mid = route_connection(g, "SIG_A", src, [ViaSite()], ("F.Cu",), congestion=cg)
    assert mid.cells == plain.cells
    assert mid.cost == pytest.approx(plain.cost + 3.0 * 0.5)
    # max_cost bounds the multiplied total, the end via's excess included: every via site
    # costs 1.5 over its track, so a bound 1.0 over the plain cost admits none, and 2.0 does
    assert route_connection(g, "SIG_A", src, [ViaSite()], ("F.Cu",), congestion=cg,
                            max_cost=plain.cost + 1.0) is None
    ok = route_connection(g, "SIG_A", src, [ViaSite()], ("F.Cu",), congestion=cg,
                          max_cost=plain.cost + 2.0)
    assert ok is not None and ok.cells == mid.cells


def test_entry_is_paid_on_the_rise_once(rules):
    """Round 3: Congestion.entry prices entering another net's copper, entry x p_fac per
    unit of occupancy risen, once per crossing; leaving it costs nothing. With weights the
    unit is the net's weight."""
    g, src, dst = _soft_wall(rules)
    mid = route_connection(g, "SIG_A", src, dst, ("F.Cu",),
                           congestion=zero_congestion(g, p_fac=0.5))
    cg = zero_congestion(g, p_fac=0.5)
    cg.entry = 1.0
    ent = route_connection(g, "SIG_A", src, dst, ("F.Cu",), congestion=cg)
    assert ent.cells == mid.cells
    assert ent.cost == pytest.approx(mid.cost + 1.0 * 0.5)
    cg.weights = {"SIG_B": 2.0}
    heavy = route_connection(g, "SIG_A", src, dst, ("F.Cu",), congestion=cg)
    n = len(_occupied(g, mid, rules))
    assert heavy.cells == mid.cells
    assert heavy.cost == pytest.approx(mid.cost + n * g.pitch * 0.5 + 2.0 * 0.5)
    # a dear enough entry sends it round the track's end, as a dear p_fac does
    cg.entry, cg.weights = 50.0, None
    dear = route_connection(g, "SIG_A", src, dst, ("F.Cu",), congestion=cg)
    assert not _occupied(g, dear, rules)


def test_line_breaks_ties_toward_the_flight_line(rules):
    """Round 3: Congestion.line adds beta x the distance from the flight line to every
    cell's history: among the equally short octilinear paths it picks one nearer the line,
    no longer."""
    from wl_pcbr.route.grid import _seg_dist
    from wl_pcbr.route.negotiate import _length
    g = grid_for(obstacles([pad("R1", "1", "SIG_A", 10.0, 10.0),
                            pad("R2", "1", "SIG_A", 30.0, 13.0)]), rules)
    src, dst = pads_of(g, "R1"), pads_of(g, "R2")

    def off(p):
        return max(float(_seg_dist(np.array(x), np.array(y), 10.0, 10.0, 30.0, 13.0))
                   for _, x, y in p.cells)
    plain = route_connection(g, "SIG_A", src, dst, ("F.Cu",))
    cg = zero_congestion(g, p_fac=0.0)
    cg.line = ((10.0, 10.0), (30.0, 13.0), 0.05)
    steered = route_connection(g, "SIG_A", src, dst, ("F.Cu",), congestion=cg)
    assert off(steered) < off(plain) - 0.2
    assert _length(steered) == pytest.approx(_length(plain))
    # round 4: a cap on the distance priced; one above every distance here changes nothing
    cg.line = ((10.0, 10.0), (30.0, 13.0), 0.05, 50.0)
    capped = route_connection(g, "SIG_A", src, dst, ("F.Cu",), congestion=cg)
    assert capped.cells == steered.cells and capped.cost == pytest.approx(steered.cost)
    cg.line = ((10.0, 10.0), (30.0, 13.0), 0.05, 0.0)
    with pytest.raises(ValueError, match="cap"):
        route_connection(g, "SIG_A", src, dst, ("F.Cu",), congestion=cg)


def test_congestion_refuses_bad_extras(rules):
    g, net, src, dst, layers = engine_fixtures(rules)[0]
    for attr, val, msg in (("entry", -1.0, "entry"), ("entry", math.inf, "entry"),
                           ("weights", {"X": -2.0}, "weights"),
                           ("line", ((0.0, 0.0), (1.0, 1.0), -0.1), "beta")):
        cg = zero_congestion(g)
        setattr(cg, attr, val)
        with pytest.raises(ValueError, match=msg):
            route_connection(g, net, src, dst, layers, congestion=cg)


# ---- task N3: the negotiation loop ---------------------------------------------------------
# The synthetic benchmark (the design's "Testing"): two bundles of four nets swap sides
# through one channel. Every pad is through-hole, so a net may take F.Cu or B.Cu from either
# end with no via. On the left the column is A1..A4 over B1..B4; on the right B1..B4 over
# A1..A4, so on any one layer an A track and a B track would have to cross. The channel,
# walled by hard DGND copper (stage-07) with keep-outs beyond it, holds exactly four track
# centres per layer (CHANNEL_HALF), so all eight fit only with one bundle per layer, each
# bundle's four in order, side by side.
BENCH_W, BENCH_H = 24.0, 12.0
CH_X0, CH_X1, CH_Y = 8.0, 16.0, 6.0
CHANNEL_HALF = 1.05        # the walls' inner edges, from the channel's centre line (mm)
# the pad columns' distance from the board's sides: too close to its edge (edge_clearance)
# for a track to pass behind them
PAD_X0 = 1.0
BUNDLE_A = ("A1", "A2", "A3", "A4")
BUNDLE_B = ("B1", "B2", "B3", "B4")
TWO = ("F.Cu", "B.Cu")


def _th(ref, net, x, y):
    return (pad(ref, "1", net, x, y, w=0.7, h=0.7, layers=ALL, smd=False),
            {"at": [x, y], "diameter": 0.3, "plated": True, "net": net})


def channel_board(rules, left, right, *, half=CHANNEL_HALF, through=True, extra=None,
                  more_pads=()):
    """A BENCH_W x BENCH_H board: pad columns PAD_X0 in from its sides (`left` and `right`,
    each top to bottom), from y = 2.5 at 1 mm pitch, and a channel from x = 8 to 16 round y = 6 whose
    walls' inner edges are `half` from its centre line. The walls are hard DGND copper of
    stage-07 on every layer; keep-outs fill the board beyond them, so there is no way round.
    `more_pads` go on the board too, and `extra(grid)` may add copper before the grid is
    returned."""
    pads, holes = list(more_pads), []
    for col, x, side in ((left, PAD_X0, "L"), (right, BENCH_W - PAD_X0, "R")):
        for k, n in enumerate(col):
            if through:
                p, h = _th(side + n, "SIG_" + n, x, 2.5 + k)
                holes.append(h)
            else:
                p = pad(side + n, "1", "SIG_" + n, x, 2.5 + k, w=0.7, h=0.7)
            pads.append(p)
    fence = [{"name": name, "layers": list(ALL), "forbids": ["tracks", "vias", "pours"],
              "polygon": [[CH_X0, y0], [CH_X1, y0], [CH_X1, y1], [CH_X0, y1]]}
             for name, y0, y1 in (("north", -1.0, CH_Y - half - 1.0),
                                  ("south", CH_Y + half + 1.0, BENCH_H + 1.0))]
    obs = obstacles(pads, keepouts=fence, holes=holes)
    obs["outline"]["outer"] = rect(BENCH_W / 2, BENCH_H / 2, BENCH_W, BENCH_H)
    g = Grid((0.0, 0.0, BENCH_W, BENCH_H), rules=rules)
    g.add_obstacles(obs)
    walls = [{"net": "DGND", "layer": L, "width": 1.0, "pts": [[CH_X0, y], [CH_X1, y]]}
             for L in ALL for y in (CH_Y - half - 0.5, CH_Y + half + 0.5)]
    g.add_copper(result(walls), origin="stage-07")
    if extra is not None:
        extra(g)
    return g


NO_VIA = (("allow_via", False),)


def bundles(rules, extra=None, more_pads=()):
    """(grid, [Connection]) for the crossing bundles, in the order A1..A4, B1..B4. No
    connection may use a via, so each holds one layer from end to end, chosen at its
    through-hole pads: the layer is the search's choice, and the negotiation's."""
    g = channel_board(rules, BUNDLE_A + BUNDLE_B, BUNDLE_B + BUNDLE_A, extra=extra,
                      more_pads=more_pads)
    conns = [Connection(n, "SIG_" + n, tuple(pads_of(g, "L" + n)), tuple(pads_of(g, "R" + n)),
                        TWO, NO_VIA) for n in BUNDLE_A + BUNDLE_B]
    return g, conns


def realistic_bundles(rules):
    """The crossing bundles with SMD pads on F.Cu and vias allowed (round 2's "realistic"
    variant): a net may change layer anywhere a via fits, so each crossing can be resolved
    locally, and the fans, 7 mm from the pads to the channel, have room for vias."""
    g = channel_board(rules, BUNDLE_A + BUNDLE_B, BUNDLE_B + BUNDLE_A, through=False)
    conns = [Connection(n, "SIG_" + n, tuple(pads_of(g, "L" + n)), tuple(pads_of(g, "R" + n)),
                        TWO) for n in BUNDLE_A + BUNDLE_B]
    return g, conns


# The J7-belt benchmark (round 3), shaped like stage 11's belt round J7, U12, U13 and U15:
# a row of parts crosses the board (keep-outs on every layer, BELT_Y0..BELT_Y1) with two
# gaps, each holding three track centres per layer. Group I (the buffers' inputs, SMD pads
# on F.Cu) runs from the north-west to the south-east; group O (the outputs) from SMD pads
# in the north-east to a through-hole connector row in the south-west. So the groups cross
# each other, and both cross the belt through the same two gaps. Vias are allowed.
BELT_W, BELT_H = 30.0, 26.0
BELT_Y0, BELT_Y1 = 11.0, 15.0
BELT_GAPS = ((8.0, 9.6), (19.0, 20.6))
GROUP_I = ("I0", "I1", "I2", "I3")
GROUP_O = ("O0", "O1", "O2", "O3")


def belt(rules):
    pads, holes = [], []
    for k in range(4):
        pads.append(pad(f"UI{k}", "1", f"SIG_I{k}", 3.0 + k, 3.0, w=0.6, h=1.2))
        pads.append(pad(f"UB{k}", "1", f"SIG_I{k}", 23.0 + k, 23.0, w=0.6, h=1.2))
        pads.append(pad(f"UO{k}", "1", f"SIG_O{k}", 23.0 + k, 3.0, w=0.6, h=1.2))
        p, h = _th(f"J{k}", f"SIG_O{k}", 3.0 + 1.27 * k, 23.0)
        pads.append(p)
        holes.append(h)
    xs = [0.0] + [x for gap in BELT_GAPS for x in gap] + [BELT_W]
    parts = [{"name": f"part{i // 2}", "layers": list(ALL), "forbids": ["tracks", "vias", "pours"],
              "polygon": [[xs[i], BELT_Y0], [xs[i + 1], BELT_Y0], [xs[i + 1], BELT_Y1],
                          [xs[i], BELT_Y1]]}
             for i in range(0, len(xs), 2)]
    obs = obstacles(pads, keepouts=parts, holes=holes)
    obs["outline"]["outer"] = rect(BELT_W / 2, BELT_H / 2, BELT_W, BELT_H)
    g = Grid((0.0, 0.0, BELT_W, BELT_H), rules=rules)
    g.add_obstacles(obs)
    conns = [Connection(f"I{k}", f"SIG_I{k}", tuple(pads_of(g, f"UI{k}")),
                        tuple(pads_of(g, f"UB{k}")), TWO) for k in range(4)]
    conns += [Connection(f"O{k}", f"SIG_O{k}", tuple(pads_of(g, f"UO{k}")),
                         tuple(pads_of(g, f"J{k}")), TWO) for k in range(4)]
    return g, conns


BENCHES = {"faithful": bundles, "realistic": realistic_bundles, "belt": belt}


def sequential(g, conns, order):
    """Plain route_connection in `order`, each path hard for the next. Returns
    ({key: Path}, [key that found no path])."""
    by = {c.key: c for c in conns}
    paths, failed = {}, []
    for k in order:
        c = by[k]
        p = route_connection(g, c.net, list(c.sources), list(c.goals), c.layers,
                             **dict(c.kwargs))
        if p is None:
            failed.append(k)
            continue
        paths[k] = p
        g.add_copper(result(p.tracks(), p.vias()))
    return paths, failed


def path_occupied(g, path, group, layers):
    """[(layer, x, y)] of `path`'s cells (and its vias) where the group's other nets' soft
    copper would block it."""
    full = (0, 0, g.nx - 1, g.ny - 1)
    o, ov = g.occupancy(path.net, path.width, full, layers, path.via, group)
    out = [c for c in path.cells if o[LI[c[0]]][g.iy(c[2]), g.ix(c[1])]]
    out += [("via", v["at"][0], v["at"][1]) for v in path.vias()
            if ov[g.iy(v["at"][1]), g.ix(v["at"][0])]]
    return out


_SOLVED: dict = {}


def solve(rules, name):
    """negotiate() on benchmark `name`, once per test session."""
    if name not in _SOLVED:
        g, conns = BENCHES[name](rules)
        _SOLVED[name] = (g, conns, negotiate(g, conns))
    return _SOLVED[name]


@pytest.fixture(scope="module")
def solved(rules):
    return solve(rules, "faithful")


@pytest.mark.parametrize("name", sorted(BENCHES))
def test_benchmark_sequential_fails_both_orders(rules, name):
    """Each benchmark is hard: the plain router, each path a wall for the next, leaves a
    connection unrouted whichever group goes first."""
    _, conns = BENCHES[name](rules)
    keys = [c.key for c in conns]
    for order in (keys, keys[4:] + keys[:4]):
        g, conns = BENCHES[name](rules)
        paths, failed = sequential(g, conns, order)
        assert failed, (name, order)
        assert len(paths) + len(failed) == 8


@pytest.mark.parametrize("name", sorted(BENCHES))
def test_negotiation_solves_benchmark(rules, name):
    """Round 3: the faithful bundles (through-hole, no vias), the realistic bundles (SMD,
    vias) and the J7 belt all converge with the module's constants. The realistic bundles
    do so only near entry 10 (negotiate's docstring): this test guards that point, not a
    robust region."""
    g, conns, neg = solve(rules, name)
    assert neg.converged
    assert set(neg.paths) == {c.key for c in conns}
    assert neg.contested == [] and neg.hard_blocked == [] and neg.blockers == []
    for p in neg.paths.values():
        assert path_occupied(g, p, "neg", TWO) == []
    last = neg.rounds[-1]
    assert last.contested_cells == 0 and last.hotspots == ()
    assert [r.round for r in neg.rounds] == list(range(len(neg.rounds)))
    assert neg.rounds[0].contested_cells > 0             # it had something to negotiate


@pytest.mark.parametrize("name", sorted(BENCHES))
def test_converged_is_legal(rules, name):
    """Each path's cells are free under the one clearance model with every other path laid
    as hard copper: a converged result is as legal as a hard-wall one."""
    _, conns, neg = solve(rules, name)
    assert neg.converged
    for key, p in neg.paths.items():
        g, _ = BENCHES[name](rules)
        for k2, q in neg.paths.items():
            if k2 != key:
                g.add_copper(result(q.tracks(), q.vias()))
        full = (0, 0, g.nx - 1, g.ny - 1)
        blk, vblk = g.masks(p.net, p.width, full, TWO, p.via)
        for lay, x, y in p.cells:
            assert not blk[LI[lay]][g.iy(y), g.ix(x)], (key, lay, x, y)
        for v in p.vias():
            assert not vblk[g.iy(v["at"][1]), g.ix(v["at"][0])], (key, v)


def test_soft_copper_is_exactly_the_final_paths(rules, solved):
    """RF-2 through the loop: after many rips, the group's soft copper on the grid is the
    final paths' and nothing stale: a probe net sees the same occupancy as on a fresh board
    holding only the final paths."""
    g, conns, neg = solved
    fresh, _ = bundles(rules)
    for c in conns:
        p = neg.paths[c.key]
        fresh.add_copper(result(p.tracks(), p.vias()), group="neg", key=c.key)
    assert sorted(g._soft) == sorted(fresh._soft)
    full = (0, 0, g.nx - 1, g.ny - 1)
    got = g.occupancy("PROBE", 0.2, full, TWO, rules.via, "neg")
    want = fresh.occupancy("PROBE", 0.2, full, TWO, rules.via, "neg")
    for L in want[0]:
        assert np.array_equal(got[0][L], want[0][L]), L
    assert np.array_equal(got[1], want[1])


def test_impossible_is_reported(rules):
    """Four F.Cu nets through a channel that holds three: no convergence, the contested
    cells named, and the hard wall round them named by net and origin."""
    nets = ("C1", "C2", "C3", "C4")
    g = channel_board(rules, nets, nets, half=0.85, through=False)
    conns = [Connection(n, "SIG_" + n, tuple(pads_of(g, "L" + n)), tuple(pads_of(g, "R" + n)),
                        ("F.Cu",)) for n in nets]
    full = (0, 0, g.nx - 1, g.ny - 1)
    blk, _ = g.masks("SIG_C1", 0.2, full, ["F.Cu"], None)
    col = ~blk[LI["F.Cu"]][:, g.ix(12.0)]
    assert 0.9 <= col.sum() * g.pitch - g.pitch < 1.35  # three tracks' centres fit, not four
    neg = negotiate(g, conns, max_rounds=40)
    assert not neg.converged
    assert neg.contested and all(cells for _, cells in neg.contested)
    assert ("DGND", "stage-07") in neg.blockers
    assert neg.blockers == sorted(set(neg.blockers))
    assert len(neg.rounds) <= 40
    assert neg.hard_blocked == []
    # round 4: an impossible group tries every set of the portfolio, in order
    assert [a[0] for a in neg.attempts] == [name for name, _ in negotiate_mod.PORTFOLIO]
    assert not any(a[1] for a in neg.attempts)


def test_hard_blocked_is_not_retried(rules, monkeypatch):
    """RF-5: a pad sealed off by hard copper is reported after round 0, with what seals it,
    and never searched again, though the bundles beside it negotiate for many rounds."""
    def seal(g):
        ring = [[5.2, 9.7], [6.8, 9.7], [6.8, 11.3], [5.2, 11.3], [5.2, 9.7]]
        g.add_copper(result([{"net": "DGND", "layer": "F.Cu", "width": 0.3, "pts": ring}]),
                     origin="stage-05")
    g, conns = bundles(rules, extra=seal, more_pads=[pad("LS", "1", "SIG_S", 6.0, 10.5),
                                                      pad("RS", "1", "SIG_S", 1.5, 11.0)])
    conns.append(Connection("S", "SIG_S", tuple(pads_of(g, "LS")), tuple(pads_of(g, "RS")),
                            ("F.Cu",)))
    calls = []
    real = negotiate_mod.route_connection

    def spy(grid, net, *a, **kw):
        calls.append(net)
        return real(grid, net, *a, **kw)
    monkeypatch.setattr(negotiate_mod, "route_connection", spy)
    neg = negotiate(g, conns)
    assert [k for k, _ in neg.hard_blocked] == ["S"]
    (_, why), = neg.hard_blocked
    assert ("DGND", "stage-05") in why
    assert "S" not in neg.paths
    assert calls.count("SIG_S") == 2                    # round 0, then once soft-free
    assert len(neg.rounds) > 1
    assert all("S" not in r.ripped for r in neg.rounds)
    assert neg.converged                                # the rest still converges
    assert not neg.complete                             # but S is missing: not complete


def test_complete_needs_every_connection():
    """Negotiated.complete (task R13, the corner review's I-2): converged and nothing
    hard-blocked. A converged result with a hard-blocked connection is not complete, nor is
    an unconverged one; a caller lays paths only when it is."""
    from wl_pcbr.route.negotiate import Negotiated
    assert Negotiated({}, True, [], [], [], []).complete
    assert not Negotiated({}, True, [], [], [("A1", [("DGND", "stage-05")])], []).complete
    assert not Negotiated({}, False, [], [("A1", [])], [], []).complete


def test_portfolio_skips_a_set_equal_to_an_earlier_one(rules, monkeypatch):
    """With line_bias 0, the portfolio's strong-line set (line_bias x 2) equals the centre:
    the search is deterministic, so it is skipped, recorded with converged None and 0 rounds
    (the corner review's M-1); a set that differs is still tried."""
    g, conns = bundles(rules)
    seen = []
    real = negotiate_mod._attempt

    def fake(grid, cs, group, checks, max_rounds, hot_step, stall_rounds, **cons):
        seen.append(cons)
        neg = real(grid, cs, group, checks, 1, hot_step, stall_rounds, **cons)
        neg.converged = False
        return neg
    monkeypatch.setattr(negotiate_mod, "_attempt", fake)
    neg = negotiate(g, conns, line_bias=0.0,
                    portfolio=(("centre", {}), ("strong-line", {"line_bias": 2.0}),
                               ("dear", {"entry": 2.0})))
    assert [a[0] for a in neg.attempts] == ["centre", "strong-line", "dear"]
    assert neg.attempts[1] == ("strong-line", None, 0)
    assert len(seen) == 2 and seen[1]["entry"] == 2.0 * seen[0]["entry"]


def test_hotspot_rips_and_steers(rules):
    """A check's hotspot (congestion that is not overlap, such as a plane neck) prices the
    space round it and rips the nets it names; the loop converges only when the check is
    clean, and the final path keeps out of the radius."""
    g = grid_for(obstacles([pad("P1", "1", "SIG_V", 5.0, 10.0),
                            pad("P2", "1", "SIG_V", 19.0, 10.0, layers=("B.Cu",))]), rules)
    conns = [Connection("V", "SIG_V", tuple(pads_of(g, "P1")), tuple(pads_of(g, "P2")), TWO)]
    seen = []

    def neck(grid, paths):
        if not seen:                                    # the first converged path's via
            (v,) = paths["V"].vias()
            seen.append(tuple(v["at"]))
        x, y = seen[0]
        near = [c for p in paths.values() for c in p.cells
                if math.hypot(c[1] - x, c[2] - y) <= 1.0]
        return [Hotspot("neck:test", x, y, 1.0, ("SIG_V",))] if near else []
    neg = negotiate(g, conns, checks=(neck,))
    assert neg.converged
    x, y = seen[0]
    assert all(math.hypot(c[1] - x, c[2] - y) > 1.0 for c in neg.paths["V"].cells)
    assert neg.rounds[0].hotspots == ("neck:test",)
    assert neg.rounds[1].ripped == ("V",)
    assert neg.rounds[-1].hotspots == ()


def test_portfolio_scales_the_centre():
    """Round 4: a portfolio set multiplies the centre's constants; p_growth's multiplier
    scales its excess over 1."""
    centre = dict(p_fac0=0.1, p_growth=1.3, h_step=0.0, pair_step=1.0, entry=10.0,
                  line_bias=0.05)
    got = negotiate_mod._scaled(centre, {"entry": 2.0, "p_growth": 0.5, "pair_step": 1.5})
    assert got == pytest.approx(dict(centre, entry=20.0, p_growth=1.15, pair_step=1.5))
    with pytest.raises(ValueError, match="portfolio"):
        negotiate_mod._scaled(centre, {"stall_rounds": 2.0})


def test_portfolio_tries_sets_in_order(rules, monkeypatch):
    """Round 4: the sets are tried in order until one converges; the board is cleared of the
    group's copper between attempts; a connection hard-blocked in one attempt is not searched
    in the next, and is reported once."""
    g, conns = bundles(rules)
    seen = []
    real = negotiate_mod._attempt

    def fake(grid, cs, group, checks, max_rounds, hot_step, stall_rounds, **cons):
        assert not any(k[0] == group for k in grid._soft)      # a clean board each time
        seen.append(([c.key for c in cs], cons))
        if len(seen) == 1:                                       # A1 hard-blocked, no luck
            neg = real(grid, cs[1:2], group, checks, 1, hot_step, stall_rounds, **cons)
            neg.converged = False
            neg.hard_blocked = [("A1", [])]
            return neg
        return real(grid, cs[1:2], group, checks, max_rounds, hot_step, stall_rounds, **cons)
    monkeypatch.setattr(negotiate_mod, "_attempt", fake)
    neg = negotiate(g, conns, portfolio=(("one", {}), ("two", {"entry": 2.0}),
                                         ("three", {"entry": 3.0})))
    assert [a[0] for a in neg.attempts] == ["one", "two"]
    assert [a[1] for a in neg.attempts] == [False, True]
    assert "A1" in seen[0][0] and "A1" not in seen[1][0]
    assert seen[1][1]["entry"] == 2.0 * seen[0][1]["entry"]
    assert neg.constants == seen[1][1]
    assert neg.hard_blocked == [("A1", [])]


def test_portfolio_without_convergence_returns_the_best(rules):
    """Round 4: when no set converges, the attempt with the fewest contested cells at its
    stop is returned, and the grid's soft copper is exactly its paths (RF-2)."""
    nets = ("C1", "C2", "C3", "C4")
    g = channel_board(rules, nets, nets, half=0.85, through=False)
    conns = [Connection(n, "SIG_" + n, tuple(pads_of(g, "L" + n)), tuple(pads_of(g, "R" + n)),
                        ("F.Cu",)) for n in nets]
    neg = negotiate(g, conns, max_rounds=4, portfolio=(("a", {}), ("b", {"entry": 3.0})))
    assert not neg.converged and [a[0] for a in neg.attempts] == ["a", "b"]
    fresh = channel_board(rules, nets, nets, half=0.85, through=False)
    for c in conns:
        p = neg.paths[c.key]
        fresh.add_copper(result(p.tracks(), p.vias()), group="neg", key=c.key)
    assert sorted(g._soft) == sorted(fresh._soft)
    full = (0, 0, g.nx - 1, g.ny - 1)
    got = g.occupancy("PROBE", 0.2, full, ("F.Cu",), None, "neg")[0]
    want = fresh.occupancy("PROBE", 0.2, full, ("F.Cu",), None, "neg")[0]
    assert all(np.array_equal(got[L], want[L]) for L in want)


def test_negotiate_deterministic(rules, solved):
    _, _, first = solved
    g, conns = bundles(rules)
    again = negotiate(g, conns)
    assert list(again.paths) == list(first.paths)
    for k, p in first.paths.items():
        assert again.paths[k].cells == p.cells and again.paths[k].cost == p.cost
    assert again.rounds == first.rounds
    assert again.converged == first.converged


def test_no_conflict_equals_sequential(rules):
    def two():
        g = grid_for(obstacles([pad("A1", "1", "SIG_A", 5.0, 4.0),
                                pad("A2", "1", "SIG_A", 15.0, 5.0),
                                pad("B1", "1", "SIG_B", 25.0, 15.0),
                                pad("B2", "1", "SIG_B", 35.0, 16.0)]), rules)
        return g, [Connection("a", "SIG_A", tuple(pads_of(g, "A1")), tuple(pads_of(g, "A2")),
                              TWO),
                   Connection("b", "SIG_B", tuple(pads_of(g, "B1")), tuple(pads_of(g, "B2")),
                              TWO)]
    g, conns = two()
    neg = negotiate(g, conns)
    g2, conns2 = two()
    seq, failed = sequential(g2, conns2, ("a", "b"))
    assert not failed and neg.converged and len(neg.rounds) == 1
    for k in ("a", "b"):
        assert neg.paths[k].cells == seq[k].cells and neg.paths[k].cost == seq[k].cost


def test_tree_does_not_contest_itself(rules):
    """RF-1 through the loop: two connections of one net, sharing a pad, converge at once."""
    g = grid_for(obstacles([pad("T1", "1", "SIG_T", 10.0, 10.0),
                            pad("T2", "1", "SIG_T", 20.0, 9.0),
                            pad("T3", "1", "SIG_T", 20.0, 11.0)]), rules)
    src = tuple(pads_of(g, "T1"))
    conns = [Connection("t2", "SIG_T", src, tuple(pads_of(g, "T2")), ("F.Cu",)),
             Connection("t3", "SIG_T", src, tuple(pads_of(g, "T3")), ("F.Cu",))]
    neg = negotiate(g, conns)
    assert neg.converged and len(neg.rounds) == 1 and neg.rounds[0].contested_cells == 0


def test_negotiate_refuses_bad_input(rules):
    g, conns = bundles(rules)
    with pytest.raises(ValueError, match="key"):
        negotiate(g, conns + [conns[0]])
    bad = Connection("x", "SIG_A1", conns[0].sources, conns[0].goals, TWO,
                     (("congestion", None),))
    with pytest.raises(ValueError, match="congestion"):
        negotiate(g, [bad])
