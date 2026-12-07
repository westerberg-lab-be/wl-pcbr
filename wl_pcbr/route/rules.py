"""A board's routing rules, read at run time from its rule files.

    Rules.load(directory, name) -> Rules    reads directory/NAME.kicad_dru and NAME.kicad_pro

Every width and clearance the engine uses comes from here, and every one of them is read
from the board's `.kicad_dru` (its custom rules) and `.kicad_pro` (the net classes, their
patterns, and the board's design-rule floors). Nothing is copied by hand, so a rule changed
in those files changes the router. Pure Python: no numpy and no pcbnew, so KiCad's Python
can import it too.

Moved from wl-sync a49ee29 (hardware/gen/route/rules.py), where the rule files were fixed
to the breakout board's (hardware/breakout/breakout.kicad_dru and .kicad_pro). Here the
directory and the file stem are the caller's, and no rule of any board is named in this
module: a rule set's own rule IDs belong to its board (`Rules.nets_named_by(prefix)` is how
a board asks for the nets one of its rules names).

How the custom rules are read. The .kicad_dru is parsed as s-expressions, and each rule's
condition is compiled from KiCad's expression language into a Python predicate over two
item descriptions, A and B (`Item`). Only these forms are understood:
`||`, `&&`, `!`, parentheses, `X.NetName == 'n'`, `X.NetClass == 'c'`, `X.Type == 't'`,
`X.Pad_Type == 't'`, `X.Pad_Number == 'n'`, `A.Net != B.Net` (and `==`),
`X.memberOfFootprint('R')`, `X.existsOnLayer('L')` and `X.intersectsCourtyard('R')`.
Anything else makes `load` raise, so a new kind of rule cannot be silently ignored. So does
a constraint type the engine does not apply (only track_width, clearance and
physical_clearance are, the last only between a via and a pad: `MODELLED`), and a
constraint with anything but `(min ...)`.

KiCad's resolution is followed: for one constraint type, the last rule in the file whose
layer and condition match (with A and B either way round) wins; with none, the net
classes' value (the larger of the two for a clearance); and never below the board's floor
(`min_clearance`, `min_track_width`).

Board-level clearances that a .kicad_pro may leave at KiCad's defaults: copper to the board
edge 0.5 mm, copper to a hole 0.25 mm, hole to hole 0.25 mm. These are KiCad 10.0.5's
defaults for `min_copper_edge_clearance`, `min_hole_clearance` and `min_hole_to_hole`
(pcbnew reported exactly these on wl-sync's breakout, whose .kicad_pro sets none of them);
a value in the .kicad_pro replaces them. `board_io.extract()` records the board's own
values in the obstacle file, and `Grid.add_obstacles` refuses a file that disagrees.

The engine models four copper layers, F.Cu, In1.Cu, In2.Cu and B.Cu (`LAYERS`).
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

LAYERS = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
OUTER = frozenset({"F.Cu", "B.Cu"})
INNER = frozenset({"In1.Cu", "In2.Cu"})

# KiCad 10.0.5's defaults for the three board-level rules a .kicad_pro may not set (see
# the module docstring); a value in the .kicad_pro's design_settings.rules wins.
KICAD_DEFAULTS = {"min_copper_edge_clearance": 0.5, "min_hole_clearance": 0.25,
                  "min_hole_to_hole": 0.25, "min_clearance": 0.0, "min_track_width": 0.0}


class RulesError(ValueError):
    """A rule file holds something this reader does not understand."""


@dataclass(frozen=True)
class Item:
    """One side (A or B) of a rule's condition: a copper item as KiCad's DRC sees it.

    `courtyards` is the set of footprints whose courtyard the item intersects. The engine
    asks about tracks it has not drawn yet, so it passes none: a courtyard rule that relaxes
    a width is then not applied, and leaving it out can only make a track
    wider than it need be."""
    type: str = "Track"             # 'Track', 'Via' or 'Pad'
    net: str = ""
    netclass: str = "Default"
    footprint: str = ""             # a pad's footprint reference
    pad_type: str = ""              # 'SMD', 'Through-hole', 'NPTH, mechanical', ...
    pad_number: str = ""
    layers: frozenset = frozenset(LAYERS)
    courtyards: frozenset = frozenset()


# ---- s-expressions ------------------------------------------------------------------------
_TOKEN = re.compile(r'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+))')


def _sexpr(text: str):
    """Parse s-expressions (comments start with '#' at a line's start). Strings stay
    strings, wrapped in a 1-tuple so they can be told from bare atoms."""
    text = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    pos, stack, out = 0, [[]], None
    while True:
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            if text[pos:].strip():
                raise RulesError(f"cannot parse rule file at {text[pos:pos + 40]!r}")
            break
        pos = m.end()
        if m.group(1):
            stack.append([])
        elif m.group(2):
            done = stack.pop()
            stack[-1].append(done)
        elif m.group(3) is not None:
            stack[-1].append((m.group(3),))
        else:
            stack[-1].append(m.group(4))
    if len(stack) != 1:
        raise RulesError("unbalanced parentheses in rule file")
    out = stack[0]
    return out


def _mm(v: str) -> float:
    m = re.fullmatch(r"([-\d.]+)\s*(mm)?", v)
    if not m:
        raise RulesError(f"not a length in mm: {v!r}")
    return float(m.group(1))


# ---- KiCad's condition language, the subset the engine reads -------------------------------
_CTOK = re.compile(r"\s*(\|\||&&|!=|==|!|\(|\)|'[^']*'|[AB]\.[A-Za-z_]+)")


def _ctokens(s: str):
    pos, out = 0, []
    s = s.strip()
    while pos < len(s):
        m = _CTOK.match(s, pos)
        if not m:
            raise RulesError(f"condition not understood at {s[pos:pos + 40]!r}")
        out.append(m.group(1))
        pos = m.end()
    return out


_ATTR = {"NetName": "net", "NetClass": "netclass", "Type": "type", "Pad_Type": "pad_type",
         "Pad_Number": "pad_number"}


class _Cond:
    """A compiled condition: a predicate f(A, B) -> bool, plus the net-name literals it
    tests A against (for `Rules.nets_named_by`)."""

    def __init__(self, text: str):
        self.text = text
        self.a_names: set[str] = set()
        self.toks = _ctokens(text)
        self.i = 0
        self.f = self._or()
        if self.i != len(self.toks):
            raise RulesError(f"trailing tokens in condition {text!r}")
        self.conjuncts = self._top_conjuncts()
        del self.toks

    def _top_conjuncts(self) -> frozenset:
        """The atoms joined by `&&` at the top level, as strings ('A.Type == \'Via\''),
        which every match must satisfy; empty if the top level has an `||`."""
        depth, parts, cur = 0, [], []
        for t in self.toks:
            if t == "(":
                depth += 1
            elif t == ")":
                depth -= 1
            if depth == 0 and t == "||":
                return frozenset()
            if depth == 0 and t == "&&":
                parts.append(cur)
                cur = []
            else:
                cur.append(t)
        parts.append(cur)
        return frozenset(" ".join(p) for p in parts if len(p) == 3)

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self, want=None):
        t = self.peek()
        if t is None or (want is not None and t != want):
            raise RulesError(f"expected {want!r} in condition {self.text!r}, got {t!r}")
        self.i += 1
        return t

    def _or(self):
        parts = [self._and()]
        while self.peek() == "||":
            self.take()
            parts.append(self._and())
        if len(parts) == 1:
            return parts[0]
        # many `A.NetName == '...'` joined by || (a list of a hundred nets): one set lookup
        sets = [p for p in parts if isinstance(p, _NameIs)]
        if len(sets) == len(parts) and len({p.side for p in sets}) == 1:
            return _NameIs(sets[0].side, frozenset().union(*(p.names for p in sets)))
        return lambda a, b, ps=tuple(parts): any(p(a, b) for p in ps)

    def _and(self):
        parts = [self._not()]
        while self.peek() == "&&":
            self.take()
            parts.append(self._not())
        if len(parts) == 1:
            return parts[0]
        return lambda a, b, ps=tuple(parts): all(p(a, b) for p in ps)

    def _not(self):
        if self.peek() == "!":
            self.take()
            inner = self._not()
            return lambda a, b: not inner(a, b)
        if self.peek() == "(":
            self.take("(")
            f = self._or()
            self.take(")")
            return f
        return self._atom()

    def _atom(self):
        lhs = self.take()
        m = re.fullmatch(r"([AB])\.([A-Za-z_]+)", lhs or "")
        if not m:
            raise RulesError(f"condition not understood: {lhs!r} in {self.text!r}")
        side, attr = m.groups()
        get = (lambda a, b: a) if side == "A" else (lambda a, b: b)
        if self.peek() == "(":                                   # a function call
            self.take("(")
            arg = self.take()
            self.take(")")
            if not (arg.startswith("'") and arg.endswith("'")):
                raise RulesError(f"expected a quoted argument in {self.text!r}")
            arg = arg[1:-1]
            if attr == "memberOfFootprint":
                return lambda a, b: get(a, b).footprint == arg
            if attr == "existsOnLayer":
                return lambda a, b: arg in get(a, b).layers
            if attr == "intersectsCourtyard":
                return lambda a, b: arg in get(a, b).courtyards
            raise RulesError(f"function {attr} not understood in {self.text!r}")
        op = self.take()
        if op not in ("==", "!="):
            raise RulesError(f"operator {op!r} not understood in {self.text!r}")
        rhs = self.take()
        if attr == "Net":                                         # A.Net != B.Net
            if rhs not in ("A.Net", "B.Net"):
                raise RulesError(f"{lhs} compared with {rhs!r} in {self.text!r}")
            eq = lambda a, b: a.net == b.net                      # noqa: E731
            return eq if op == "==" else (lambda a, b: not eq(a, b))
        if attr not in _ATTR or not (rhs.startswith("'") and rhs.endswith("'")):
            raise RulesError(f"{lhs} {op} {rhs} not understood in {self.text!r}")
        lit = rhs[1:-1]
        if attr == "NetName" and op == "==":
            if side == "A":
                self.a_names.add(lit)
            return _NameIs(side, frozenset([lit]))
        key = _ATTR[attr]
        if op == "==":
            return lambda a, b: getattr(get(a, b), key) == lit
        return lambda a, b: getattr(get(a, b), key) != lit


class _NameIs:
    def __init__(self, side, names):
        self.side, self.names = side, names

    def __call__(self, a, b):
        return (a if self.side == "A" else b).net in self.names


@dataclass
class Rule:
    name: str
    layers: frozenset | None          # None: every layer
    cond: _Cond | None
    constraints: dict                 # constraint type -> min, in mm

    def matches(self, a: Item, b: Item, layer: str | None) -> bool:
        if self.layers is not None and layer is not None and layer not in self.layers:
            return False
        if self.cond is None:
            return True
        return self.cond.f(a, b) or self.cond.f(b, a)


def _layer_set(v) -> frozenset:
    name = v[0] if isinstance(v, tuple) else v
    if name == "outer":
        return OUTER
    if name == "inner":
        return INNER
    if name in LAYERS:
        return frozenset([name])
    raise RulesError(f"layer {name!r} not understood")


# The constraint types the engine applies (grid.py): a track's width, copper-to-copper
# clearance, and physical clearance between a via and a pad. Anything else is refused.
MODELLED = frozenset({"track_width", "clearance", "physical_clearance"})


def parse_dru(text: str) -> list[Rule]:
    rules = []
    for node in _sexpr(text):
        if not isinstance(node, list) or not node:
            raise RulesError(f"unexpected top-level form {node!r}")
        if node[0] == "version":
            continue
        if node[0] != "rule":
            raise RulesError(f"unexpected top-level form {node[0]!r}")
        name = node[1][0] if isinstance(node[1], tuple) else node[1]
        layers, cond, cons = None, None, {}
        for part in node[2:]:
            head = part[0]
            if head == "layer":
                layers = _layer_set(part[1])
            elif head == "condition":
                cond = _Cond(part[1][0])
            elif head == "constraint":
                ctype = part[1]
                if ctype not in MODELLED:
                    raise RulesError(
                        f"rule {name!r}: constraint {ctype!r} is not one the router applies "
                        f"({', '.join(sorted(MODELLED))}); teach rules.py and grid.py to apply "
                        f"it before adding it, or the router would route against defaults")
                vals = {p[0]: p[1] for p in part[2:] if isinstance(p, list)}
                extra = sorted(set(vals) - {"min"})
                if extra or len(vals) != len(part) - 2:
                    raise RulesError(f"rule {name!r}: constraint {ctype} has {extra or part[2:]}"
                                     f"; only (min ...) is understood")
                if "min" not in vals:
                    raise RulesError(f"rule {name!r}: constraint {ctype} has no min")
                cons[ctype] = _mm(vals["min"])
            else:
                raise RulesError(f"rule {name!r}: clause {head!r} not understood")
        if "physical_clearance" in cons:
            # The engine applies physical_clearance only between a via and a pad (a solder-
            # mask web, Rules.via_pad_web). Any other pair it would silently not enforce.
            c = cond.conjuncts if cond is not None else frozenset()
            pairs = ({"A.Type == 'Via'", "B.Type == 'Pad'"}, {"B.Type == 'Via'", "A.Type == 'Pad'"})
            if not any(p <= c for p in pairs):
                raise RulesError(
                    f"rule {name!r}: physical_clearance is applied only between a via and a "
                    f"pad (its condition must require A.Type == 'Via' && B.Type == 'Pad'); "
                    f"this rule's pair is not one the router enforces")
        rules.append(Rule(name, layers, cond, cons))
    return rules


def rules_digest(dru_text: str, net_settings: dict, board: dict, stem: str) -> str:
    """`Rules.sha256`: what the engine reads, not the files' bytes. The .kicad_dru's rules
    as parsed (comments and layout do not count), the .kicad_pro's net_settings, and the
    effective board-level rules after KiCad's defaults (all of KICAD_DEFAULTS' keys), each
    as canonical JSON. A route file records it as rules_sha256, and the driver refuses to
    replay one recorded under other rules.

    `stem` is the rule files' stem. Each part is labelled with its file's name, as wl-sync
    labelled them ("breakout.kicad_dru rules"), so that the same files give the same digest
    here as there and wl-sync's committed route files stay fresh when it switches."""
    digest = hashlib.sha256()
    for name, data in ((f"{stem}.kicad_dru rules", _sexpr(dru_text)),
                       (f"{stem}.kicad_pro net_settings", net_settings),
                       ("board rules", {k: float(board[k]) for k in sorted(KICAD_DEFAULTS)})):
        digest.update(name.encode() + b"\0" +
                      json.dumps(data, sort_keys=True, separators=(",", ":")).encode() + b"\0")
    return digest.hexdigest()


