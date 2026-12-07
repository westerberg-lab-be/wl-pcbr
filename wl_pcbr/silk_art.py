"""The lab's mark as silkscreen: a small, self-contained reader for the outlined lockups of
wl-style (01-logo/svg/outlined/), turned into KiCad board graphics.

Standard library only. It reads exactly what those files hold and refuses anything else:
`<circle>` (filled, or the one-color form's open circle, `fill="none"` with a stroke),
`<rect>` (the target square), and `<path>` elements whose `d` uses only absolute M, L, H, V,
Q and Z, under `transform="translate(a, b) scale(c, d)"` (the glyphs, converted from
Newsreader 700). Colour is ignored: silkscreen is one ink, which is why the one-color file
is the one to read (BRAND.md §1, "One-color").

Curves are flattened to straight segments whose chord stays within `tol` (in the art's own
units) of the true quadratic. A glyph's counters (the eye of an `e`, the bowls of a `g`) are
holes; a KiCad graphic polygon is one outline, so each hole is joined to the outline around
it by a zero-width cut ("fractured"), the form KiCad itself writes for filled shapes, and
the Gerber region it plots is the outline less its holes.

`to_board()` maps the art onto the board: scaled, placed, and mirrored in x when it is for
the back, so that it reads correctly from the back. Everything here is geometry; the
board's own generator decides where it goes and writes it with kicad_pcb.Board.silk_art().
The artwork is the caller's: `parse()` takes the SVG's text, and nothing here knows where
wl-style's files are (in wl-sync the breakout vendors its copy under hardware/breakout/art/).

Moved from wl-sync a49ee29 (hardware/gen/silk_art.py); unchanged but for this docstring.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

Pt = tuple[float, float]


@dataclass
class Art:
    """The parsed artwork, in its own units (the SVG's user space)."""
    width: float
    height: float
    disks: list[tuple[float, float, float]] = field(default_factory=list)          # cx, cy, r
    # cx, cy, r, stroke
    rings: list[tuple[float, float, float, float]] = field(default_factory=list)
    rects: list[tuple[float, float, float, float]] = field(default_factory=list)   # x, y, w, h
    glyphs: list[list[list[Pt]]] = field(default_factory=list)  # per path: its contours


class ArtError(ValueError):
    pass


_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_ATTR = re.compile(r'([a-zA-Z:-]+)="([^"]*)"')
_TRANSFORM = re.compile(rf"^\s*translate\(\s*({_NUM})\s*,?\s*({_NUM})\s*\)\s*"
                        rf"scale\(\s*({_NUM})\s*,?\s*({_NUM})\s*\)\s*$")


def _attrs(tag: str) -> dict[str, str]:
    return dict(_ATTR.findall(tag))


def _tokens(d: str):
    for m in re.finditer(rf"([A-Za-z])|({_NUM})", d):
        yield m.group(1) or float(m.group(2))


def _quad(p0: Pt, p1: Pt, p2: Pt, tol: float) -> list[Pt]:
    """The points after p0 on a quadratic Bezier, every chord within `tol` of the curve.
    With n equal parameter steps a chord's greatest distance from the curve is
    |p0 - 2 p1 + p2| / (4 n^2): the second derivative is 2 (p0 - 2 p1 + p2), constant, and
    over a step h the curve leaves its chord by B'' h^2 / 8."""
    ax, ay = p0[0] - 2 * p1[0] + p2[0], p0[1] - 2 * p1[1] + p2[1]
    n = max(1, math.ceil(math.sqrt(math.hypot(ax, ay) / (4 * tol))))
    out = []
    for i in range(1, n + 1):
        t = i / n
        u = 1 - t
        out.append((u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0],
                    u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1]))
    return out


