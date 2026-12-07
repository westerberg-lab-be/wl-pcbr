"""Negotiated congestion (wl-sync task N3): `negotiate()`, PathFinder's loop over the grid A*.

Moved from wl-sync a49ee29 (hardware/gen/route/negotiate.py), unchanged but for this line;
the history below is wl-sync's (its test file is tests/test_route_negotiate.py here).

PathFinder (McMurchie and Ebeling, 1995), on the engine's own grid, rules and search. A
group of connections is routed together, its copper soft (`Grid.add_copper(..., group=,
key=)`): a connection may cross another group net's copper at a price instead of being
walled by it, and everything outside the group (pads, keep-outs, earlier copper) stays hard.

1. Round 0 routes every connection, in the order given, with congestion
   (`route_connection(..., congestion=)`), and lays each path as soft copper under its key.
   A connection that finds no path is tried once more with soft copper free (no history, no
   present price). If that fails too it is hard-blocked: no amount of negotiating can route
   it, so it is reported with the hard obstacles that wall its terminals in
   (`Grid.blockers`) and never searched again (RF-5).
2. A path is contested where one of its cells (or vias) has occupancy > 0: another group
   net's copper would block it there, by the one clearance model (`Grid.occupancy`).
3. When nothing is contested the `checks` run (callables (grid, paths) -> [Hotspot]): the
   congestion that is not overlap, such as a plane neck under its floor. A hotspot adds
   `hot_step` to the history of every layer and of the via array within its radius, and
   rips every connection of the nets it names. The loop goes on.
4. Otherwise the prices rise: the present factor by `p_growth`, the history of every
   contested cell by `h_step`, and the pair history of every two nets that met this round
   by `pair_step`. Then every connection is ripped up (`Grid.remove_soft`) and re-routed,
   one at a time in the order given, each seeing the others' current copper.
5. It stops when it has converged (nothing contested and the checks clean), at
   `max_rounds` rounds (round 0 included), or when it has stalled: `stall_rounds` rounds in
   a row without the count of contested cells plus hotspots falling below its least so far.
   On a stop that is not convergence, `blockers` names the hard obstacles walling the
   contested cells.

The price of a step (task N2, and round 3's terms in `search.Congestion`):

    length x layer x (1 + history + line) x (1 + p_fac x occupancy)
      + entry x p_fac x (rise in occupancy)

where occupancy counts each other net at its weight, 1 + the pair history of the two nets.
Three things in it are round 3's, each the remedy for a way the textbook loop stalled on
the crossing-bundles benchmark (task-N3-report.md, rounds 1 and 2):

- Pair history, not cell history, holds a conflict. A crossing slides along at no extra
  length, so the history of the cells it sat on never builds up where it is; the price of
  meeting a given net does, wherever they meet. A conflict that persists grows dear and a
  new one stays cheap, so a net trades its old partners for new ones until no exchange is
  left: that is what breaks the 2-2 split of the bundles over the layers, where every net
  crosses as many others on either layer and no single move pays at equal prices.
  Cell history (`h_step`) is off by default.
- The entry price makes a conflict cost about the same whether it is a crossing or an
  overlap. Per cell, an overlap along an 8 mm channel cost ten times a crossing, so a net
  never took the overlap that lets two nets in a full channel change lanes.
- The flight line (beta x the distance from the line between a connection's terminals,
  added to every cell's history) breaks the ties among equally short octilinear paths so
  that a bundle keeps its pads' order across a channel. It applies only to a connection
  that has been contested, so a group with no conflict routes exactly as the sequential
  router does.

Everything is ordered by the connections' order (keys are unique) and by sorted net
names; there is no randomness and no clock in any decision, so a run is repeatable byte
for byte; `RoundLog.seconds` is recorded but compared by nothing.

When it returns, the group's soft copper on the grid is exactly the final paths' (RF-2): a
caller that keeps them removes each key's soft copper and lays the path as hard copper (or
as its stage's result).

Constants (round 3, 2026-12-02), chosen on the three benchmarks in
tests/hardware/test_route_negotiate.py (`BENCHES`) and nowhere else: p_fac0 0.1, p_growth
1.3, pair_step 1.0, entry 10.0, line_bias 0.05, h_step 0 (off), hot_step 4.0 (untested by
the benchmarks), max_rounds 40, stall_rounds 40. Rounds to converge, and how each fared with
one constant at a time moved by 50% either way (task-N3-round3-report.md has every run):

- faithful bundles (through-hole, no vias): 8 rounds; 10 of the 11 settings converge (entry
  5 does not).
- realistic bundles (SMD, vias): 15 rounds; 8 of 11 converge, some only after 34-38 rounds;
  entry 5, entry 15 and line_bias 0.025 do not. NOT ROBUST: with the other constants at
  these values, entry 10 is the only one of 5, 10, 15, 20 and 30 at which it converges.
- J7 belt (SMD and through-hole, vias, part keep-outs): 5 rounds; 11 of 11 converge.

With entry 20 the faithful bundles and the belt converge at all 11 settings and the
realistic bundles at 3 of them (entry 10, pair_step 0.5 and 1.5). The longest run of
rounds without a new least count of contested cells before a run converged was 26, so a
stall rule shorter than that stops runs that would converge: stall_rounds is max_rounds.

The portfolio (round 4, 2026-12-02). One set of constants is a point, and for the realistic
bundles a fragile one, so negotiate() tries a fixed, ordered list of sets, each multipliers
on the centre above, and returns the first that converges (`PORTFOLIO`; `Negotiated.attempts`
says which were tried). The order is fixed, so the result is as repeatable as one set's.
Each set, and why it is there (the runs: task-N3-round4-report.md):

1. centre: the constants above. All three benchmarks converge with it.
2. dear-entry (entry x2, pair_step x0.5): for an entry too cheap. At the centre it converges
   all three (faithful 7, realistic 17, belt 7 rounds); with the centre's entry halved (5),
   where the centre set fails on the faithful and the realistic bundles, it converges both.
3. cheap-entry (entry x2/3): for an entry too dear. The realistic bundles fail at entry 15,
   20 and 30 with the other constants at the centre, and converge at 10.
4. strong-line (line_bias x2): for a tie-break too weak. The realistic bundles fail at
   line_bias 0.025 and converge at 0.05.
5. slow-growth (p_growth x0.5): the quickest realistic run seen (8 rounds, at 1.15).

With the centre moved 50% either way on each constant, one at a time, and the whole
portfolio scaled with it, the portfolio converges at all 11 settings on each benchmark (33
of 33), against 29 of 33 for the centre set alone. Sets 4 and 5 were never reached there;
they are the next fallbacks. This was measured on the same three benchmarks the sets were
chosen on, so it shows the portfolio covers their region, not that it generalises.
A run that converges nowhere tries every set: up to five times max_rounds rounds.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import numpy as np

from .grid import LI, Grid
from .rules import LAYERS
from .search import (Congestion, Path, ViaSite, _terminal_bbox, _terminal_mask,
                     route_connection)

# How far round the contested cells `blockers` looks for the hard copper walling them (mm),
# and how far past its terminals' box a hard-blocked connection's report looks.
WALL_REACH = 1.0
WALL_MARGIN = 1.0
# The loop's constants (the module docstring says how they were chosen).
P_FAC0 = 0.1                # the present factor's start...
P_GROWTH = 1.3              # ...and its growth each round
H_STEP = 0.0                # cell history per contested round: off (pair history does its work)
PAIR_STEP = 1.0             # pair history per round two nets meet
ENTRY = 10.0                # mm per unit of occupancy entered, times the present factor
LINE_BIAS = 0.05            # the flight-line tie-break, per mm off the line...
LINE_CAP = math.inf         # ...up to this many mm off it
STALL_ROUNDS = 40           # = max_rounds: progress comes in bursts (the module docstring)
# The constant sets tried in order, as multipliers on the constants above (the module
# docstring says why each).
PORTFOLIO = (
    ("centre", {}),
    ("dear-entry", {"entry": 2.0, "pair_step": 0.5}),
    ("cheap-entry", {"entry": 2.0 / 3.0}),
    ("strong-line", {"line_bias": 2.0}),
    ("slow-growth", {"p_growth": 0.5}),
)
_VIA = len(LAYERS)          # the via array's index in a cell key (layer index, iy, ix)


@dataclass(frozen=True)
class Connection:
    key: str                  # unique in the group; also the soft-copper key
    net: str
    sources: tuple
    goals: tuple
    layers: tuple
    kwargs: tuple = ()        # (name, value) pairs passed to route_connection


@dataclass(frozen=True)
class Hotspot:                # from a check: congestion that is not overlap
    kind: str                 # e.g. "neck:+5V:In2.Cu", "walled:U15.4"
    x: float
    y: float
    radius: float
    nets: tuple               # nets whose copper lies there, to be ripped up


@dataclass
class RoundLog:
    round: int
    contested_cells: int      # distinct contested cells (per layer, and the via array)
    ripped: tuple             # connection keys ripped up and re-routed in this round
    hotspots: tuple           # Hotspot.kind, found after this round's routing
    vias: int
    length_mm: float
    seconds: float = field(default=0.0, compare=False)   # wall time: logged, never decides


@dataclass
class Negotiated:
    paths: dict               # key -> search.Path
    converged: bool
    rounds: list              # [RoundLog]
    contested: list           # [(key, [(layer, x, y)])] at stop
    hard_blocked: list        # [(key, [(netname, origin)])]: unroutable even ignoring soft copper
    blockers: list            # [(netname, origin)] walling the contested cells, sorted
    stop: str = ""            # "converged", "stalled" or "max_rounds"
    attempts: list = field(default_factory=list)   # [(set name, converged, rounds)], in order
    constants: dict = field(default_factory=dict)  # the constants of the attempt returned

    @property
    def complete(self) -> bool:
        """Converged with every connection routed. `converged` alone is not enough: a
        hard-blocked connection is missing from `paths` in a converged result (it contests
        nothing). A caller must check this before laying any path (task R13, the corner
        review's I-2)."""
        return self.converged and not self.hard_blocked


@dataclass
class _Laid:
    """A path as `Grid.add_copper` reads a RouteResult."""
    tracks: list
    vias: list
    fixed: tuple = ()


def negotiate(grid: Grid, conns: list[Connection], *, group: str = "neg",
              checks: tuple = (),
              max_rounds: int = 40, p_fac0: float = P_FAC0, p_growth: float = P_GROWTH,
              h_step: float = H_STEP, pair_step: float = PAIR_STEP, entry: float = ENTRY,
              line_bias: float = LINE_BIAS, hot_step: float = 4.0,
              stall_rounds: int = STALL_ROUNDS, portfolio: tuple = PORTFOLIO) -> Negotiated:
    """Route `conns` together by negotiated congestion (the module docstring). The grid
    keeps the final paths as soft copper of `group`, which must hold none when called.

    The constants given are the centre; `portfolio` is the ordered constant sets tried, each
    (name, {constant: multiplier}) on that centre (p_growth's multiplier scales its excess
    over 1). The first set that converges is returned; if none does, the attempt that ended
    with the fewest contested cells (the earliest of equals), its paths laid again as the
    group's soft copper. A connection hard-blocked in one attempt is hard-blocked in all
    (soft copper ignored, no constant routes it), so it is searched in the first only. A set
    whose scaled constants equal an earlier set's is skipped (recorded in `attempts` with
    converged None and 0 rounds): the search is deterministic, so it would repeat that one.
    A caller lays the paths only if `Negotiated.complete`: a converged result can still
    leave a hard-blocked connection out of `paths`."""
    keys = [c.key for c in conns]
    if len(set(keys)) != len(keys):
        dup = sorted({k for k in keys if keys.count(k) > 1})
        raise ValueError(f"connection keys must be unique in the group: {dup} repeat")
    for c in conns:
        if any(name == "congestion" for name, _ in c.kwargs):
            raise ValueError(f"connection {c.key!r} passes congestion; negotiate sets it")
    if any(k[0] == group for k in grid._soft):
        raise ValueError(f"the grid already holds soft copper of group {group!r}")
    if max_rounds < 1 or stall_rounds < 1:
        raise ValueError("max_rounds and stall_rounds must be at least 1")
    if not portfolio:
        raise ValueError("the portfolio must hold at least one constant set")
    centre = dict(p_fac0=p_fac0, p_growth=p_growth, h_step=h_step, pair_step=pair_step,
                  entry=entry, line_bias=line_bias)
    hard: list = []
    attempts: list = []
    best = None
    tried: list = []
    for name, mult in portfolio:
        cons = _scaled(centre, mult)
        if cons in tried:                # a set equal to an earlier one (line_bias 0 makes
            attempts.append((name, None, 0))     # strong-line the centre): its rounds would
            continue                             # repeat that attempt's exactly
        tried.append(cons)
        skip = {k for k, _ in hard}
        neg = _attempt(grid, [c for c in conns if c.key not in skip], group, checks,
                       max_rounds, hot_step, stall_rounds, **cons)
        hard += neg.hard_blocked
        attempts.append((name, neg.converged, len(neg.rounds)))
        neg.constants = cons
        if neg.converged:
            best = neg
            break
        left = neg.rounds[-1].contested_cells + len(neg.rounds[-1].hotspots)
        if best is None or left < best_left:
            best, best_left = neg, left
        for c in conns:                              # clear the board for the next set
            grid.remove_soft(group, c.net, c.key)
    else:
        for c in conns:                              # the best attempt's copper, again
            if c.key in best.paths:
                p = best.paths[c.key]
                grid.add_copper(_Laid(p.tracks(), p.vias()), group=group, key=c.key)
    best.hard_blocked = hard
    best.attempts = attempts
    return best


def _scaled(centre: dict, mult: dict) -> dict:
    """The centre's constants with `mult` applied: p_growth's excess over 1 scaled, the
    others scaled outright."""
    out = dict(centre)
    for k, m in mult.items():
        if k not in out:
            raise ValueError(f"portfolio names {k!r}, not one of {sorted(out)}")
        out[k] = 1.0 + (out[k] - 1.0) * m if k == "p_growth" else out[k] * m
    return out


def _attempt(grid: Grid, conns: list, group: str, checks: tuple, max_rounds: int,
             hot_step: float, stall_rounds: int, *, p_fac0: float, p_growth: float,
             h_step: float, pair_step: float, entry: float, line_bias: float) -> Negotiated:
    """One negotiation at one set of constants (the module docstring's loop)."""
    # history over the whole grid (N2's Congestion asks for it), on the layers in play only;
    # soft copper free is no history at all and no present price
    shape = (grid.ny, grid.nx)
    hist = {L: np.zeros(shape, dtype=np.float32)
            for L in sorted({LI[l] for c in conns for l in c.layers})}
    vhist = np.zeros(shape, dtype=np.float32)
    free = Congestion(group, {}, None, 0.0)
    p_fac = float(p_fac0)
    paths: dict[str, Path] = {}
    hard: list = []
    blocked: set = set()
    by_key = {c.key: c for c in conns}
    pair: dict = {}                                  # (net, other net) -> pair history
    met: set = set()                                 # keys contested in some round
    lines = {c.key: _flight_line(grid, c) for c in conns}

    def search(c, cg):
        return route_connection(grid, c.net, list(c.sources), list(c.goals), c.layers,
                                **dict(c.kwargs), congestion=cg)

    def priced(c):
        w = {b: 1.0 + h for (a, b), h in sorted(pair.items()) if a == c.net}
        ln = lines[c.key]
        return Congestion(group, hist, vhist, p_fac, entry, w or None,
                          None if (ln is None or c.key not in met or not line_bias)
                          else (ln[0], ln[1], line_bias, LINE_CAP))

    def lay(c):
        """Route c at the current prices, or soft-free if that fails, and lay it soft; or
        report it hard-blocked."""
        p = search(c, priced(c))
        if p is None:
            p = search(c, free)
        if p is None:
            paths.pop(c.key, None)
            blocked.add(c.key)
            hard.append((c.key, _walled_in(grid, c, group)))
            return
        paths[c.key] = p
        grid.add_copper(_Laid(p.tracks(), p.vias()), group=group, key=c.key)

    rounds: list[RoundLog] = []
    t0 = time.perf_counter()
    for c in conns:
        lay(c)
    ripped: tuple = ()
    best, since = math.inf, 0
    rnd = 0
    while True:
        contested = []                               # [(key, [(layer, x, y)])]
        cells = set()                                # {(layer index or _VIA, iy, ix)}
        for c in conns:
            if c.key in paths:
                named, keyed = _contested(grid, group, c, paths[c.key])
                if named:
                    contested.append((c.key, named))
                    cells |= keyed
        hot = []
        if not cells:
            view = {c.key: paths[c.key] for c in conns if c.key in paths}
            for chk in checks:
                hot.extend(chk(grid, view))
        rounds.append(RoundLog(rnd, len(cells), ripped, tuple(h.kind for h in hot),
                               sum(len(p.vias()) for p in paths.values()),
                               round(sum(_length(p) for p in paths.values()), 4),
                               round(time.perf_counter() - t0, 3)))
        if not cells and not hot:
            return Negotiated(paths, True, rounds, [], hard, [], "converged")
        metric = len(cells) + len(hot)
        if metric < best:
            best, since = metric, 0
        else:
            since += 1
        stop = ("stalled" if since >= stall_rounds else
                "max_rounds" if len(rounds) >= max_rounds else None)
        if stop:
            return Negotiated(paths, False, rounds, contested, hard,
                              _walling(grid, group, by_key, paths, contested), stop)
        # raise the prices: cell history, the hotspots, the present factor, and the history
        # of every net pair that met this round (once a round however often it met)
        if h_step:
            _charge(grid, hist, vhist, cells, h_step)
        for h in hot:
            _heat(grid, hist, vhist, h, hot_step)
        p_fac *= p_growth
        seen = set()
        for k, _ in contested:
            c = by_key[k]
            met.add(k)
            for k2 in _holders(grid, group, c, paths[k]):
                n2 = by_key[k2].net
                if n2 != c.net:
                    seen.add((c.net, n2))
        for nn in sorted(seen):
            pair[nn] = pair.get(nn, 0.0) + pair_step
        # rip up and re-route every connection, one at a time in the connections' order,
        # each seeing the others' current copper (PathFinder's round)
        t0 = time.perf_counter()
        rnd += 1
        again = [c for c in conns if c.key in paths]
        for c in again:
            grid.remove_soft(group, c.net, c.key)
            paths.pop(c.key, None)
            lay(c)
        ripped = tuple(c.key for c in again)


def _flight_line(grid: Grid, c: Connection):
    """((ax, ay), (bx, by)): the centres of c's source terminals and of its goal terminals
    (ViaSite goals have no place), the line its path is steered along once it has met
    another net; None if either end has no place."""
    def centre(terms):
        bs = [b for b in (_terminal_bbox(grid, t) for t in terms
                          if not isinstance(t, ViaSite)) if b is not None]
        if not bs:
            return None
        return (sum((b[0] + b[2]) / 2 for b in bs) / len(bs),
                sum((b[1] + b[3]) / 2 for b in bs) / len(bs))
    a, b = centre(c.sources), centre(c.goals)
    return None if a is None or b is None else (a, b)


def _holders(grid: Grid, group: str, c: Connection, path: Path) -> list:
    """The keys of the group's other connections whose soft copper would block `path`
    (its cells, and its vias in the via array), by the one clearance model; in order of
    first meeting, then sorted by nothing else (the caller orders by conn order)."""
    vias = path.vias()
    q = grid._query(path.net, path.width, c.layers, _via_of(c, path) if vias else None)
    pts = [(LI[lay], x, y) for lay, x, y in path.cells] + \
        [(_VIA, v["at"][0], v["at"][1]) for v in vias]
    out = []
    seen = set()
    for L, x, y in pts:
        ix, iy = grid.ix(x), grid.iy(y)
        for i in grid.objs_in((ix, iy, ix, iy)):
            o = grid.objs[i]
            if o.key in seen or not grid._is_soft(o, q, group):
                continue
            trk, vt = grid._limits(q, o)
            t = vt if L == _VIA else next((t for LL, t in trk if LL == L), None)
            if t is None:
                continue
            oy0, _, ox0, _ = o.rect
            if grid.field_of(int(i))[iy - oy0, ix - ox0] < t:
                seen.add(o.key)
                out.append(o.key)
    return out


def _length(p: Path) -> float:
    return sum(math.hypot(b[0] - a[0], b[1] - a[1])
               for t in p.tracks() for a, b in zip(t["pts"], t["pts"][1:]))


def _via_of(c: Connection, path: Path):
    """The via the search asked about for c: the rules' via, if c may use one."""
    kw = dict(c.kwargs)
    return path.via if (kw.get("allow_via", True)
                        or any(isinstance(g, ViaSite) for g in c.goals)) else None


def _contested(grid: Grid, group: str, c: Connection, path: Path):
    """The cells of `path` that another group net's copper would block, as
    ([(layer, x, y)], {(layer index or _VIA, iy, ix)}). A via is contested at its centre
    in the via array; its cells on each layer are tested as track cells too."""
    ixs = [grid.ix(x) for _, x, _ in path.cells]
    iys = [grid.iy(y) for _, _, y in path.cells]
    box = (max(0, min(ixs) - 1), max(0, min(iys) - 1),
           min(grid.nx - 1, max(ixs) + 1), min(grid.ny - 1, max(iys) + 1))
    vias = path.vias()
    via = _via_of(c, path) if vias else None
    occ, vocc = grid.occupancy(path.net, path.width, box, c.layers, via, group)
    named, keyed = [], set()
    for (lay, x, y), ix, iy in zip(path.cells, ixs, iys):
        L = LI[lay]
        if occ[L][iy - box[1], ix - box[0]] and (L, iy, ix) not in keyed:
            keyed.add((L, iy, ix))
            named.append((lay, x, y))
    for v in vias:
        x, y = v["at"]
        ix, iy = grid.ix(x), grid.iy(y)
        if vocc[iy - box[1], ix - box[0]] and (_VIA, iy, ix) not in keyed:
            keyed.add((_VIA, iy, ix))
            named.append(("via", x, y))
    return named, keyed


def _charge(grid: Grid, hist: dict, vhist: np.ndarray, cells: set, step: float) -> None:
    """Add `step` to the history of each contested cell (per layer, and in the via array),
    once a round however many paths contest it."""
    for L, iy, ix in sorted(cells):
        a = vhist if L == _VIA else hist[L]
        a[iy, ix] += step


def _heat(grid: Grid, hist: dict, vhist: np.ndarray, h: Hotspot, step: float) -> None:
    """Add `step` to the history of every layer and of the via array within h's radius."""
    r = h.radius
    ix0, iy0 = max(0, grid.ix(h.x - r) - 1), max(0, grid.iy(h.y - r) - 1)
    ix1, iy1 = min(grid.nx - 1, grid.ix(h.x + r) + 1), min(grid.ny - 1, grid.iy(h.y + r) + 1)
    if ix1 < ix0 or iy1 < iy0:
        return
    X = (grid.x0 + np.arange(ix0, ix1 + 1) * grid.pitch)[None, :]
    Y = (grid.y0 + np.arange(iy0, iy1 + 1) * grid.pitch)[:, None]
    inside = np.hypot(X - h.x, Y - h.y) <= r
    sl = (slice(iy0, iy1 + 1), slice(ix0, ix1 + 1))
    for a in hist.values():
        a[sl][inside] += step
    vhist[sl][inside] += step


# ---- reports: the hard copper in the way ----------------------------------------------------
def _dilate8(a: np.ndarray) -> np.ndarray:
    b = a.copy()
    b[1:, :] |= a[:-1, :]
    b[:-1, :] |= a[1:, :]
    b[:, 1:] |= b[:, :-1].copy()
    b[:, :-1] |= b[:, 1:].copy()
    return b


def _flood(seed: np.ndarray, free: np.ndarray) -> np.ndarray:
    """The cells of `free` 8-connected to `seed`'s free cells."""
    cur = seed & free
    while True:
        nxt = _dilate8(cur) & free
        if np.array_equal(nxt, cur):
            return cur
        cur = nxt


def _width(grid: Grid, c: Connection) -> float:
    w = dict(c.kwargs).get("width")
    return grid.rules.width(c.net) if w is None else w


def _walled_in(grid: Grid, c: Connection, group: str) -> list:
    """What walls a hard-blocked connection's terminals in: within its terminals' box
    (grown by WALL_MARGIN), the cells reachable from each side's terminals on any of its
    layers, ignoring soft copper; the hard-blocked cells bordering a side that is sealed
    off (reaches no edge of the box), or both sides' if neither is; and `Grid.blockers`
    there."""
    goal_terms = [t for t in c.goals if not isinstance(t, ViaSite)]
    boxes = [b for b in (_terminal_bbox(grid, t) for t in list(c.sources) + goal_terms)
             if b is not None]
    if not boxes:
        return []
    m = WALL_MARGIN
    box = (max(0, grid.ix(min(b[0] for b in boxes) - m)),
           max(0, grid.iy(min(b[1] for b in boxes) - m)),
           min(grid.nx - 1, grid.ix(max(b[2] for b in boxes) + m)),
           min(grid.ny - 1, grid.iy(max(b[3] for b in boxes) + m)))
    w = _width(grid, c)
    lay = sorted(LI[l] for l in c.layers)
    blk, _ = grid.masks(c.net, w, box, c.layers, None, soft=group)
    free = np.zeros_like(blk[lay[0]])
    for L in lay:
        free |= ~blk[L]
    sides = []
    for terms in (list(c.sources), goal_terms):
        if not terms:
            continue
        seed = np.zeros_like(free)
        for t in terms:
            for a in _terminal_mask(grid, t, box, lay, c.net).values():
                seed |= a
        reach = _flood(seed, free)
        if reach.any():
            ring = _dilate8(reach) & ~free
            sealed = not (reach[1, :].any() or reach[-2, :].any()
                          or reach[:, 1].any() or reach[:, -2].any())
        else:
            ring, sealed = seed, True                 # its own cells are walled
        sides.append((sealed, ring))
    rings = [r for s, r in sides if s] or [r for _, r in sides]
    edge = np.zeros_like(free)
    for r in rings:
        edge |= r
    return grid.blockers(_cells(grid, box, edge, blk, lay), c.net, w)


def _cells(grid, box, edge, blk, lay) -> list:
    """[(layer, x, y)] of the `edge` cells, on each layer where they are blocked."""
    ys, xs = np.nonzero(edge)
    out = []
    for iy, ix in zip(ys.tolist(), xs.tolist()):
        x, y = grid.x(ix + box[0]), grid.y(iy + box[1])
        out += [(LAYERS[L], x, y) for L in lay if blk[L][iy, ix]]
    return out


def _walling(grid: Grid, group: str, by_key: dict, paths: dict, contested: list) -> list:
    """The hard obstacles walling the contested cells: per contested connection, the
    hard-blocked cells within WALL_REACH of its contested cells that border a free one (on
    the same layer, or in the via array), named by `Grid.blockers`. Sorted, once each."""
    out = set()
    r = int(math.ceil(WALL_REACH / grid.pitch))
    for key, named in contested:
        c, p = by_key[key], paths[key]
        w = _width(grid, c)
        ixs = [grid.ix(x) for _, x, _ in named]
        iys = [grid.iy(y) for _, _, y in named]
        box = (max(0, min(ixs) - r - 2), max(0, min(iys) - r - 2),
               min(grid.nx - 1, max(ixs) + r + 2), min(grid.ny - 1, max(iys) + r + 2))
        has_via = any(lay == "via" for lay, _, _ in named)
        blk, vblk = grid.masks(c.net, w, box, c.layers, p.via if has_via else None,
                               soft=group)
        H, W = box[3] - box[1] + 1, box[2] - box[0] + 1
        seeds: dict = {}
        for (lay, _, _), ix, iy in zip(named, ixs, iys):
            a = seeds.setdefault(lay, np.zeros((H, W), dtype=bool))
            a[iy - box[1], ix - box[0]] = True
        cells = []
        for lay, seed in seeds.items():
            b = vblk if lay == "via" else blk[LI[lay]]
            near = seed
            for _ in range(r):
                near = _dilate8(near)
            edge = near & b & _dilate8(~b)
            ys, xs = np.nonzero(edge)
            cells += [(lay, grid.x(ix + box[0]), grid.y(iy + box[1]))
                      for iy, ix in zip(ys.tolist(), xs.tolist())]
        out.update(grid.blockers(cells, c.net, w))
    return sorted(out)
