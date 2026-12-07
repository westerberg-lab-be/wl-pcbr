"""wl_pcbr/route/plane_necks.py. Ported from wl-sync a49ee29 (tests/hardware/
test_route_breakout.py, test_stage_11_plane_check_sees_a_pocket: the negative control for
the neck check), onto the tiny board: a GND pour on In1.Cu splits nowhere; a ring of vias of
another net, with two of one side's vias left out (a door of copper), makes a pocket the
check finds, split off at 1.5 mm or less, with its door among the necks it names.
"""
from __future__ import annotations

import math

from tests.helpers import gen_tiny, needs_kicad

GND_POUR = {"net": "GND", "layer": "In1.Cu", "name": "pour_GND",
            "outline": [[1.0, 1.0], [39.0, 1.0], [39.0, 29.0], [1.0, 29.0]],
            "priority": 0, "connect": "solid", "min_width": 0.25}


@needs_kicad
def test_the_neck_check_sees_a_pocket(tmp_path):
    from wl_pcbr.route import plane_necks
    from wl_pcbr.route.stage import RouteResult
    placed = gen_tiny(tmp_path)
    pour = RouteResult(stage=1, name="pour")
    pour.add_zone(**GND_POUR)
    got = plane_necks.measure(placed, [pour], ["GND:In1.Cu"])
    assert plane_necks.first_split(got["GND:In1.Cu"]) is None or \
        plane_necks.first_split(got["GND:In1.Cu"]) > 2.0, got
    # the control: a ring of SIG_B vias, 5.6 mm square at 0.8 mm pitch, door 1.4 mm wide
    ring = RouteResult(stage=2, name="ring")
    x0, y0, n = 32.0, 13.0, 7
    pts = {(x0 + 0.8 * i, y0 + 0.8 * j) for i in range(n + 1) for j in range(n + 1)
           if i in (0, n) or j in (0, n)}
    door = {(x0 + 0.8 * 3, y0), (x0 + 0.8 * 4, y0)}
    for q in sorted(pts - door):
        ring.add_via("SIG_B", [round(q[0], 4), round(q[1], 4)], 0.6, 0.3)
    got = plane_necks.measure(placed, [pour, ring], ["GND:In1.Cu"])
    v = got["GND:In1.Cu"]
    sp = v["splits"][0]
    assert sp["width"] <= 1.5, sp
    box = sp["pieces"][0]["box"]
    assert x0 < box[0] and box[2] < x0 + 0.8 * n and y0 < box[1] and box[3] < y0 + 0.8 * n
    named = [q for s in v["splits"] if s["width"] <= 1.5 for pc in s["pieces"]
             if pc["box"][0] > x0 and pc["box"][2] < x0 + 0.8 * n for q in pc["necks"]]
    assert any(abs(q[0] - (x0 + 2.8)) < 1.0 and abs(q[1] - y0) < 1.0 for q in named), v


def test_the_constants_are_the_judges():
    """The two numbers wl-sync's judge asserted against (judge_layout.Judge.NECK_PIECE_MM2,
    judge_layout.MAXERR); this module owns them now (docs/v0-report.md)."""
    from wl_pcbr.route import plane_necks
    assert plane_necks.NECK_PIECE_MM2 == 5.0 and plane_necks.MAXERR_NM == 5000
    assert math.isclose(plane_necks.STEPS[-1], 2.5) and len(plane_necks.STEPS) == 21