# ---- the rules --------------------------------------------------------------------------
@dataclass
class Rules:
    netclasses: dict                  # name -> {clearance, track_width, via_diameter, via_drill}
    patterns: list                    # [(netclass, pattern)] in file order
    rules: list                       # [Rule] in file order
    board: dict                       # min_copper_edge_clearance etc., mm
    # rules_digest(): the parsed .kicad_dru, net_settings and the effective board dict,
    # not the files' bytes (a comment, or a .kicad_pro setting that is no rule, does not
    # change it). A route file records it as rules_sha256.
    sha256: str
    source: Path | None = None
    _cache: dict = field(default_factory=dict, repr=False)

    @classmethod
    def load(cls, directory: Path, name: str) -> "Rules":
        """The rules in `directory`/`name`.kicad_dru and `name`.kicad_pro: the board's rule
        files, as kicad-cli reads them beside `name`.kicad_pcb."""
        directory = Path(directory)
        dru_p = directory / f"{name}.kicad_dru"
        pro_p = directory / f"{name}.kicad_pro"
        dru_b, pro_b = dru_p.read_bytes(), pro_p.read_bytes()
        pro = json.loads(pro_b)
        ns = pro["net_settings"]
        classes = {}
        for c in ns["classes"]:
            classes[c["name"]] = {k: float(c[k]) for k in
                                  ("clearance", "track_width", "via_diameter", "via_drill")}
        if "Default" not in classes:
            raise RulesError(f"{pro_p.name} has no Default net class")
        patterns = [(p["netclass"], p["pattern"]) for p in (ns.get("netclass_patterns") or [])]
        for nc, _ in patterns:
            if nc not in classes:
                raise RulesError(f"pattern names an unknown net class {nc!r}")
        if ns.get("netclass_assignments"):
            raise RulesError("explicit netclass_assignments are not read; use patterns")
        board = dict(KICAD_DEFAULTS)
        board.update({k: float(v) for k, v in
                      pro.get("board", {}).get("design_settings", {}).get("rules", {}).items()
                      if k in KICAD_DEFAULTS})
        dru_text = dru_b.decode()
        return cls(classes, patterns, parse_dru(dru_text), board,
                   rules_digest(dru_text, ns, board, name), directory)

    # -- net classes --------------------------------------------------------------------------
    def netclass(self, net: str) -> str:
        key = ("nc", net)
        if key not in self._cache:
            nc = "Default"
            for cls_, pat in self.patterns:
                if fnmatch.fnmatchcase(net, pat):
                    nc = cls_
                    break
            self._cache[key] = nc
        return self._cache[key]

    def item(self, net: str, type: str = "Track", **kw) -> Item:
        return Item(type=type, net=net, netclass=self.netclass(net) if net else "Default", **kw)

    def _last(self, ctype: str, a: Item, b: Item, layer: str | None):
        val = None
        for r in self.rules:
            if ctype in r.constraints and r.matches(a, b, layer):
                val = r.constraints[ctype]
        return val

    # -- widths ---------------------------------------------------------------------------------
    def width(self, net: str) -> float:
        """The width the router draws a track of `net` at: its net class's width, and never
        under a track_width rule's minimum or the board's floor."""
        key = ("w", net)
        if key not in self._cache:
            a = self.item(net)
            w = self.netclasses[self.netclass(net)]["track_width"]
            m = self._last("track_width", a, Item(type="Track"), None)
            self._cache[key] = max(w, m or 0.0, self.board["min_track_width"])
        return self._cache[key]

    # -- clearances ---------------------------------------------------------------------------
    def clearance(self, a: str, b: str, layer: str, a_item: Item | None = None,
                  b_item: Item | None = None) -> float:
        """Copper-to-copper clearance between net a's item and net b's on `layer`. The
        items default to tracks; the engine passes pads and vias as they are. Two items of
        one net (other than no net) need none."""
        if a == b and a:
            return 0.0
        ai = a_item or self.item(a)
        bi = b_item or self.item(b)
        key = ("c", ai, bi, layer)
        hit = self._cache.get(key)
        if hit is None:
            v = self._last("clearance", ai, bi, layer)
            if v is None:
                v = max(self.netclasses[ai.netclass]["clearance"],
                        self.netclasses[bi.netclass]["clearance"])
            hit = max(v, self.board["min_clearance"])
            self._cache[key] = hit
        return hit

    def via_pad_web(self, smd: bool, ref: str = "", num: str = "", net: str = "",
                    layers=("F.Cu",)) -> float:
        """The rules' physical clearance from a via's copper to a pad (any net, its own
        included), as a solder-mask web rule asks it; 0.0 where no rule asks one."""
        b = Item(type="Pad", net=net, netclass=self.netclass(net) if net else "Default",
                 footprint=ref, pad_number=str(num), pad_type="SMD" if smd else "Through-hole",
                 layers=frozenset(layers))
        key = ("pw", b)
        if key not in self._cache:
            vals = [self._last("physical_clearance", Item(type="Via"), b, l) for l in layers]
            self._cache[key] = max([v for v in vals if v is not None], default=0.0)
        return self._cache[key]

    # -- vias and board-level rules ---------------------------------------------------------
    @property
    def via(self) -> tuple[float, float]:
        """(diameter, drill) of every via: the engine draws one size, so every net class
        must agree on it."""
        sizes = {(c["via_diameter"], c["via_drill"]) for c in self.netclasses.values()}
        if len(sizes) != 1:
            raise RulesError(f"net classes disagree on the via: {sorted(sizes)}")
        return next(iter(sizes))

    @property
    def edge_clearance(self) -> float:
        return self.board["min_copper_edge_clearance"]

    @property
    def hole_clearance(self) -> float:
        return self.board["min_hole_clearance"]

    @property
    def hole_to_hole(self) -> float:
        return self.board["min_hole_to_hole"]

    def nets_named_by(self, prefix: str) -> frozenset:
        """The nets named on the A side (`A.NetName == '...'`) of the one clearance rule
        whose name starts with `prefix`. Refuses none or several such rules. (wl-sync's
        `Rules.panel_nets` was this with its board's prefix fixed in the library;
        docs/porting.md.)"""
        found = [r for r in self.rules if r.name.startswith(prefix) and "clearance" in
                 r.constraints and r.cond is not None and r.cond.a_names]
        if len(found) != 1:
            raise RulesError(f"expected one clearance rule named {prefix!r}... naming nets, "
                             f"found {len(found)}")
        return frozenset(found[0].cond.a_names)

    @property
    def max_width(self) -> float:
        """The widest track any rule or net class asks for."""
        vals = [c["track_width"] for c in self.netclasses.values()]
        vals += [r.constraints["track_width"] for r in self.rules if "track_width" in r.constraints]
        return max(vals)

    @property
    def max_clearance(self) -> float:
        vals = [c["clearance"] for c in self.netclasses.values()]
        vals += [r.constraints[k] for r in self.rules for k in ("clearance", "physical_clearance")
                 if k in r.constraints]
        return max(vals)
