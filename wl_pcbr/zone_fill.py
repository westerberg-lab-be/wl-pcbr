"""Zone filling for the routing driver and the judge (wl-sync task R4, fix round 1).

pcbnew only, no numpy, so KiCad's Python imports it: route/board_io.py fills the board it
builds with it, and a judge fills the boards it judges (its model, and the copy it gives
DRC) with it, so that both see the same fill on every run (in wl-sync, judge_layout.py).

Moved from wl-sync a49ee29 (hardware/gen/zone_fill.py); unchanged but for this docstring.
The zones named below are the breakout's, where the race was found.
"""
from __future__ import annotations

import functools

import pcbnew


def fill_order(zones: list) -> list:
    """Copper zones from the highest priority to the lowest, in KiCad's own order
    (ZONE.HigherPriority: the assigned priority, then the uuid, which KIID_SEED fixes)."""
    def cmp(a, c):
        return -1 if a.HigherPriority(c) else 1 if c.HigherPriority(a) else 0
    return sorted((z for z in zones if not z.GetIsRuleArea()), key=functools.cmp_to_key(cmp))


def fill_zones(b) -> None:
    """Fill every copper zone, one at a time, from the highest priority to the lowest
    (task R4, fix round 1).

    One ZONE_FILLER.Fill over all the zones is not deterministic. A zone knocks out every
    higher-priority zone whose bounding box meets its own, using that zone's fill if it has
    one yet and its outline if not; but the filler waits for the other zone only when the
    two outlines come within the worst clearance. Zones whose boxes overlap but whose
    outlines are farther apart (DGND and the three other grounds across the barrier bands,
    the -12V tree inside +12V) are filled in parallel threads, and the result depends on
    which finished first: about 1 run in 75 gave a different DGND fill, and one build in
    twelve a different +12V/-12V one. Filled one by one in this order, every zone sees each
    higher one filled and each lower one not, on every run."""
    for z in fill_order(list(b.Zones())):
        pcbnew.ZONE_FILLER(b).Fill([z])
