"""The routing engine: a grid maze router with negotiated congestion, driven stage by stage.

Moved from wl-sync a49ee29 (hardware/gen/route/), where it routed the breakout board. It
grew there from the NI-island trial router, with its rasterisation and search moved to
numpy.

    rules.py   Rules.load(directory, name): widths and clearances from the rule files (no numpy)
    stage.py   the obstacle-file and route-file schemas, Pad, RouteResult (no numpy)
    grid.py    Grid: obstacles as distance fields, thresholded per clearance case (numpy)
    search.py  route_connection(): A* over the grid (numpy)
    negotiate.py negotiate(): negotiated congestion (PathFinder) over route_connection
    board_io.py  extract() and apply(): the only pcbnew code (KiCad's Python; not imported
               here). The driver is wl_pcbr/driver.py.
    plane_necks.py  a pour's necks, measured in KiCad's Python (not imported here)

rules and stage import without numpy, so KiCad's Python (board_io) can use them; the names
below that need numpy are imported only when numpy is there.
"""
from .rules import Rules, RulesError  # noqa: F401
from .stage import (OBSTACLES_SCHEMA, Pad, RouteResult, assert_stayed_local,  # noqa: F401
                    net_order, pads_of, prune_dangling)

try:
    import numpy  # noqa: F401
except ImportError:  # pragma: no cover - KiCad's Python
    pass
else:
    from .grid import Grid  # noqa: F401
    from .search import (Area, Congestion, Copper, Path, ViaSite, rect_area,  # noqa: F401
                         route_connection)
    from .negotiate import (Connection, Hotspot, Negotiated, RoundLog,  # noqa: F401
                            negotiate)