def flatten_path(d: str, tol: float) -> list[list[Pt]]:
    """The closed contours of an SVG path `d`, in the path's own coordinates. Only absolute
    M, L, H, V, Q, Z (what the outlined lockups use); numbers after M or L repeat it."""
    toks = list(_tokens(d))
    contours, cur, i, cmd = [], [], 0, None
    pos = (0.0, 0.0)

    def num():
        nonlocal i
        v = toks[i]
        if not isinstance(v, float):
            raise ArtError(f"a number was expected at token {i}: {v!r}")
        i += 1
        return v

    while i < len(toks):
        if isinstance(toks[i], str):
            cmd = toks[i]
            i += 1
            if cmd not in "MLHVQZ":
                raise ArtError(f"path command {cmd!r} is not read here (absolute M L H V Q Z only)")
        elif cmd is None or cmd == "Z":
            raise ArtError(f"a number with no command, at token {i}")
        if cmd == "M":
            if cur:
                contours.append(cur)
            pos = (num(), num())
            cur = [pos]
            cmd = "L"           # numbers after an M are line-tos
        elif cmd == "L":
            pos = (num(), num())
            cur.append(pos)
        elif cmd == "H":
            pos = (num(), pos[1])
            cur.append(pos)
        elif cmd == "V":
            pos = (pos[0], num())
            cur.append(pos)
        elif cmd == "Q":
            c, e = (num(), num()), (num(), num())
            cur += _quad(pos, c, e, tol)
            pos = e
        elif cmd == "Z":
            if cur:
                contours.append(cur)
                pos = cur[0]
            cur = []
    if cur:
        contours.append(cur)
    out = []
    for c in contours:
        if len(c) > 1 and math.dist(c[0], c[-1]) < 1e-9:
            c = c[:-1]
        if len(c) >= 3:
            out.append(c)
    return out


def parse(svg: str, tol: float) -> Art:
    """Read an outlined lockup. `tol` is the flattening tolerance in the art's units."""
    m = re.search(r"<svg\b([^>]*)>", svg)
    vb = [float(v) for v in _attrs(m.group(1))["viewBox"].split()]
    if vb[0] or vb[1]:
        raise ArtError(f"viewBox {vb} does not start at 0 0")
    art = Art(width=vb[2], height=vb[3])
    shapes = r"<(circle|rect|path|g|use|ellipse|polygon|line|polyline)\b([^>]*)>"
    for tag, body in re.findall(shapes, svg):
        a = _attrs(body)
        if "transform" in a and tag != "path":
            raise ArtError(f"a transformed <{tag}> is not read here")
        if tag == "circle":
            cx, cy, r = float(a["cx"]), float(a["cy"]), float(a["r"])
            if a.get("fill", "").lower() == "none":
                art.rings.append((cx, cy, r, float(a["stroke-width"])))
            else:
                art.disks.append((cx, cy, r))
        elif tag == "rect":
            art.rects.append((float(a["x"]), float(a["y"]), float(a["width"]), float(a["height"])))
        elif tag == "path":
            t = _TRANSFORM.match(a.get("transform", "translate(0,0) scale(1,1)"))
            if not t:
                raise ArtError(f"path transform {a.get('transform')!r} is not translate()+scale()")
            tx, ty, sx, sy = (float(v) for v in t.groups())
            local_tol = tol / max(abs(sx), abs(sy))
            art.glyphs.append([[(tx + sx * x, ty + sy * y) for x, y in c]
                               for c in flatten_path(a["d"], local_tol)])
        else:
            raise ArtError(f"<{tag}> is not read here")
    return art


# ---- polygons ------------------------------------------------------------------------------
def area(c: list[Pt]) -> float:
    """Signed area (shoelace); the sign is the winding."""
    return sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(c, c[1:] + c[:1])) / 2


def inside(p: Pt, c: list[Pt]) -> bool:
    """Even-odd point in polygon."""
    x, y = p
    hit = False
    for (x0, y0), (x1, y1) in zip(c, c[1:] + c[:1]):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            hit = not hit
    return hit


def winding(p: Pt, contours: list[list[Pt]]) -> int:
    """The winding number of `contours` around `p` (a ray to +x, signed crossings)."""
    x, y = p
    w = 0
    for c in contours:
        for (x0, y0), (x1, y1) in zip(c, c[1:] + c[:1]):
            if (y0 <= y < y1) or (y1 <= y < y0):
                if x0 + (y - y0) * (x1 - x0) / (y1 - y0) > x:
                    w += 1 if y1 > y0 else -1
    return w


def _cross(ax: float, ay: float, bx: float, by: float) -> float:
    return ax * by - ay * bx


