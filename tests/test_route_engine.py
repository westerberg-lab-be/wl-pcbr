"""wl_pcbr/route, the routing engine. Ported from wl-sync a49ee29
(tests/hardware/test_route_engine.py, its task R1a tests), onto the synthetic rule set in
fixtures/tiny/ instead of the breakout's rule files.

numpy only: no KiCad. These run in CI.

The obstacle fixtures are hand-built in the schema `wl_pcbr/route/stage.py` defines
(OBSTACLES_SCHEMA), which `board_io.extract()` writes from a real board. The clearances and
widths every assertion compares against are read from `Rules`, which reads
fixtures/tiny/tiny.kicad_dru and tiny.kicad_pro; none is written here, except in
`test_rules_match_dru`, whose job is to pin them to the files.
"""
from __future__ import annotations

import math
import re

import pytest

np = pytest.importorskip("numpy")

from wl_pcbr.route import Grid, Rules, RouteResult, route_connection  # noqa: E402
from wl_pcbr.route.rules import RulesError, parse_dru  # noqa: E402
from wl_pcbr.route.stage import (Pad, SchemaError, assert_stayed_local,  # noqa: E402
                                 net_order, pads_of, prune_dangling)

from tests.helpers import (PANEL_RULE, TINY, grid_for, obstacles, pad,  # noqa: E402
                           rect, tiny_rules)


@pytest.fixture(scope="module")
def rules():
    return tiny_rules()


def path_length(path):
    total = 0.0
    for t in path.tracks():
        for (ax, ay), (bx, by) in zip(t["pts"], t["pts"][1:]):
            total += math.hypot(bx - ax, by - ay)
    return total


def seg_poly_distance(p, q, poly):
    """Least distance from segment p-q to a convex polygon's boundary or inside (0)."""
    def pt_seg(px, py, ax, ay, bx, by):
        vx, vy = bx - ax, by - ay
        ll = vx * vx + vy * vy
        t = 0.0 if ll == 0 else max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / ll))
        return math.hypot(px - ax - t * vx, py - ay - t * vy)
    best = math.inf
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        best = min(best, pt_seg(*p, *a, *b), pt_seg(*q, *a, *b),
                   pt_seg(*a, *p, *q), pt_seg(*b, *p, *q))
    return best


# ---- the tests ----------------------------------------------------------------------------
def test_rules_match_dru(rules):
    """The engine's clearances are the rule files', read at run time."""
    text = (TINY / "tiny.kicad_dru").read_text()
    block = re.search(r'\(rule "C-2 panel nets, outer layers"(.*?)\(constraint',
                      text, re.S).group(1)
    in_file = re.findall(r"A\.NetName == '([^']+)'", block)
    assert len(set(in_file)) == 7
    assert rules.nets_named_by(PANEL_RULE) == frozenset(in_file)
    first = in_file[0]
    assert rules.clearance(first, "DGND", "F.Cu") == 0.6
    assert rules.clearance(first, "DGND", "B.Cu") == 0.6
    assert rules.clearance(first, "DGND", "In1.Cu") == 0.2
    assert rules.clearance("DGND", first, "F.Cu") == 0.6          # either way round
    assert rules.clearance("DGND", "+3V3", "F.Cu") == 0.2
    # C-1, outer layers only
    assert rules.clearance("HV_P_RAW", "HV_N_FILT", "F.Cu") == 0.6
    assert rules.clearance("HV_N_RAW", "HV_P_FILT", "B.Cu") == 0.6
    assert rules.clearance("HV_P_RAW", "HV_N_RAW", "In2.Cu") == 0.2
    assert rules.width("PWR_WIDE") == 1.0
    assert rules.width("PWR_MID") == 0.6
    assert rules.width("+5V") == 0.4
    assert rules.width("A_IN") == 0.25
    assert rules.width("DGND") == 0.2
    assert rules.via == (0.6, 0.3)
    assert len(rules.sha256) == 64


def test_nets_named_by_refuses_none_or_several(rules):
    """The prefix names a board's own rule; a prefix that matches no clearance rule naming
    nets, or more than one, is refused rather than guessed."""
    with pytest.raises(RulesError, match="found 0"):
        rules.nets_named_by("N-13 ")
    with pytest.raises(RulesError, match="found 0"):
        rules.nets_named_by("W-")                     # width rules name no nets
    two = Rules(rules.netclasses, rules.patterns, rules.rules + rules.rules, rules.board,
                rules.sha256)
    with pytest.raises(RulesError, match="found 2"):
        two.nets_named_by(PANEL_RULE)


