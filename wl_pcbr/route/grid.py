"""The routing grid: every obstacle as a distance field, thresholded per clearance case
(wl-sync task R1a; numpy). Moved from wl-sync a49ee29 (hardware/gen/route/grid.py); the
history below is wl-sync's. One change here: `rules` is required (wl-sync defaulted it to
its breakout's rule files).

    g = Grid((x0, y0, x1, y1), pitch=0.05, rules=Rules.load(...))
    g.add_obstacles(json.load(open("obstacles.json")))     # stage.py's OBSTACLES_SCHEMA
    g.add_copper(result)                                   # a RouteResult's tracks and vias

The model is the NI trial router's (git show trial-ni-opus:hardware/breakout/
trial_route_ni.py, class Model), moved to numpy and made exact per pair of nets. The trial
kept one occupancy grid per clearance case, each cell holding the id of the one net whose
copper lay within that case's distance, so its cases had to be fixed in advance (it drew
every signal against the breakout's 0.6 mm panel clearance, panel net or not). Here every copper item, keep-out and
hole keeps its own signed distance field (mm, float32, negative inside the item) over its
bounding box grown by the largest distance any rule can ask, for the widest track any rule
asks for (`reach`; `masks` refuses a wider one, which would under-enforce). A query for one net, one width
and one window thresholds each field at the distance that pair of items needs, from
`Rules`: clearance(this net, that item, layer) + half the track's width, or + the via's
radius. So each custom rule and the net-class clearances are applied where they hold
and nowhere else, and a rule changed in the rule files changes the router.

A cell is a candidate track centre (or via centre); a track is drawn between centres of
neighbouring free cells. A small numeric margin (MARGIN, 0.01 mm) is added to every
threshold: it covers the dip of a straight 45-degree step past a convex corner (under
0.003 mm at this pitch) and the polygonisation of round pads. It is not a clearance.

What is held, and from what (`masks`):
- foreign copper (pads, tracks, vias of any other net, and of no net): the rules'
  clearance, per layer, for a track; the largest over the via's layers for a via;
- a via, also: hole to hole (`hole_to_hole`) from every drill, its own net's included
  (a drill is not a net: wl-xshook's lessons §8); copper to hole (`hole_clearance`) from
  every foreign or unplated drill; and the rules' via-to-pad physical clearance (a mask web)
  from every pad it applies to, its own net's included (`Rules.via_pad_web`, which knows the
  rule's exemptions and which pads are SMD);
- a track, also: `hole_clearance` from every foreign or unplated drill;
- keep-outs (rule areas): no track copper on a layer that forbids tracks, no via where any
  layer forbids vias;
- the board edge and every slot: copper held `edge_clearance` from it, and nothing outside
  the board or inside a cut-out.
Zones are not obstacles: a pour is filled after routing and gives way to tracks.

Soft copper (task N1, negotiated congestion). Copper added with `add_copper(result,
group=..., key=...)` belongs to a negotiation group. `masks(..., soft=group)` leaves the
group's copper of other nets out of the walls, and `occupancy(..., soft=group)` counts it
instead: per cell, the distinct other nets of the group whose copper would block there.
Both read one per-object rule (`_limits`), so a cell is contested exactly where it would
otherwise be walled. A net's own group copper is free, as its own hard copper is, except
that its drills still hold its next via `hole_to_hole` away (a drill is not a net): that
stays a wall in `masks`, never a cost. `remove_soft` rips up one connection's soft copper.
Removed objects are tombstoned, not deleted, so object indices (`pad_obj`, callers' lists)
stay valid.

Net ids are uint16 (the board has 747 nets); 0 is no net, foreign to everyone.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .rules import LAYERS, Item, Rules
from .stage import Pad, validate_obstacles

LI = {name: i for i, name in enumerate(LAYERS)}
MARGIN = 0.01
_HARD = {"group": None, "origin": "", "key": ""}
NET_DTYPE = np.uint16


# ---- distance fields --------------------------------------------------------------------
def _seg_dist(X, Y, ax, ay, bx, by):
    vx, vy = bx - ax, by - ay
    ll = vx * vx + vy * vy
    if ll == 0:
        return np.hypot(X - ax, Y - ay)
    t = np.clip(((X - ax) * vx + (Y - ay) * vy) / ll, 0.0, 1.0)
    return np.hypot(X - ax - t * vx, Y - ay - t * vy)


def poly_signed_distance(verts: np.ndarray, X: np.ndarray, Y: np.ndarray) -> np.ndarray:
    """Signed distance from grid points (X, Y) to a polygon: negative inside."""
    n = len(verts)
    ax, ay = verts[:, 0], verts[:, 1]
    bx, by = np.roll(ax, -1), np.roll(ay, -1)
    d = np.full(np.broadcast(X, Y).shape, np.inf)
    inside = np.zeros(d.shape, dtype=bool)
    chunk = max(1, int(4_000_000 // max(1, d.size)))
    for s in range(0, n, chunk):
        e = slice(s, min(n, s + chunk))
        AX, AY = ax[e, None, None], ay[e, None, None]
        BX, BY = bx[e, None, None], by[e, None, None]
        vx, vy = BX - AX, BY - AY
        ll = vx * vx + vy * vy
        ll = np.where(ll == 0, 1.0, ll)
        t = np.clip(((X - AX) * vx + (Y - AY) * vy) / ll, 0.0, 1.0)
        dd = np.hypot(X - AX - t * vx, Y - AY - t * vy)
        d = np.minimum(d, dd.min(axis=0))
        # crossing number: edges that straddle the point's y, crossed to its right
        cond = (AY > Y) != (BY > Y)
        with np.errstate(divide="ignore", invalid="ignore"):
            xint = AX + (Y - AY) * (BX - AX) / (BY - AY)
        inside ^= np.logical_xor.reduce(cond & (X < xint), axis=0)
    return np.where(inside, -d, d)


def poly_inside(verts: np.ndarray, X: np.ndarray, Y: np.ndarray) -> np.ndarray:
    """True where grid points (X, Y) lie inside a polygon (crossing number, edge by edge)."""
    inside = np.zeros(np.broadcast(X, Y).shape, dtype=bool)
    n = len(verts)
    for k in range(n):
        ax, ay = verts[k]
        bx, by = verts[(k + 1) % n]
        if ay == by:
            continue
        rows = (np.minimum(ay, by) < Y) & (Y <= np.maximum(ay, by))     # (ny, 1)
        if not rows.any():
            continue
        xint = ax + (Y - ay) * (bx - ax) / (by - ay)
        inside ^= rows & (X < xint)
    return inside


@dataclass(frozen=True)
class Shape:
    kind: str                 # 'poly', 'seg' or 'circle'
    data: tuple               # poly: vertices; seg: (ax, ay, bx, by, hw); circle: (cx, cy, r)

    @property
    def bbox(self):
        if self.kind == "poly":
            xs = [q[0] for q in self.data]
            ys = [q[1] for q in self.data]
            return min(xs), min(ys), max(xs), max(ys)
        if self.kind == "seg":
            ax, ay, bx, by, hw = self.data
            return min(ax, bx) - hw, min(ay, by) - hw, max(ax, bx) + hw, max(ay, by) + hw
        cx, cy, r = self.data
        return cx - r, cy - r, cx + r, cy + r

    def distance(self, X, Y):
        if self.kind == "poly":
            return poly_signed_distance(np.asarray(self.data, dtype=float), X, Y)
        if self.kind == "seg":
            ax, ay, bx, by, hw = self.data
            return _seg_dist(X, Y, ax, ay, bx, by) - hw
        cx, cy, r = self.data
        return np.hypot(X - cx, Y - cy) - r


@dataclass
class _Obj:
    kind: str                     # 'pad', 'track', 'via', 'hole', 'keepout', 'edge'
    net: int                      # uint16 id; 0 = no net
    netname: str
    layers: tuple                 # layer indices
    shape: Shape
    ctx: Item | None = None       # the item as the rules see it
    web: float = 0.0              # via-to-pad web: a via's copper this far from it, any net
    plated: bool = True           # holes
    forbids: frozenset = frozenset()
    name: str = ""
    rect: tuple = None            # (iy0, iy1, ix0, ix1) of its field, inclusive
    group: str | None = None      # its negotiation group (soft copper); None = hard
    origin: str = ""              # who laid it: a stage name, for `blockers`
    key: str = ""                 # the connection it belongs to, within its group and net
    dkey: tuple = None            # its `_added` dedupe key (shared by a track's segments)
    removed: bool = False         # tombstoned by `remove_soft`
    _field: np.ndarray = field(default=None, repr=False)


@dataclass(frozen=True)
class _Query:
    """What `_limits` needs to know about the net asking: one net, one width, one via."""
    net: str
    nid: int
    hw: float                     # half the track's width
    rv: float                     # the via's radius (0 with no via)
    rd: float                     # the via's drill radius (0 with no via)
    lay: tuple                    # layer indices asked about
    via: bool
    a_track: Item
    a_via: Item


_GONE = (0, -1, 0, -1)            # a tombstone's rect: meets no box


class Grid:
    """Obstacles over a window of the board, on a square grid of `pitch` mm."""

    def __init__(self, window: tuple[float, float, float, float], pitch: float = 0.05,
                 rules: Rules | None = None):
        if rules is None:
            raise TypeError("Grid needs the board's rules: Grid(window, rules=Rules.load(dir, "
                            "name))")
        self.rules = rules
        self.pitch = float(pitch)
        x0, y0, x1, y1 = map(float, window)
        self.x0, self.y0 = x0, y0
        self.nx = int(round((x1 - x0) / self.pitch)) + 1
        self.ny = int(round((y1 - y0) / self.pitch)) + 1
        self.x1, self.y1 = x0 + (self.nx - 1) * self.pitch, y0 + (self.ny - 1) * self.pitch
        self.net_names = [""]
        self.net_ids = {"": 0}
        self.objs: list[_Obj] = []
        self.pads: list[Pad] = []
        self.pad_obj: dict[tuple, int] = {}
        self.outline: list[np.ndarray] = []         # outer first, then cut-outs
        self._added: set = set()
        self._soft: dict[tuple, list[int]] = {}     # (group, net, key) -> object indices
        self._arr = None
        self._on = None
        # How far an item's field must reach: the largest distance any rule asks between
        # it and a track or via centre, for the widest track the rules can ask for.
        # `masks` refuses a width wider than this budget (it would under-enforce).
        via_d, _ = self.rules.via
        self.max_half = max(self.rules.max_width / 2, via_d / 2)
        self.reach = self._need(self.max_half) + 2 * self.pitch

    def _need(self, half: float) -> float:
        """The largest threshold `masks` applies to an item's field for a track of half-width
        (or a via of radius) `half`."""
        r = self.rules
        _, via_drill = r.via
        return max(max(r.max_clearance, r.edge_clearance, r.hole_clearance) + half,
                   r.hole_to_hole + via_drill / 2) + MARGIN

    # -- coordinates -----------------------------------------------------------------------
    def ix(self, x: float) -> int:
        return int(round((x - self.x0) / self.pitch))

    def iy(self, y: float) -> int:
        return int(round((y - self.y0) / self.pitch))

    def x(self, ix: int) -> float:
        return round(self.x0 + ix * self.pitch, 6)

    def y(self, iy: int) -> float:
        return round(self.y0 + iy * self.pitch, 6)

    def net_id(self, name: str) -> int:
        nid = self.net_ids.get(name)
        if nid is None:
            nid = len(self.net_names)
            if nid > np.iinfo(NET_DTYPE).max:
                raise OverflowError("more nets than a uint16 holds")
            self.net_ids[name] = nid
            self.net_names.append(name)
        return nid

    # -- adding obstacles ----------------------------------------------------------------
    def _add(self, o: _Obj) -> int:
        bx0, by0, bx1, by1 = o.shape.bbox
        R = self.reach
        ix0 = max(0, int(math.floor((bx0 - R - self.x0) / self.pitch)))
        ix1 = min(self.nx - 1, int(math.ceil((bx1 + R - self.x0) / self.pitch)))
        iy0 = max(0, int(math.floor((by0 - R - self.y0) / self.pitch)))
        iy1 = min(self.ny - 1, int(math.ceil((by1 + R - self.y0) / self.pitch)))
        if ix1 < ix0 or iy1 < iy0:
            return -1                                   # wholly outside the window
        o.rect = (iy0, iy1, ix0, ix1)
        self.objs.append(o)
        self._arr = None
        return len(self.objs) - 1

    def field_of(self, i: int) -> np.ndarray:
        o = self.objs[i]
        if o._field is None:
            iy0, iy1, ix0, ix1 = o.rect
            X = (self.x0 + np.arange(ix0, ix1 + 1) * self.pitch)[None, :]
            Y = (self.y0 + np.arange(iy0, iy1 + 1) * self.pitch)[:, None]
            o._field = o.shape.distance(X, Y).astype(np.float32)
        return o._field

    def add_obstacles(self, obstacles: dict, *, origin: str = "") -> None:
        """Add a board's obstacles, from `board_io.extract()`'s JSON (stage.py). `origin`
        tags its tracks and vias (the copper already on the board) for `blockers`, as
        `add_copper`'s does; it changes nothing else."""
        validate_obstacles(obstacles)
        for k, v in obstacles["design"].items():
            if k in self.rules.board and abs(self.rules.board[k] - float(v)) > 1e-9:
                raise ValueError(f"the board's {k} is {v} mm, the rule files' "
                                 f"{self.rules.board[k]} mm")
        r = self.rules
        out = obstacles["outline"]
        polys = [out["outer"]] + list(out.get("holes", []))
        for k, poly in enumerate(polys):
            v = np.asarray(poly, dtype=float)
            self.outline.append(v)
            self._on = None
            for a, b in zip(v, np.roll(v, -1, axis=0)):
                self._add(_Obj("edge", 0, "", tuple(range(4)),
                               Shape("seg", (a[0], a[1], b[0], b[1], 0.0)),
                               name="outer" if k == 0 else f"cut-out {k}"))
        for d in obstacles["pads"]:
            p = Pad.from_dict(d)
            nid = self.net_id(p.net)
            lay = tuple(sorted(LI[l] for l in p.layers))
            ctx = r.item(p.net, "Pad", footprint=p.ref, pad_number=p.num,
                         pad_type="SMD" if p.smd else "Through-hole",
                         layers=frozenset(p.layers))
            web = r.via_pad_web(p.smd, p.ref, p.num, p.net, p.layers)
            i = self._add(_Obj("pad", nid, p.net, lay, Shape("poly", p.polygon), ctx, web,
                               name=p.key))
            if i >= 0:
                self.pads.append(p)
                self.pad_obj[(p.ref, p.num)] = i
        for h in obstacles["holes"]:
            nid = self.net_id(h["net"])
            self._add(_Obj("hole", nid, h["net"], tuple(range(4)),
                           Shape("circle", (h["at"][0], h["at"][1], h["diameter"] / 2)),
                           plated=bool(h["plated"])))
        for k in obstacles["keepouts"]:
            self.add_keepout(k["polygon"], k["layers"], k["forbids"], k.get("name", ""))
        tag = {**_HARD, "origin": origin}
        for t in obstacles["tracks"]:
            self._add_track(t, tag)
        for v in obstacles["vias"]:
            self._add_via(v, tag)

    def add_keepout(self, polygon, layers, forbids=("tracks", "vias", "pours"), name=""):
        """A rule area: no track (or via) copper may overlap `polygon` on `layers`."""
        self._add(_Obj("keepout", 0, "", tuple(sorted(LI[l] for l in layers)),
                       Shape("poly", tuple(tuple(map(float, q)) for q in polygon)),
                       forbids=frozenset(forbids), name=name))

    def _dedupe(self, base: tuple, tag: dict) -> tuple | None:
        """The `_added` key for an item, or None if it is already on the grid. Soft copper
        is keyed by its group and connection too, so two connections laying the same piece
        each own a copy (removing one leaves the other's), and a hard copy is separate."""
        dkey = base if tag["group"] is None else base + (tag["group"], tag["key"])
        if dkey in self._added:
            return None
        self._added.add(dkey)
        return dkey

    def _add_tagged(self, o: _Obj, dkey: tuple, tag: dict) -> int:
        o.group, o.origin, o.key, o.dkey = tag["group"], tag["origin"], tag["key"], dkey
        i = self._add(o)
        if i >= 0 and o.group is not None:
            self._soft.setdefault((o.group, o.netname, o.key), []).append(i)
        return i

    def _add_track(self, t: dict, tag: dict | None = None) -> None:
        tag = tag or _HARD
        dkey = self._dedupe(("t", t["net"], t["layer"], round(t["width"], 4),
                             tuple((round(q[0], 4), round(q[1], 4)) for q in t["pts"])), tag)
        if dkey is None:
            return
        nid = self.net_id(t["net"])
        ctx = self.rules.item(t["net"], "Track", layers=frozenset([t["layer"]]))
        for a, b in zip(t["pts"], t["pts"][1:]):
            self._add_tagged(_Obj("track", nid, t["net"], (LI[t["layer"]],),
                                  Shape("seg", (a[0], a[1], b[0], b[1], t["width"] / 2)),
                                  ctx), dkey, tag)

    def _add_via(self, v: dict, tag: dict | None = None) -> None:
        tag = tag or _HARD
        dkey = self._dedupe(("v", v["net"], round(v["at"][0], 4), round(v["at"][1], 4)), tag)
        if dkey is None:
            return
        nid = self.net_id(v["net"])
        ctx = self.rules.item(v["net"], "Via")
        x, y = v["at"]
        self._add_tagged(_Obj("via", nid, v["net"], tuple(range(4)),
                              Shape("circle", (x, y, v["size"] / 2)), ctx), dkey, tag)
        self._add_tagged(_Obj("hole", nid, v["net"], tuple(range(4)),
                              Shape("circle", (x, y, v["drill"] / 2)), plated=True),
                         dkey, tag)

    def add_copper(self, result, *, group: str | None = None, origin: str = "",
                   key: str = "") -> None:
        """Add a RouteResult's tracks, vias and fixed pieces (each once, however often it is
        called with the same result). Its zones are not obstacles (module docstring).

        `origin` names who laid the copper (a stage name), for `blockers`. With `group`, the
        copper is soft: it belongs to that negotiation group, under connection `key`, and
        `remove_soft(group, net, key)` takes it off again. Without `group` it is hard, as
        before (and `key` is not used)."""
        tag = {"group": group, "origin": origin, "key": key}
        for f in result.fixed:
            if "track" in f:
                self._add_track(f["track"], tag)
            if "via" in f:
                self._add_via(f["via"], tag)
        for t in result.tracks:
            self._add_track(t, tag)
        for v in result.vias:
            self._add_via(v, tag)

    def remove_soft(self, group: str, net: str, key: str) -> int:
        """Rip up connection `key` of `net` in `group`: tombstone the soft objects it added
        (indices stay valid; queries skip them) and forget their dedupe keys, so the same
        copper can be added again. Other connections, hard copper and other groups are left
        alone. Returns how many objects were removed."""
        idx = self._soft.pop((group, net, key), [])
        for i in idx:
            o = self.objs[i]
            o.removed = True
            o._field = None
            self._added.discard(o.dkey)
        if idx:
            self._arr = None
        return len(idx)

    # -- queries ---------------------------------------------------------------------------
    def _rects(self):
        if self._arr is None:
            self._arr = np.array([_GONE if o.removed else o.rect for o in self.objs],
                                 dtype=np.int64).reshape(-1, 4)
            self._nets = np.array([o.net for o in self.objs], dtype=NET_DTYPE)
        return self._arr

    def objs_in(self, box) -> np.ndarray:
        """Indices of objects whose field meets the cell box (ix0, iy0, ix1, iy1). A
        removed (tombstoned) object meets no box."""
        a = self._rects()
        if not len(a):
            return np.zeros(0, dtype=np.int64)
        ix0, iy0, ix1, iy1 = box
        hit = (a[:, 0] <= iy1) & (a[:, 1] >= iy0) & (a[:, 2] <= ix1) & (a[:, 3] >= ix0)
        return np.nonzero(hit)[0]

    def _slices(self, o, box):
        ix0, iy0, ix1, iy1 = box
        oy0, oy1, ox0, ox1 = o.rect
        y0, y1 = max(iy0, oy0), min(iy1, oy1)
        x0, x1 = max(ix0, ox0), min(ix1, ox1)
        return ((slice(y0 - iy0, y1 - iy0 + 1), slice(x0 - ix0, x1 - ix0 + 1)),
                (slice(y0 - oy0, y1 - oy0 + 1), slice(x0 - ox0, x1 - ox0 + 1)))

    def board_mask(self, box) -> np.ndarray:
        """True where a cell centre lies on the board (inside the outer edge, outside
        every cut-out). Computed once for the grid, row by row."""
        if self._on is None:
            on = np.ones((self.ny, self.nx), dtype=bool)
            if self.outline:
                X = (self.x0 + np.arange(self.nx) * self.pitch)[None, :]
                step = max(1, 2_000_000 // self.nx)
                for r0 in range(0, self.ny, step):
                    Y = (self.y0 + np.arange(r0, min(self.ny, r0 + step)) * self.pitch)[:, None]
                    band = poly_inside(self.outline[0], X, Y)
                    for v in self.outline[1:]:
                        if v[:, 1].max() < Y.min() or v[:, 1].min() > Y.max():
                            continue
                        band &= ~poly_inside(v, X, Y)
                    on[r0:r0 + len(band)] = band
            self._on = on
        ix0, iy0, ix1, iy1 = box
        return self._on[iy0:iy1 + 1, ix0:ix1 + 1]

    def _query(self, net: str, width: float, layers, via) -> _Query:
        """The asking net's side of every threshold. Refuses a width past the grid's
        clearance budget (it would under-enforce)."""
        r = self.rules
        hw = width / 2
        half = max(hw, via[0] / 2) if via is not None else hw
        if self._need(half) > self.reach - 2 * self.pitch + 1e-9:
            raise ValueError(f"a {width} mm track is wider than this grid's clearance budget "
                             f"(the widest the rules ask for is {r.max_width} mm): items "
                             f"farther than {self.reach:.3f} mm would go unchecked")
        rv, rd = (via[0] / 2, via[1] / 2) if via is not None else (0.0, 0.0)
        return _Query(net, self.net_ids.get(net, -1), hw, rv, rd,
                      tuple(sorted(LI[l] if isinstance(l, str) else l for l in layers)),
                      via is not None, r.item(net, "Track"), r.item(net, "Via"))

    def _limits(self, q: _Query, o: _Obj):
        """The one clearance model: how close to object `o` the asking net's track centre
        (per layer) and via centre may come. Returns ([(layer index, t)], t or None): a
        centre is blocked where `o`'s field is < t. `masks`, `occupancy` and `blockers` all
        threshold by this, so they cannot drift apart."""
        r = self.rules
        trk = []
        vt = None
        k = o.kind
        if k == "edge":
            t = r.edge_clearance + q.hw + MARGIN
            trk = [(L, t) for L in q.lay]
            if q.via:
                vt = r.edge_clearance + q.rv + MARGIN
        elif k == "keepout":
            if "tracks" in o.forbids:
                t = q.hw + MARGIN
                trk = [(L, t) for L in q.lay if L in o.layers]
            if q.via and "vias" in o.forbids:
                vt = q.rv + MARGIN
        elif k == "hole":
            foreign = o.net != q.nid or o.net == 0 or not o.plated
            if foreign:
                t = r.hole_clearance + q.hw + MARGIN
                trk = [(L, t) for L in q.lay]
            if q.via:
                t = r.hole_to_hole + q.rd
                if foreign:
                    t = max(t, r.hole_clearance + q.rv)
                vt = t + MARGIN
        else:                                           # copper: pad, track, via
            own = o.net == q.nid and q.nid != 0
            if not own:
                trk = [(L, r.clearance(q.net, o.netname, LAYERS[L], q.a_track, o.ctx)
                        + q.hw + MARGIN) for L in q.lay if L in o.layers]
            if q.via:
                t = -math.inf
                if not own:
                    t = max(r.clearance(q.net, o.netname, LAYERS[L], q.a_via, o.ctx)
                            for L in o.layers)
                if o.web:                      # physical_clearance (via to pad), any net
                    t = max(t, o.web)
                if t > -math.inf:
                    vt = t + q.rv + MARGIN
        return trk, vt

    def _is_soft(self, o: _Obj, q: _Query, soft: str) -> bool:
        """Whether `o` is soft for the asking net in group `soft`: the group's copper of any
        other net (or of no net). The net's own group copper is not soft: it is held as its
        hard copper is, which for a track or via of its own is nothing, and for its own
        drill is `hole_to_hole` from the next via."""
        return o.group == soft and not (o.net == q.nid and q.nid != 0)

    def masks(self, net: str, width: float, box, layers, via: tuple[float, float] | None,
              *, soft: str | None = None):
        """Blocked cells in the cell box (ix0, iy0, ix1, iy1), inclusive.

        Returns ({layer index: bool array, True = no track centre of `net` at `width`},
        bool array, True = no via centre of `net`, or None when `via` is None). `via` is
        (diameter, drill). The window's frame is blocked, so a search never leaves it.

        With `soft`, the copper of negotiation group `soft` is left out where it would block
        as another net's (`_is_soft`); `occupancy` counts it instead. Without it, every
        object blocks, soft or hard."""
        q = self._query(net, width, layers, via)
        ix0, iy0, ix1, iy1 = box
        shape = (iy1 - iy0 + 1, ix1 - ix0 + 1)
        blk = {L: np.zeros(shape, dtype=bool) for L in q.lay}
        vblk = np.zeros(shape, dtype=bool) if via is not None else None
        for i in self.objs_in(box):
            o = self.objs[i]
            if soft is not None and self._is_soft(o, q, soft):
                continue
            trk, vt = self._limits(q, o)
            if not trk and vt is None:
                continue
            f = self.field_of(i)
            wsl, fsl = self._slices(o, box)
            sub = f[fsl]
            for L, t in trk:
                blk[L][wsl] |= sub < t
            if vt is not None:
                vblk[wsl] |= sub < vt
        on = self.board_mask(box)
        for L in q.lay:
            blk[L] |= ~on
            blk[L][0, :] = blk[L][-1, :] = True
            blk[L][:, 0] = blk[L][:, -1] = True
        if vblk is not None:
            vblk |= ~on
            vblk[0, :] = vblk[-1, :] = True
            vblk[:, 0] = vblk[:, -1] = True
        return blk, vblk

    def occupancy(self, net: str, width: float, box, layers, via: tuple[float, float] | None,
                  soft: str, weights: dict | None = None):
        """Contested cells in the cell box: what `masks(..., soft=soft)` left out.

        Returns ({layer index: uint8 array}, uint8 array or None when `via` is None): per
        cell, how many distinct other nets of group `soft` have copper that would block
        `net`'s track centre at `width` (or its via centre) there, by `masks`' thresholds
        (`_limits`). A net counts once however many of its objects reach the cell; the
        asking net's own copper never counts. Counts saturate at 255. The board's edge and
        the window's frame are walls, not occupancy, and are not counted.

        weights (task N3, round 3): {net name: weight >= 0}. Given, each other net counts
        its weight instead of 1 (a net not named counts 1.0), and the arrays are float32 and
        do not saturate. The cells that count are the same; only what each net adds
        differs."""
        if weights is not None:
            bad = {k: v for k, v in weights.items() if not (math.isfinite(v) and v >= 0.0)}
            if bad:
                raise ValueError(f"occupancy weights must be finite and >= 0: {bad}")
        q = self._query(net, width, layers, via)
        ix0, iy0, ix1, iy1 = box
        shape = (iy1 - iy0 + 1, ix1 - ix0 + 1)
        dt = np.uint16 if weights is None else np.float32
        cnt = {L: np.zeros(shape, dtype=dt) for L in q.lay}
        vcnt = np.zeros(shape, dtype=dt) if via is not None else None
        by_net: dict[int, list[int]] = {}
        for i in self.objs_in(box):
            o = self.objs[i]
            if self._is_soft(o, q, soft):
                by_net.setdefault(o.net, []).append(int(i))
        for n in sorted(by_net):
            hits = []
            for i in by_net[n]:
                o = self.objs[i]
                trk, vt = self._limits(q, o)
                if trk or vt is not None:
                    hits.append((i, o, trk, vt))
            if not hits:
                continue
            # one net's blocks, OR-ed over the union of its objects' windows, then counted once
            ry0 = min(max(iy0, o.rect[0]) for _, o, _, _ in hits)
            ry1 = max(min(iy1, o.rect[1]) for _, o, _, _ in hits)
            rx0 = min(max(ix0, o.rect[2]) for _, o, _, _ in hits)
            rx1 = max(min(ix1, o.rect[3]) for _, o, _, _ in hits)
            sub_box = (rx0, ry0, rx1, ry1)
            sshape = (ry1 - ry0 + 1, rx1 - rx0 + 1)
            one = {}
            vone = None
            for i, o, trk, vt in hits:
                f = self.field_of(i)
                wsl, fsl = self._slices(o, sub_box)
                sub = f[fsl]
                for L, t in trk:
                    a = one.get(L)
                    if a is None:
                        a = one[L] = np.zeros(sshape, dtype=bool)
                    a[wsl] |= sub < t
                if vt is not None:
                    if vone is None:
                        vone = np.zeros(sshape, dtype=bool)
                    vone[wsl] |= sub < vt
            at = (slice(ry0 - iy0, ry1 - iy0 + 1), slice(rx0 - ix0, rx1 - ix0 + 1))
            if weights is None:
                for L, a in one.items():
                    cnt[L][at] += a
                if vone is not None:
                    vcnt[at] += vone
            else:
                wt = np.float32(weights.get(self.net_names[n], 1.0))
                for L, a in one.items():
                    cnt[L][at] += a * wt
                if vone is not None:
                    vcnt[at] += vone * wt
        if weights is not None:
            return cnt, vcnt
        occ = {L: np.minimum(c, 255).astype(np.uint8) for L, c in cnt.items()}
        vocc = np.minimum(vcnt, 255).astype(np.uint8) if vcnt is not None else None
        return occ, vocc

    def blockers(self, cells, net: str, width: float) -> list[tuple[str, str]]:
        """The hard copper (and other hard obstacles) that blocks `net` at `cells`.

        `cells` is a list of (layer, x, y), in mm: a layer name for a track centre of `net`
        at `width` on that layer, or "via" for a via centre of `net` (the rules' via). Only
        hard objects (no negotiation group) are reported, each as (netname, what):
        - a track or via: (its net, its origin), e.g. ("DGND", "stage-07");
        - a pad: (its net, "pad:<ref>.<num>");
        - a drill: (its net, "hole:<origin>"), "hole:" for the board's own holes;
        - a keep-out: ("", "keepout:<name>"); the board edge or a slot: ("", "edge:<name>").
        Returns them once each, sorted. A cell off the board is reported by the edge that
        holds it (a cell far outside the board, beyond every edge's reach, reports nothing);
        a cell outside the grid is refused."""
        out = set()
        for lay, x, y in cells:
            ix, iy = self.ix(x), self.iy(y)
            if not (0 <= ix < self.nx and 0 <= iy < self.ny):
                raise ValueError(f"({x}, {y}) is outside the grid")
            is_via = lay == "via"
            q = self._query(net, width, () if is_via else (lay,),
                            self.rules.via if is_via else None)
            box = (ix, iy, ix, iy)
            for i in self.objs_in(box):
                o = self.objs[i]
                if o.group is not None:
                    continue
                trk, vt = self._limits(q, o)
                t = vt if is_via else (trk[0][1] if trk else None)
                if t is None:
                    continue
                oy0, _, ox0, _ = o.rect
                if not self.field_of(i)[iy - oy0, ix - ox0] < t:
                    continue
                if o.kind in ("track", "via"):
                    out.add((o.netname, o.origin))
                elif o.kind == "pad":
                    out.add((o.netname, f"pad:{o.name}"))
                elif o.kind == "hole":
                    out.add((o.netname, f"hole:{o.origin}"))
                else:
                    out.add(("", f"{o.kind}:{o.name}"))
        return sorted(out)

    def inside_cells(self, i: int, inset: float):
        """Cells (iy, ix) whose centres lie inside object i by at least `inset` mm (or, if
        none does, inside it at all)."""
        o = self.objs[i]
        f = self.field_of(i)
        ys, xs = np.nonzero(f <= -inset)
        if not len(ys):
            ys, xs = np.nonzero(f <= 0)
        return ys + o.rect[0], xs + o.rect[2]

    def copper_objs(self, net: str) -> list[int]:
        nid = self.net_ids.get(net)
        return [i for i, o in enumerate(self.objs)
                if nid is not None and o.net == nid and o.kind in ("track", "via", "pad")
                and not o.removed]