def nonzero_loops(contours: list[list[Pt]], eps: float = 1e-9) -> list[list[Pt]]:
    """The boundary of what SVG's default nonzero fill paints for `contours`, as simple
    closed loops: filled outlines with positive area(), counters with negative.

    Why this is needed: the glyphs come from an instance of a variable font, whose outlines
    overlap and cross themselves (the bar of an `e` is drawn across its bowl, the two
    strokes of a `w` cross, a `t`'s bar is a second contour over its stem). Nonzero fill
    paints the union; a polygon read as a plain outline would not. So the contours' edges
    are cut at every crossing, each piece is kept where the winding number is zero on one
    side and not on the other (turned so the paint is on its left), and the pieces are
    joined into loops, turning as far left as possible at a shared point. Two edges that
    run along one another are refused: no glyph of the lockup has them."""
    edges = [(a, b) for c in contours for a, b in zip(c, c[1:] + c[:1]) if a != b]
    cuts: list[list[tuple[float, Pt]]] = [[] for _ in edges]
    boxes = [(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
             for a, b in edges]
    for i, (a, b) in enumerate(edges):
        rx, ry = b[0] - a[0], b[1] - a[1]
        bi = boxes[i]
        for j in range(i + 1, len(edges)):
            bj = boxes[j]
            if bi[2] < bj[0] or bj[2] < bi[0] or bi[3] < bj[1] or bj[3] < bi[1]:
                continue
            c, d = edges[j]
            sx, sy = d[0] - c[0], d[1] - c[1]
            den = _cross(rx, ry, sx, sy)
            qx, qy = c[0] - a[0], c[1] - a[1]
            scale = math.hypot(rx, ry) * math.hypot(sx, sy)
            if abs(den) <= 1e-12 * scale:
                if abs(_cross(qx, qy, rx, ry)) <= 1e-12 * scale:      # collinear
                    rr = rx * rx + ry * ry
                    t0 = (qx * rx + qy * ry) / rr
                    t1 = ((d[0] - a[0]) * rx + (d[1] - a[1]) * ry) / rr
                    if min(max(t0, t1), 1) - max(min(t0, t1), 0) > eps:
                        raise ArtError("two edges run along one another; not read here")
                continue
            t, u = _cross(qx, qy, sx, sy) / den, _cross(qx, qy, rx, ry) / den
            if not (-eps <= t <= 1 + eps and -eps <= u <= 1 + eps):
                continue
            t_end, u_end = t <= eps or t >= 1 - eps, u <= eps or u >= 1 - eps
            if t_end and u_end:
                continue                       # they meet at a vertex of both
            if t_end:                          # a's or b's vertex lies on edge j
                cuts[j].append((u, a if t <= eps else b))
            elif u_end:
                cuts[i].append((t, c if u <= eps else d))
            else:
                p = (a[0] + t * rx, a[1] + t * ry)
                cuts[i].append((t, p))
                cuts[j].append((u, p))

    def key(p: Pt) -> tuple[float, float]:
        return (round(p[0], 7), round(p[1], 7))

    pieces = []
    for (a, b), cs in zip(edges, cuts):
        chain = [a] + [p for _t, p in sorted(cs)] + [b]
        for p, q in zip(chain, chain[1:]):
            if key(p) == key(q):
                continue
            mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
            dx, dy = q[0] - p[0], q[1] - p[1]
            n = math.hypot(dx, dy)
            off = min(1e-5, 0.1 * n)
            nx, ny = -dy / n * off, dx / n * off
            left = winding((mx + nx, my + ny), contours) != 0
            right = winding((mx - nx, my - ny), contours) != 0
            if left != right:
                pieces.append((p, q) if left else (q, p))

    starts: dict[tuple[float, float], list[int]] = {}
    for k, (p, _q) in enumerate(pieces):
        starts.setdefault(key(p), []).append(k)
    used = [False] * len(pieces)
    loops = []
    for k0 in range(len(pieces)):
        if used[k0]:
            continue
        loop, k = [], k0
        while True:
            used[k] = True
            p, q = pieces[k]
            loop.append(p)
            if key(q) == key(pieces[k0][0]):
                break
            din = (q[0] - p[0], q[1] - p[1])
            free = [m for m in starts.get(key(q), []) if not used[m]]
            if not free:
                raise ArtError("a boundary piece leads nowhere")

            def turn(m):
                o = (pieces[m][1][0] - pieces[m][0][0], pieces[m][1][1] - pieces[m][0][1])
                return math.atan2(_cross(*din, *o), din[0] * o[0] + din[1] * o[1])
            k = max(free, key=turn)
        if len(loop) >= 3:
            loops.append(loop)
    return loops


def fill_regions(contours: list[list[Pt]]) -> list[tuple[list[Pt], list[list[Pt]]]]:
    """(outline, counters) for one glyph, painted as SVG's nonzero fill paints it
    (nonzero_loops). Each counter goes to the smallest outline around it."""
    loops = nonzero_loops(contours)
    outs = sorted((c for c in loops if area(c) > 0), key=area)
    regions = {id(c): (c, []) for c in outs}
    for h in loops:
        if area(h) > 0:
            continue
        (p, q) = h[0], h[1]
        dx, dy = q[0] - p[0], q[1] - p[1]
        n = math.hypot(dx, dy)
        probe = ((p[0] + q[0]) / 2 - dy / n * 1e-5, (p[1] + q[1]) / 2 + dx / n * 1e-5)
        holder = next((o for o in outs if inside(probe, o)), None)
        if holder is None:
            raise ArtError("a counter with no outline around it")
        regions[id(holder)][1].append(h)
    return list(regions.values())


def fracture(outline: list[Pt], holes: list[list[Pt]]) -> list[Pt]:
    """One outline that encloses `outline` less `holes`: each hole is joined by a zero-width
    cut from its leftmost point straight left to the nearest edge of what has been built so
    far, holes taken left to right. The cut is a pair of coincident edges, so the filled
    region is unchanged."""
    poly = list(outline)
    for h in sorted(holes, key=lambda c: min(p[0] for p in c)):
        k = min(range(len(h)), key=lambda i: (h[i][0], h[i][1]))
        hx, hy = h[k]
        best = None
        for i, (a, b) in enumerate(zip(poly, poly[1:] + poly[:1])):
            if (a[1] > hy) == (b[1] > hy) or a[1] == b[1]:
                continue
            x = a[0] + (hy - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            if x <= hx and (best is None or x > best[0]):
                best = (x, i)
        if best is None:
            raise ArtError("no outline edge to the left of a hole")
        x, i = best
        bridge = (x, hy)
        ring = h[k:] + h[:k]                 # the hole, starting at its leftmost point
        # a counter runs opposite to its outline (nonzero_loops makes them so)
        poly = poly[:i + 1] + [bridge] + ring + [h[k], bridge] + poly[i + 1:]
    return poly


def regions(art: Art) -> list[list[Pt]]:
    """Every glyph as fractured outlines, in the art's units."""
    out = []
    for g in art.glyphs:
        for outline, holes in fill_regions(g):
            out.append(fracture(outline, holes))
    return out


def to_board(p: Pt, origin: Pt, scale: float, mirror: bool) -> Pt:
    """An art point on the board: `origin` is where the art's (0, 0) (its top-left, as
    viewed) lands. Mirrored for the back: viewed from the back, board x runs right to
    left, so art x is subtracted."""
    x, y = p
    return (origin[0] - scale * x if mirror else origin[0] + scale * x, origin[1] + scale * y)


def board_shapes(art: Art, origin: Pt, scale: float, mirror: bool) -> list[tuple]:
    """The art as board shapes, in mm: ("poly", points) for each glyph outline (counters
    cut in), ("disk", cx, cy, r), ("ring", cx, cy, r, stroke) for the one-color form's
    open circle (r to the stroke's centre line, as the SVG gives it), and ("rect", x0, y0,
    x1, y1). See to_board() for origin and mirror."""
    def at(p):
        return to_board(p, origin, scale, mirror)
    out: list[tuple] = []
    for cx, cy, r in art.disks:
        out.append(("disk", *at((cx, cy)), r * scale))
    for cx, cy, r, w in art.rings:
        out.append(("ring", *at((cx, cy)), r * scale, w * scale))
    for x, y, w, h in art.rects:
        (x0, y0), (x1, y1) = at((x, y)), at((x + w, y + h))
        out.append(("rect", min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
    for poly in regions(art):
        out.append(("poly", [at(p) for p in poly]))
    return out