def test_route_two_pads_straight(rules):
    a = pad("R1", "1", "SIG_A", 10.0, 10.0)
    b = pad("R2", "1", "SIG_A", 20.0, 10.0)
    g = grid_for(obstacles([a, b]), rules)
    (pa,), (pb,) = pads_of(g, "R1"), pads_of(g, "R2")
    path = route_connection(g, "SIG_A", [pa], [pb], ("F.Cu",))
    assert path is not None
    assert path.vias() == []
    assert path_length(path) <= 1.05 * 10.0
    assert {t["layer"] for t in path.tracks()} == {"F.Cu"}
    assert all(t["width"] == rules.width("SIG_A") for t in path.tracks())


def test_route_respects_clearance(rules):
    net = sorted(rules.nets_named_by(PANEL_RULE))[0]   # 0.6 mm on F.Cu (C-2)
    a = pad("R1", "1", net, 10.0, 10.0)
    b = pad("R2", "1", net, 30.0, 10.0)
    wall = pad("R3", "1", "OTHER", 20.0, 10.0, w=1.0, h=6.0)
    g = grid_for(obstacles([a, b, wall]), rules)
    (pa,), (pb,) = pads_of(g, "R1"), pads_of(g, "R2")
    path = route_connection(g, net, [pa], [pb], ("F.Cu",))
    assert path is not None
    need = rules.clearance(net, "OTHER", "F.Cu") + rules.width(net) / 2
    assert need == pytest.approx(0.7)
    poly = wall["polygon"]
    ys = [y for _, x, y in path.cells]
    assert max(ys) > 13.0 or min(ys) < 7.0, "the path did not detour round the pad"
    for _, x, y in path.cells:
        assert seg_poly_distance((x, y), (x, y), poly) >= need - 1e-9
    for t in path.tracks():
        for p, q in zip(t["pts"], t["pts"][1:]):
            assert seg_poly_distance(p, q, poly) >= need - 1e-9


def test_route_takes_via_when_blocked(rules):
    a = pad("R1", "1", "SIG_A", 10.0, 10.0)
    b = pad("J1", "1", "SIG_A", 30.0, 10.0, w=1.7, h=1.7,
            layers=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"), smd=False)
    hole = {"at": [30.0, 10.0], "diameter": 1.0, "plated": True, "net": "SIG_A"}
    wall = {"name": "wall", "layers": ["F.Cu"], "forbids": ["tracks", "vias", "pours"],
            "polygon": rect(20.0, 10.0, 1.0, 20.0)}
    g = grid_for(obstacles([a, b], keepouts=[wall], holes=[hole]), rules)
    (pa,), (pb,) = pads_of(g, "R1"), pads_of(g, "J1")
    path = route_connection(g, "SIG_A", [pa], [pb], ("F.Cu", "B.Cu"))
    assert path is not None
    vias = path.vias()
    assert len(vias) == 1
    assert (vias[0]["size"], vias[0]["drill"]) == rules.via == (0.6, 0.3)
    assert vias[0]["at"][0] < 19.5                    # on the source's side of the wall
    layers = [t["layer"] for t in path.tracks()]
    assert layers[0] == "F.Cu" and layers[-1] == "B.Cu"
    # and with no wall, no via
    g2 = grid_for(obstacles([a, b], holes=[hole]), rules)
    (pa,), (pb,) = pads_of(g2, "R1"), pads_of(g2, "J1")
    assert route_connection(g2, "SIG_A", [pa], [pb], ("F.Cu", "B.Cu")).vias() == []


def test_via_pad_web(rules):
    """V-1: a via's copper at least 0.2 mm from any SMD pad's copper, its own net's too.
    The source is an SMD pad on F.Cu and the goal one on B.Cu, so a via is unavoidable; the
    shortest way puts it in, or against, a pad, and an own-net pad sits beside each."""
    pads = [pad("R1", "1", "SIG_A", 10.0, 10.0, w=1.2, h=1.2),
            pad("R2", "1", "SIG_A", 30.0, 10.0, w=1.2, h=1.2, layers=("B.Cu",)),
            pad("R3", "1", "SIG_A", 11.5, 10.0, w=0.8, h=3.0),          # own net, F.Cu
            pad("R4", "1", "SIG_A", 28.5, 10.0, w=0.8, h=3.0, layers=("B.Cu",))]
    g = grid_for(obstacles(pads), rules)
    (pa,), (pb,) = pads_of(g, "R1"), pads_of(g, "R2")
    path = route_connection(g, "SIG_A", [pa], [pb], ("F.Cu", "B.Cu"))
    assert path is not None
    vias = path.vias()
    assert len(vias) >= 1
    web = rules.via_pad_web(smd=True, ref="R1", num="1")
    assert web == 0.2
    for v in vias:
        r = v["size"] / 2
        for p in pads:
            d = seg_poly_distance(tuple(v["at"]), tuple(v["at"]), p["polygon"])
            inside = (min(q[0] for q in p["polygon"]) <= v["at"][0] <= max(q[0] for q in p["polygon"])
                      and min(q[1] for q in p["polygon"]) <= v["at"][1] <= max(q[1] for q in p["polygon"]))
            assert not inside, f"via {v['at']} in pad {p['ref']}"
            assert d - r >= web - 1e-9, f"via {v['at']} {d - r:.3f} mm from {p['ref']}"


def test_deterministic(rules):
    def run():
        pads = [pad("R1", "1", "SIG_A", 5.0, 5.0), pad("R2", "1", "SIG_A", 35.0, 15.0),
                pad("R3", "1", "SIG_B", 5.0, 15.0), pad("R4", "1", "SIG_B", 35.0, 5.0),
                pad("R5", "1", "OTHER", 20.0, 10.0, w=4.0, h=4.0)]
        g = grid_for(obstacles(pads), rules)
        res = RouteResult(stage=0, name="fixture", placement_sha256="0" * 64,
                          rules_sha256=rules.sha256)
        for net, (s, t) in (("SIG_A", ("R1", "R2")), ("SIG_B", ("R3", "R4"))):
            (ps,), (pt,) = pads_of(g, s), pads_of(g, t)
            p = route_connection(g, net, [ps], [pt], ("F.Cu", "B.Cu"))
            assert p is not None
            res.add_path(p)
            g.add_copper(res)
        return res.to_json()
    a, b = run(), run()
    assert a == b
    assert RouteResult.from_json(a).to_json() == a


def test_prune_dangling(rules):
    """A stub to a via whose other side was never used, joined from its middle: the via
    goes and the stub is cut back to the join; a plane net's via stays (it has its pour).
    A second net's stub ends in its via, and its join starts inside the via's copper, off
    the centre: the via goes, and a bridge keeps the two joined."""
    a = Pad.from_dict(pad("R1", "1", "SIG_A", 10.0, 10.0))
    b = Pad.from_dict(pad("R2", "1", "SIG_A", 11.0, 14.0))
    g = Pad.from_dict(pad("C1", "2", "GND_X", 20.0, 10.0))
    res = RouteResult(stage=0, name="prune", rules_sha256=rules.sha256)
    res.add_track("SIG_A", "F.Cu", 0.2, [[10.0, 10.0], [12.0, 10.0]])
    res.add_via("SIG_A", [12.0, 10.0], 0.6, 0.3)
    res.add_track("SIG_A", "F.Cu", 0.2, [[11.0, 10.0], [11.0, 14.0]])
    res.add_track("SIG_B", "F.Cu", 0.2, [[10.0, 20.0], [12.0, 20.0]])
    res.add_via("SIG_B", [12.0, 20.0], 0.6, 0.3)
    res.add_track("SIG_B", "F.Cu", 0.2, [[12.0, 20.2], [12.0, 24.0]])
    c = Pad.from_dict(pad("R3", "1", "SIG_B", 10.0, 20.0))
    d = Pad.from_dict(pad("R4", "1", "SIG_B", 12.0, 24.0))
    res.add_track("GND_X", "F.Cu", 0.6, [[20.0, 10.0], [21.0, 10.0]])
    res.add_via("GND_X", [21.0, 10.0], 0.6, 0.3)
    res.add_zone(net="GND_X", layer="In1.Cu", outline=rect(20, 10, 10, 10), name="gnd")
    out, gone = prune_dangling(res, [a, b, g, c, d])
    assert gone == {"vias": 2, "tracks": 0, "trimmed": 1, "bridged": 1}
    assert [v["net"] for v in out.vias] == ["GND_X"]
    assert {"net": "SIG_B", "layer": "F.Cu", "width": 0.2,
            "pts": [[12.0, 20.0], [12.0, 20.2]]} in out.tracks
    stub = [t for t in out.tracks if t["pts"][0][1] == t["pts"][1][1] == 10.0 and t["net"] == "SIG_A"]
    assert stub == [{"net": "SIG_A", "layer": "F.Cu", "width": 0.2,
                     "pts": [[10.0, 10.0], [11.0, 10.0]]}]
    again, gone2 = prune_dangling(out, [a, b, g, c, d])
    assert gone2 == {"vias": 0, "tracks": 0, "trimmed": 0, "bridged": 0}
    assert again.to_json() == out.to_json()


def test_order_and_measure(rules):
    """wl-xshook's power-first, shortest-first order, and its route-then-measure check."""
    pads = [Pad.from_dict(pad("R1", "1", "SIG_A", 0.0, 0.0)), Pad.from_dict(pad("R2", "1", "SIG_A", 3.0, 0.0)),
            Pad.from_dict(pad("R3", "1", "SIG_B", 0.0, 5.0)), Pad.from_dict(pad("R4", "1", "SIG_B", 1.0, 5.0)),
            Pad.from_dict(pad("C1", "1", "PWR", 0.0, 9.0)), Pad.from_dict(pad("C2", "1", "PWR", 9.0, 9.0))]
    by = {}
    for p in pads:
        by.setdefault(p.net, []).append(p)
    assert net_order(by, power={"PWR"}) == ["PWR", "SIG_B", "SIG_A"]
    res = RouteResult()
    res.add_track("SIG_A", "F.Cu", 0.2, [[0.0, 0.0], [3.0, 0.0]])
    res.add_track("SIG_B", "F.Cu", 0.2, [[0.0, 5.0], [0.0, 15.0], [1.0, 15.0], [1.0, 5.0]])
    ext = assert_stayed_local(res, pads, ["SIG_A"], slack_mm=0.5)
    assert ext["SIG_A"] == (3.0, 3.0)
    with pytest.raises(AssertionError, match="SIG_B"):
        assert_stayed_local(res, pads, ["SIG_A", "SIG_B"], slack_mm=2.0)


def test_rules_refuse_what_the_engine_does_not_apply():
    """A constraint the router would not apply is refused, not parsed and ignored, so it
    cannot route against defaults (wl-sync R1a fix round 1, I-1)."""
    cases = [
        ('(rule "a" (constraint edge_clearance (min 1mm)))', "not one the router applies"),
        ('(rule "b" (constraint hole_clearance (min 1mm)))', "not one the router applies"),
        ('(rule "c" (constraint clearance (min 0.3mm) (opt 0.4mm)))', "only (min ...)"),
        ('(rule "d" (condition "A.Type == \'Track\' && B.Type == \'Pad\'") '
         '(constraint physical_clearance (min 0.2mm)))', "only between a via and a pad"),
        ('(rule "e" (condition "A.Type == \'Via\' || B.Type == \'Pad\'") '
         '(constraint physical_clearance (min 0.2mm)))', "only between a via and a pad"),
    ]
    for text, msg in cases:
        with pytest.raises(RulesError, match=re.escape(msg)):
            parse_dru(text)
    ok = parse_dru('(rule "f" (condition "A.Type == \'Via\' && B.Type == \'Pad\'") '
                   '(constraint physical_clearance (min 0.2mm)))')
    assert ok[0].constraints == {"physical_clearance": 0.2}
    tiny_rules()                               # the fixture's rule file still loads


def test_prune_keeps_joins_to_existing_copper():
    """wl-sync R1a fix round 1, I-2: a join that ends on an earlier stage's track,
    and a plane drop whose pour an earlier stage made, survive when that copper is passed as
    `existing`; neither earlier item is emitted."""
    def sq(ref, net, cx, cy):
        return Pad.from_dict(pad(ref, "1", net, cx, cy))
    pads = [sq("R1", "SIG", 10, 10), sq("C1", "GND", 10, 20)]
    res = RouteResult()
    res.add_track("SIG", "F.Cu", 0.2, [[10.0, 10.0], [20.0, 10.0]])
    res.add_track("GND", "F.Cu", 0.2, [[10.0, 20.0], [12.0, 20.0]])
    res.add_via("GND", [12.0, 20.0], 0.6, 0.3)
    earlier = RouteResult(stage=1)
    earlier.add_track("SIG", "F.Cu", 0.2, [[20.0, 10.0], [20.0, 2.0]])
    earlier.add_zone(net="GND", layer="In1.Cu", outline=rect(20, 10, 40, 20), name="gnd")
    alone, gone = prune_dangling(res, pads)
    assert gone["vias"] == 1 and gone["tracks"] == 2            # the bug, without `existing`
    out, gone = prune_dangling(res, pads, existing=[earlier, {"tracks": [], "vias": []}])
    assert gone == {"vias": 0, "tracks": 0, "trimmed": 0, "bridged": 0}
    assert sorted(t["pts"][0] for t in out.tracks) == [[10.0, 10.0], [10.0, 20.0]]
    assert [v["at"] for v in out.vias] == [[12.0, 20.0]]
    assert [20.0, 2.0] not in [q for t in out.tracks for q in t["pts"]]  # earlier: not emitted
    assert out.zones == []


def test_width_budget_and_design_block(rules):
    """wl-sync R1a fix round 1, M-1 and M-4: a width wider than the rules ask for is refused, not
    under-enforced; an obstacle file without the board's design block is refused."""
    g = grid_for(obstacles([pad("R1", "1", "SIG_A", 10, 10), pad("R2", "1", "SIG_A", 20, 10)]), rules)
    (pa,), (pb,) = pads_of(g, "R1"), pads_of(g, "R2")
    assert route_connection(g, "SIG_A", [pa], [pb], ("F.Cu",), width=rules.max_width) is not None
    with pytest.raises(ValueError, match="clearance budget"):
        route_connection(g, "SIG_A", [pa], [pb], ("F.Cu",), width=rules.max_width + 0.5)
    obs = obstacles()
    del obs["design"]
    with pytest.raises(SchemaError, match="design"):
        Grid((0.0, 0.0, 40.0, 20.0), rules=rules).add_obstacles(obs)


def test_rules_sha256_is_what_the_engine_reads(tmp_path):
    """Rules.sha256 (a route file's rules_sha256) changes with any
    rule the engine reads, the board-level ones in the .kicad_pro included, and not with
    a comment in the .kicad_dru or a .kicad_pro setting that is no rule."""
    import json
    import shutil

    def load(edit_dru=None, edit_pro=None):
        d = tmp_path / f"r{len(list(tmp_path.iterdir()))}"
        d.mkdir()
        for f in ("tiny.kicad_dru", "tiny.kicad_pro"):
            shutil.copy2(TINY / f, d / f)
        if edit_dru:
            (d / "tiny.kicad_dru").write_text(edit_dru((d / "tiny.kicad_dru").read_text()))
        if edit_pro:
            pro = json.loads((d / "tiny.kicad_pro").read_text())
            edit_pro(pro)
            (d / "tiny.kicad_pro").write_text(json.dumps(pro, indent=2))
        return Rules.load(d, "tiny").sha256

    base = load()
    assert load(edit_dru=lambda t: t + "\n# a comment only\n") == base
    assert load(edit_dru=lambda t: t.replace("(version 1)", "(version 1)\n\n\n")) == base

    def no_rule(pro):
        pro.setdefault("board", {})["layer_presets"] = []
    assert load(edit_pro=no_rule) == base

    def edge(pro):
        pro["board"]["design_settings"]["rules"]["min_copper_edge_clearance"] = 0.6
    assert load(edit_pro=edge) != base
    assert load(edit_dru=lambda t: t.replace("(min 0.6mm)", "(min 0.65mm)", 1)) != base

    def width(pro):
        pro["net_settings"]["classes"][0]["track_width"] += 0.05
    assert load(edit_pro=width) != base


def test_prefer_diagonal_axis(rules):
    """Task R1d: prefer 'ne' makes up-right (and down-left) the cheap direction, so a path
    between two pads offset on both axes runs as one 45-degree leg and one straight leg
    (octilinear), with off-axis steps dearer; 'h' and 'v' keep R1a's tables."""
    from wl_pcbr.route.search import PREFER
    assert PREFER["h"] == (1.0, 1.4, 3.0, 1.4, 1.0, 1.4, 3.0, 1.4)
    assert PREFER["v"] == (3.0, 1.4, 1.0, 1.4, 3.0, 1.4, 1.0, 1.4)
    a = pad("R1", "1", "SIG_A", 5.0, 15.0)
    b = pad("R2", "1", "SIG_A", 15.0, 5.0)           # 10 right, 10 up: one diagonal
    g = grid_for(obstacles([a, b]), rules)
    (pa,), (pb,) = pads_of(g, "R1"), pads_of(g, "R2")
    path = route_connection(g, "SIG_A", [pa], [pb], ("F.Cu",), prefer={"F.Cu": "ne"})
    assert path is not None
    assert path_length(path) <= 1.05 * math.hypot(10.0, 10.0)
    # against the grain ('nw'), the same pads cost more than their length
    p2 = route_connection(g, "SIG_A", [pa], [pb], ("F.Cu",), prefer={"F.Cu": "nw"})
    assert p2.cost > 1.3 * path_length(p2)


def test_via_avoid_moves_the_via(rules):
    """Task R1d: via_avoid keeps every via out of its areas (tracks may still cross them),
    so a forced layer change happens beside the area, not in it."""
    from wl_pcbr.route import rect_area
    a = pad("R1", "1", "SIG_A", 10.0, 10.0)
    b = pad("J1", "1", "SIG_A", 30.0, 10.0, w=1.7, h=1.7,
            layers=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"), smd=False)
    hole = {"at": [30.0, 10.0], "diameter": 1.0, "plated": True, "net": "SIG_A"}
    wall = {"name": "wall", "layers": ["F.Cu"], "forbids": ["tracks", "vias", "pours"],
            "polygon": rect(20.0, 10.0, 1.0, 20.0)}
    g = grid_for(obstacles([a, b], keepouts=[wall], holes=[hole]), rules)
    (pa,), (pb,) = pads_of(g, "R1"), pads_of(g, "J1")
    free = rect_area(11.0, 0.0, 19.4, 20.0, ["F.Cu", "B.Cu"])
    path = route_connection(g, "SIG_A", [pa], [pb], ("F.Cu", "B.Cu"), via_avoid=[free])
    assert path is not None
    (v,) = path.vias()
    assert not (11.0 <= v["at"][0] <= 19.4)
    assert v["at"][0] < 11.0                         # still on the source's side of the wall
    # without it, R1a's via sits next to the wall (test_route_takes_via_when_blocked)
    assert route_connection(g, "SIG_A", [pa], [pb], ("F.Cu", "B.Cu")).vias()[0]["at"][0] > 11.0


def test_prefer_unknown_axis_raises(rules):
    """Task R1d fix round 1: an axis not in PREFER is refused by name (before R1d any value
    but 'h' silently meant 'v')."""
    a = pad("R1", "1", "SIG_A", 5.0, 15.0)
    b = pad("R2", "1", "SIG_A", 15.0, 5.0)
    g = grid_for(obstacles([a, b]), rules)
    (pa,), (pb,) = pads_of(g, "R1"), pads_of(g, "R2")
    with pytest.raises(ValueError, match="the axes are"):
        route_connection(g, "SIG_A", [pa], [pb], ("F.Cu",), prefer={"F.Cu": "diag"})


def test_fanout_exemption(rules):
    """C-2's exemption at U7 (wl-sync's N-13 at U11, task R12): a U7 pad against a track of
    one of U7's own pad nets that enters U7's courtyard (the pads' fan-out) needs only the
    default clearance. Without the courtyard, or for a net that has no pin on U7, or
    for a via, C-2's 0.6 mm still holds; and so it does on the inner layers' default."""
    pad15 = rules.item("STIM_OUT", type="Pad", footprint="U7", pad_number="15",
                       pad_type="SMD")
    fan = rules.item("TRIG_OUT", courtyards=frozenset({"U7"}))
    assert rules.clearance("STIM_OUT", "TRIG_OUT", "F.Cu", pad15, fan) == 0.2
    assert rules.clearance("TRIG_OUT", "STIM_OUT", "B.Cu", fan, pad15) == 0.2
    beyond = rules.item("TRIG_OUT")                     # a segment off the courtyard
    assert rules.clearance("STIM_OUT", "TRIG_OUT", "F.Cu", pad15, beyond) == 0.6
    other = rules.item("EVT_BUF", courtyards=frozenset({"U7"}))   # not a U7 net
    assert rules.clearance("STIM_OUT", "EVT_BUF", "F.Cu", pad15, other) == 0.6
    via = rules.item("TRIG_OUT", type="Via", courtyards=frozenset({"U7"}))
    assert rules.clearance("STIM_OUT", "TRIG_OUT", "F.Cu", pad15, via) == 0.6
    # two U7 nets' tracks keep C-2's 0.6 mm between each other, fan-out or not
    fan2 = rules.item("CMP_BUF", courtyards=frozenset({"U7"}))
    assert rules.clearance("TRIG_OUT", "CMP_BUF", "F.Cu", fan, fan2) == 0.6
    # a pad of another part is not U7's
    r5 = rules.item("STIM_OUT", type="Pad", footprint="R5", pad_number="1",
                    pad_type="SMD")
    assert rules.clearance("STIM_OUT", "TRIG_OUT", "F.Cu", r5, fan) == 0.6
