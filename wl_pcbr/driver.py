"""The routing driver: the routed board is a build, and copper comes only from route files.

    python -m wl_pcbr.driver --project pcbr.toml build [--through N]
    python -m wl_pcbr.driver --project pcbr.toml route N

Moved from wl-sync a49ee29 (hardware/gen/route_breakout.py), where it built the breakout
board, and cut loose from that board: every path, the placement generator, the judge's
check list and the names used in messages now come from a `Project` (below), read from a
small TOML file or built in Python by the board's own wrapper. What it does is wl-sync's,
step for step, with these differences (docs/v0-report.md has every one):

- Without `due_keys` (no judge named), a stage's DUE is recorded in its route file and in
  due.txt but not checked against any judge's keys; `route` says so. wl-sync always checked
  it against its judge's CLASSES, and refused an unknown entry before the search.
- No contract file is retired unless the project lists it in `retired`. wl-sync's driver
  removed its retired routes/routed.nets at every build; a project that still has one names
  it there.
- Messages name the project's `command` and file stem, not route_breakout.py and breakout.

`build` places the board (the project's `place` command, into BUILD/placed), replays every
route file ROUTES/stage-NN.json (through stage N, if given) onto it with no search, fills
the zones, and writes the committed board BOARD_DIR/NAME.kicad_pcb, ROUTES/built.json (the
stamp, below) and the stage contract a judge reads, each the union over the stages
replayed:

- ROUTES/complete.nets: the nets the stages complete, one per line. A stage module may
  declare COMPLETE (a list, or a function complete(nets) given the nets the stage touched);
  the default is the nets the stage routes with tracks or vias of its own (the default loop,
  route(ctx) or fixed()). A zone never completes a net.
- ROUTES/touched.nets: every net with copper of the stages, zones included.
- ROUTES/due.txt: the judge's check IDs, or check/clause keys (such as G-1/overlap), that
  must PASS from that stage on: each stage module's DUE.

The route file records its stage's `complete` and `due`; a route file whose record is not
its module's (when the module is there) is refused, as `fixed` is. The generator's
NAME.kicad_pro and NAME.kicad_dru are written beside the board if they differ from the
committed ones. `route N` searches stage N, whose plan is the module STAGES/sNN_<name>.py,
on top of the stages before N, and builds through N; its route file reaches ROUTES only
once that build has succeeded. Both print KiCad's unrouted-connection count over the
complete nets and over the whole board.

So a placement nudge costs a rebuild, not a hand re-route: change the generator, then
`build`. Copper comes only from the route files, and route files are generated: a hand fix
is written into its stage module's fixed(), which `route N` carries into the route file.
Nobody edits copper in pcbnew. Hence three refusals, each before anything is written:

- STALE PLACEMENT OR RULES. Each route file records the sha256 of the placed board it was
  routed on (the generator's bytes, uuids seeded) and Rules.sha256 (the parsed .kicad_dru,
  the .kicad_pro's net_settings and its board-level rules after KiCad's defaults). A file
  whose hashes differ from this build's is refused, by name: its copper would land on moved
  pads or against changed clearances. Re-route that stage.
- A HAND-EDITED ROUTE FILE. A route file whose `fixed` differs from its stage module's
  fixed() is refused (when the module is there; a module that is there and does not import
  is refused itself): the fix belongs in the module. And a route file that is not the one
  the board was last built from (built.json's digest of it, for a file of the same name) is
  refused: route files are written by `route N`, which builds at once, so a route file that
  changed since the last build was edited by hand. (A file the stamp has never listed has
  nothing to be compared with; `build --through N` keeps the digests of the files after N
  that the previous stamp held.)
- HAND EDITS ON THE BOARD. The committed board must be what the driver last wrote:
  built.json holds digests of its tracks, vias, pours (fills aside), copper drawings and
  text, footprints and everything else, taken from the file's own top-level blocks, and the
  board is compared with it. Anything else (a track drawn in pcbnew, a moved footprint, a
  filled rectangle on B.Cu) is a hand edit that a rebuild would silently discard, and is
  refused. A board with no stamp is accepted only if its copper equals the route files'
  through some stage.

A stage module defines STAGE (int), NAME (str), nets(board_nets) -> [net], zones() ->
[zone dict], layers(net) -> (layer, ...), order(nets) -> [net] and fixed() -> [{"track": ...}
| {"via": ...}] (the stage interface), and may define COMPLETE and DUE (above). The driver
lays `fixed` first, adds the zones, then routes each net in `order`: pad by pad, nearest
unjoined pad first, from the pads and copper already joined, starting from the net's fixed
copper if it has some. A module may instead define route(ctx) to route its nets itself
(ctx: grid, result, nets, obstacles, rules, route_net, failed, earlier_nets, earlier: the
earlier stages' RouteResults, for a stage that searches on a grid of its own, and placed:
the placed board the obstacles were extracted from). The result is pruned of dangling
copper, with every earlier stage's copper and the extracted board's as `existing`.

It runs under a Python with numpy (the engine's search); pcbnew work runs in KiCad's own
Python (route/board_io.py, in a subprocess: wl_pcbr.kicad). The build directory should be
git-ignored.

THE PROJECT FILE (TOML; every path relative to the file's own directory):

    [project]
    name = "juicer"                     # the board's stem: NAME.kicad_pcb, .kicad_pro, .kicad_dru
    board_dir = "hardware/board"        # the committed board and its rule files
    routes = "hardware/board/routes"    # the route files, the stamp and the stage contract
    stages = "hardware/gen/stages"      # the stage modules, sNN_<name>.py
    build = "build/route"               # scratch: the placed board, obstacles, partial results
    place = ["{python}", "hardware/gen/gen_pcb.py", "--out", "{out}"]
    command = "python -m wl_pcbr.driver --project pcbr.toml"   # how messages say to re-run
    due_keys = "module.path:function"   # optional: () -> the judge's check IDs and keys
    stamp_schema = "wl-sync-route-built"  # optional: built.json's schema name (the default)
    retired = []                        # optional: files under ROUTES a build removes

`place` is run with the project's directory as the working directory; "{python}" is the
running Python and "{out}" the directory the placed board must be written into, as
NAME.kicad_pcb beside the NAME.kicad_pro and NAME.kicad_dru the rules are read from.
`due_keys` names the judge's list of check IDs and check/clause keys; a stage's DUE entry
outside it is refused before the search. With none, DUE is not checked, and `route` says so.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from . import kicad as _kicad
from .route.rules import Rules
from .route.stage import RouteResult, norm_track, norm_via, norm_zone, prune_dangling

STAGE_FILE = re.compile(r"stage-(\d\d)\.json")
CONTRACT_FILES = ("complete.nets", "touched.nets", "due.txt")


class Refused(Exception):
    """The driver will not build: the message says why and what to do."""


def say(*a):
    print(*a, flush=True)


# ---- the project ------------------------------------------------------------------------------
@dataclass
class Project:
    """One board's paths and hooks. wl-sync's driver held these as module constants
    (ROOT, BREAKOUT, BOARD, ROUTES, STAGES, BUILD, GENERATOR); here they are the caller's."""
    root: Path                       # messages give paths relative to it; `place` runs here
    name: str                        # NAME.kicad_pcb, NAME.kicad_pro, NAME.kicad_dru
    board_dir: Path
    routes: Path
    stages: Path
    build: Path
    place: list                      # argv; "{python}" and "{out}" are filled in
    command: str = "python -m wl_pcbr.driver"
    due_keys: Callable[[], set] | None = None
    stamp_schema: str = "wl-sync-route-built"
    retired: tuple = ()

    def __post_init__(self):
        # a Project built in Python may give relative paths: the root is taken from the
        # working directory, every other path from the root, as Project.load() does
        self.root = Path(self.root).resolve()
        for f in ("board_dir", "routes", "stages", "build"):
            v = Path(getattr(self, f))
            setattr(self, f, v if v.is_absolute() else self.root / v)
        self.place = list(self.place)
        self.retired = tuple(self.retired)

    @property
    def board(self) -> Path:
        return self.board_dir / f"{self.name}.kicad_pcb"

    @property
    def placed(self) -> Path:
        return self.build / "placed"

    @property
    def stamp(self) -> Path:
        return self.routes / "built.json"

    @property
    def project_files(self) -> tuple:
        return (f"{self.name}.kicad_pro", f"{self.name}.kicad_dru")

    def rel(self, p: Path) -> Path:
        try:
            return Path(p).resolve().relative_to(Path(self.root).resolve())
        except ValueError:
            return Path(p)

    @classmethod
    def load(cls, path: Path) -> "Project":
        """A project from its TOML file (the module docstring's PROJECT FILE)."""
        import tomllib
        path = Path(path).resolve()
        d = tomllib.loads(path.read_text())["project"]
        root = path.parent
        due = d.get("due_keys")
        hook = None
        if due:
            mod, _, fn = due.partition(":")

            def hook(mod=mod, fn=fn, root=root):
                return set(getattr(_import_from(root, mod), fn)())
        return cls(root=root, name=d["name"], board_dir=root / d["board_dir"],
                   routes=root / d["routes"], stages=root / d["stages"],
                   build=root / d.get("build", "build/route"), place=list(d["place"]),
                   command=d.get("command", f"python -m wl_pcbr.driver --project {path.name}"),
                   due_keys=hook, stamp_schema=d.get("stamp_schema", "wl-sync-route-built"),
                   retired=tuple(d.get("retired", ())))


def _import_from(root: Path, mod: str):
    """Import `mod` (dotted) with `root` first on sys.path for this import only: the
    project's directory does not stay on the path, so it cannot shadow later imports."""
    entry = str(root)
    sys.path.insert(0, entry)
    try:
        return importlib.import_module(mod)
    finally:
        try:
            sys.path.remove(entry)
        except ValueError:
            pass


# ---- the pieces -----------------------------------------------------------------------------
def kicad(proj: Project, *args: str) -> str:
    """board_io's command line in KiCad's Python; its stdout."""
    p = _kicad.run_module("wl_pcbr.route.board_io", *args, cwd=proj.root)
    if p.returncode == 3:           # board_io's BoardError: a board the engine cannot model
        msg = [l for l in p.stderr.splitlines() if l.startswith("BoardError: ")]
        raise Refused((msg[-1][len("BoardError: "):] if msg else p.stderr[-2000:]))
    if p.returncode != 0:
        err = "\n".join(l for l in p.stderr.splitlines()
                        if "Debug" not in l and "assert" not in l)
        raise SystemExit(f"board_io {args[0]} failed:\n{err[-4000:]}")
    return p.stdout


def place(proj: Project) -> tuple[str, str]:
    """Run the generator into BUILD/placed. Returns (placement_sha256, rules_sha256)."""
    proj.placed.mkdir(parents=True, exist_ok=True)
    argv = [str(a).replace("{python}", sys.executable).replace("{out}", str(proj.placed))
            for a in proj.place]
    p = subprocess.run(argv, cwd=proj.root, capture_output=True, text=True)
    if p.returncode != 0:
        raise Refused(f"the generator failed:\n{p.stdout[-4000:]}{p.stderr[-4000:]}")
    placed = proj.placed / proj.board.name
    return (hashlib.sha256(placed.read_bytes()).hexdigest(),
            Rules.load(proj.placed, proj.name).sha256)


def route_files(proj: Project) -> dict[int, Path]:
    """The committed route files, by stage."""
    out = {}
    for f in sorted(proj.routes.glob("stage-*.json")) if proj.routes.exists() else []:
        m = STAGE_FILE.fullmatch(f.name)
        if not m:
            raise Refused(f"{proj.rel(f)}: not named stage-NN.json")
        n = int(m.group(1))
        d = json.loads(f.read_text())
        if d.get("stage") != n:
            raise Refused(f"{proj.rel(f)} holds stage {d.get('stage')}, not {n}")
        out[n] = f
    return out


def module_of(proj: Project, n: int):
    """Stage n's module, or None if there is none (a route file of a stage no module plans,
    such as a test's). A module that is there but does not import, or does not meet the stage
    interface, is refused: it would switch off the checks of its route file's `fixed` and
    contract, and stage modules import each other, so one broken module can switch them off
    for several stages."""
    found = sorted(proj.stages.glob(f"s{n:02d}_*.py")) if proj.stages.exists() else []
    if not found:
        return None
    try:
        return stage_module(proj, n)
    except Refused:
        raise
    except Exception as e:                                   # noqa: BLE001
        raise Refused(f"stage {n}'s module {found[0].name} does not import ({type(e).__name__}: "
                      f"{e}); its route file's `fixed` and contract cannot be checked against "
                      f"it. Fix the module, then build.") from e


def module_fixed(proj: Project, n: int):
    """Stage n's module's fixed(), as a route file holds it, or None if there is no module."""
    mod = module_of(proj, n)
    if mod is None:
        return None
    return RouteResult(fixed=_norm_fixed(mod.fixed())).as_dict()["fixed"]


def declared_complete(mod, touched) -> list | None:
    """A stage module's COMPLETE, resolved: a list, or complete(nets) called with the nets
    the stage touched; None when the module declares none (the default applies)."""
    c = getattr(mod, "COMPLETE", None)
    if c is None:
        return None
    return sorted(set(c(sorted(touched)) if callable(c) else c))


def bad_due(proj: Project, due) -> list[str] | None:
    """DUE entries that are neither a judge check ID nor a check/clause key, from the
    project's judge (`due_keys`); None when the project names no judge."""
    if proj.due_keys is None:
        return None
    keys = set(proj.due_keys())
    return sorted(d for d in set(due) if d not in keys)


def module_contract(proj: Project, n: int, r: RouteResult):
    """(due, complete) as stage n's module gives them for its route file `r`, or None if
    there is no module."""
    mod = module_of(proj, n)
    if mod is None:
        return None
    c = declared_complete(mod, r.nets)
    return (sorted(set(getattr(mod, "DUE", []))),
            sorted(r.track_nets()) if c is None else c)


def _norm_fixed(fixed) -> list:
    return [{"track": norm_track(f["track"])} if "track" in f else {"via": norm_via(f["via"])}
            for f in fixed]


def check_fresh(proj: Project, files: dict[int, Path], placement: str, rules: str,
                check_fixed: bool = True) -> list[RouteResult]:
    """Refuse a route file recorded against another placement or other rules, or whose
    `fixed` is not its stage module's fixed()."""
    out = []
    for n in sorted(files):
        f = files[n]
        r = RouteResult.from_json(f.read_text())
        rel = proj.rel(f)
        if r.placement_sha256 != placement:
            raise Refused(
                f"stale placement: {rel} was routed on placement {r.placement_sha256[:12]}, "
                f"and the generator now places {placement[:12]}. Its copper would land on "
                f"moved pads. Re-route it: {proj.command} route {n}")
        if r.rules_sha256 != rules:
            raise Refused(
                f"stale rules: {rel} was routed under rules {r.rules_sha256[:12]}, and "
                f"{proj.name}.kicad_dru / net_settings are now {rules[:12]}. Re-route it: "
                f"{proj.command} route {n}")
        want = module_fixed(proj, n) if check_fixed else None
        if want is not None and r.as_dict()["fixed"] != want:
            raise Refused(
                f"{rel}'s `fixed` is not what stage {n}'s module's fixed() gives. Route "
                f"files are generated and never edited by hand: put the fix in the "
                f"module's fixed(), then {proj.command} route {n}")
        contract = module_contract(proj, n, r) if check_fixed else None
        if contract is not None:
            due, complete = contract
            got = (sorted(set(r.due)), r.complete_nets())
            if got != (due, complete):
                what = [k for k, a, b in (("DUE", got[0], due), ("COMPLETE", got[1], complete))
                        if a != b]
                raise Refused(
                    f"{rel}'s {' and '.join(what)} is not what stage {n}'s module now "
                    f"declares (route file: due {got[0]}, complete {got[1]}; module: due "
                    f"{due}, complete {complete}). The route file records the stage's "
                    f"contract; route it again: {proj.command} route {n}")
        out.append(r)
    return out


def _copper_key(cu: dict) -> dict:
    """A copper set as sorted, comparable lists: tracks split into segments."""
    segs = []
    for t in cu["tracks"]:
        t = norm_track(t)
        for a, b in zip(t["pts"], t["pts"][1:]):
            segs.append(json.dumps([t["net"], t["layer"], t["width"], a, b]))
    vias = [json.dumps(norm_via(v), sort_keys=True) for v in cu["vias"]]
    zones = []
    for z in cu["zones"]:
        z = norm_zone(z)
        zones.append(json.dumps([z["net"], z["layer"], z["name"], z["outline"], z["priority"],
                                 z["connect"], z["min_width"]]
                                + ([z["holes"]] if z.get("holes") else [])))
    return {"tracks": sorted(segs), "vias": sorted(vias), "zones": sorted(zones)}


def _copper_of(r: RouteResult) -> dict:
    return {"tracks": r.tracks + [f["track"] for f in r.fixed if "track" in f],
            "vias": r.vias + [f["via"] for f in r.fixed if "via" in f], "zones": r.zones}


# ---- the stamp: what the driver last wrote ----------------------------------------------------
_COPPER = re.compile(r'\(layers? [^()]*"(F|B|In\d+)\.Cu"')
REPLAYABLE = {"segment": "tracks", "via": "vias", "zone": "zones"}


def _top_blocks(text: str) -> list[str]:
    """The top-level children of a (kicad_pcb ...) file, quote-aware."""
    out, depth, start, i, inq, n = [], 0, 0, 0, False, len(text)
    while i < n:
        c = text[i]
        if inq:
            if c == "\\":
                i += 1
            elif c == '"':
                inq = False
        elif c == '"':
            inq = True
        elif c == "(":
            depth += 1
            if depth == 2:
                start = i
        elif c == ")":
            if depth == 2:
                out.append(text[start:i + 1])
            depth -= 1
        i += 1
    return out


def _strip_fills(block: str) -> str:
    """A zone without its (filled_polygon ...) children: a refill is no hand edit."""
    out, k = [], 0
    while True:
        j = block.find("(filled_polygon", k)
        if j < 0:
            out.append(block[k:])
            return "".join(out)
        out.append(block[k:j])
        depth, m = 0, j
        while True:
            if block[m] == "(":
                depth += 1
            elif block[m] == ")":
                depth -= 1
                if depth == 0:
                    break
            m += 1
        k = m + 1


def board_digests(text: str) -> tuple[dict, dict, list[str]]:
    """Digests of a board file's top-level blocks by kind: tracks (segments and arcs), vias,
    zones (fills aside), copper drawings (any other item on a copper layer: shapes, text,
    dimensions), footprints, other. Returns (digests, counts, the copper items the driver
    cannot replay, as kind and layer)."""
    groups = {k: [] for k in ("tracks", "vias", "zones", "copper drawings", "footprints",
                              "other")}
    odd = []
    for b in _top_blocks(text):
        kind = re.match(r"\(([A-Za-z_]+)", b).group(1)
        if kind == "footprint":
            groups["footprints"].append(b)
        elif kind in REPLAYABLE:
            groups[REPLAYABLE[kind]].append(_strip_fills(b) if kind == "zone" else b)
        elif kind == "arc":
            groups["tracks"].append(b)
            odd.append("an arc track")
        elif _COPPER.search(b) and kind not in ("version", "generator", "generator_version",
                                                 "general", "paper", "layers", "setup",
                                                 "net", "embedded_fonts"):
            groups["copper drawings"].append(b)
            layer = _COPPER.search(b).group(0).split('"')[1]
            odd.append(f"a {kind} on {layer}")
        else:
            groups["other"].append(b)
    dig = {k: hashlib.sha256("\0".join(sorted(v)).encode()).hexdigest()
           for k, v in groups.items()}
    return dig, {k: len(v) for k, v in groups.items()}, odd


def write_stamp(proj: Project, board: Path, files: dict[int, Path], through: int) -> None:
    """The stamp of the board just built from `files`. A route file the build did not use
    (after stage `through`, as `build --through N` leaves them) keeps its digest from the
    previous stamp, which check_route_files() held it to before this build: so a hand edit to
    it is still refused by the next build, not stamped by it."""
    dig, counts, _ = board_digests(board.read_text())
    old = (json.loads(proj.stamp.read_text()).get("route_files", {})
           if proj.stamp.exists() else {})
    used = {files[n].name: _sha(files[n]) for n in sorted(files)}
    kept = {name: d for name, d in old.items()
            if name not in used and (proj.routes / name).exists()}
    proj.stamp.write_text(json.dumps({
        "schema": proj.stamp_schema, "version": 1, "board": board.name,
        "through": through, "route_files": kept | used,
        "digests": dig, "counts": counts}, indent=1, sort_keys=True) + "\n")


def _sha(f: Path) -> str:
    return hashlib.sha256(f.read_bytes()).hexdigest()


def check_route_files(proj: Project, files: dict[int, Path], skip=()) -> None:
    """Refuse a route file that is not the one the board was last built from (built.json's
    digest of the file of that name): route files are generated, and `route N` builds at
    once, so a route file that differs from its stamped digest was edited by hand (its tracks
    or vias, which nothing else holds to the module). Stages in `skip` (the one `route N` is
    replacing) and files the stamp does not list are not compared (write_stamp() keeps the
    digests of files a `build --through N` did not use)."""
    if not proj.stamp.exists():
        return
    stamped = json.loads(proj.stamp.read_text()).get("route_files", {})
    for n in sorted(files):
        f = files[n]
        if n in skip or f.name not in stamped or _sha(f) == stamped[f.name]:
            continue
        raise Refused(
            f"hand-edited route file: {proj.rel(f)} is not the file the board was last "
            f"built from ({proj.rel(proj.stamp)} holds its sha256 {stamped[f.name][:12]}, "
            f"the file is now {_sha(f)[:12]}). Route files are generated and never edited by "
            f"hand: put the fix in stage {n}'s module, then {proj.command} route {n}; or "
            f"restore the file with git.")


def check_committed(proj: Project, files: dict[int, Path], skip=()) -> None:
    """Refuse a route file edited since the last build (check_route_files; stages in `skip`
    aside) and a committed board that is not what the driver last wrote (built.json); with
    no stamp, one whose copper no prefix of the route files holds."""
    check_route_files(proj, files, skip)
    if not proj.board.exists():
        return
    dig, counts, odd = board_digests(proj.board.read_text())
    if proj.stamp.exists():
        stamp = json.loads(proj.stamp.read_text())
        changed = [k for k in dig if stamp["digests"].get(k) != dig[k]]
        if not changed:
            say(f"committed board: as the driver last wrote it (through stage "
                f"{stamp['through']}); no hand edits")
            return
        delta = ", ".join(f"{k} ({stamp['counts'].get(k)} -> {counts[k]})" for k in changed)
        why = (f" It holds copper the driver cannot replay: {', '.join(sorted(set(odd)))}."
               if odd else "")
        raise Refused(
            f"hand edits: {proj.rel(proj.board)} is not what the driver last wrote "
            f"({proj.rel(proj.stamp)}); these differ: {delta}.{why} A rebuild would "
            f"discard them. Put a copper fix in its stage module's fixed() and route that "
            f"stage; move a part in the generator; or restore the board with git. "
            f"Then rebuild.")
    if odd:
        raise Refused(f"{proj.rel(proj.board)} holds copper the driver cannot replay: "
                      f"{', '.join(sorted(set(odd)))}")
    got = proj.build / "committed-copper.json"
    got.parent.mkdir(parents=True, exist_ok=True)
    kicad(proj, "copper", str(proj.board), str(got))
    have = _copper_key(json.loads(got.read_text()))
    acc = {"tracks": [], "vias": [], "zones": []}
    cands = [(0, _copper_key(acc))]
    for n in sorted(files):
        cu = _copper_of(RouteResult.from_json(files[n].read_text()))
        for k in acc:
            acc[k] = acc[k] + cu[k]
        cands.append((n, _copper_key(acc)))
    for n, want in cands:
        if want == have:
            say(f"committed board: no stamp; its copper is the route files' through stage {n}")
            return
    n, want = min(cands, key=lambda c: sum(len(set(c[1][k]) ^ set(have[k])) for k in have))
    extra = {k: len(set(have[k]) - set(want[k])) for k in have}
    missing = {k: len(set(want[k]) - set(have[k])) for k in have}
    raise Refused(
        f"unreplayed copper: {proj.rel(proj.board)} has no stamp ({proj.stamp.name}), and its "
        f"copper is not the route files' through any stage (nearest: through {n}; on the "
        f"board only {extra}; in the route files only {missing}). Restore the board with "
        f"git, or rebuild from a clean board.")


def contract_of(results: list[RouteResult]) -> dict[str, list[str]]:
    """The stage contract of the stages replayed: complete, touched and due, each the union
    over the stages."""
    return {"complete": sorted({n for r in results for n in r.complete_nets()}),
            "touched": sorted({n for r in results for n in r.copper_nets()}),
            "due": sorted({d for r in results for d in r.due})}


def _lines(xs) -> str:
    return "".join(x + "\n" for x in xs)


def write_outputs(proj: Project, built: Path, contract: dict, files: dict[int, Path],
                  through: int) -> None:
    proj.routes.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(built, proj.board)
    for name, key in zip(CONTRACT_FILES, ("complete", "touched", "due")):
        (proj.routes / name).write_text(_lines(contract[key]))
    for name in proj.retired:
        f = proj.routes / name
        if f.exists():
            f.unlink()
            say(f"removed {proj.rel(f)} (retired)")
    write_stamp(proj, proj.board, files, through)
    for name in proj.project_files:
        src, dst = proj.placed / name, proj.board_dir / name
        if not dst.exists() or src.read_bytes() != dst.read_bytes():
            shutil.copyfile(src, dst)
            say(f"wrote {proj.rel(dst)} (the generator's changed)")


def replay(proj: Project, files: dict[int, Path], placement: str, rules: str,
           through: int | None, promote: tuple[Path, Path] | None = None) -> int:
    """Replay the route files through `through` onto the placed board and write the
    outputs, after the refusals. `promote` (a new route file's build path, and its place in
    ROUTES) is moved into ROUTES only once the apply has succeeded."""
    use = {n: f for n, f in files.items() if through is None or n <= through}
    results = check_fresh(proj, use, placement, rules)
    # the stage `route N` has just searched is new, not edited
    check_committed(proj, files, skip={n for n, f in files.items()
                                       if promote is not None and f == promote[0]})
    contract = contract_of(results)
    nets_file = proj.build / "complete.nets"
    nets_file.write_text(_lines(contract["complete"]))
    built = proj.build / "out" / proj.board.name
    t = time.time()
    got = json.loads(kicad(proj, "apply", str(proj.placed / proj.board.name), str(built),
                           str(nets_file), *[str(use[n]) for n in sorted(use)]
                           ).strip().splitlines()[-1])
    if promote is not None:
        os.replace(*promote)
        use = {n: (promote[1] if f == promote[0] else f) for n, f in use.items()}
        say(f"wrote {proj.rel(promote[1])}")
    write_outputs(proj, built, contract, use, max(use, default=0))
    stages = ", ".join(use[n].name for n in sorted(use)) or "none"
    say(f"replayed {len(use)} route file(s) ({stages}) in {time.time() - t:.0f} s; "
        f"wrote {proj.rel(proj.board)}, complete.nets "
        f"({len(contract['complete'])} nets), touched.nets "
        f"({len(contract['touched'])} nets) and due.txt ({len(contract['due'])} entries)")
    say(f"connectivity: complete nets {got['routed']} unconnected over {got['nets']} nets; "
        f"whole board {got['board']} unconnected")
    return 0


# ---- build ----------------------------------------------------------------------------------
def build(proj: Project, through: int | None) -> int:
    placement, rules = place(proj)
    say(f"placed: {proj.rel(proj.placed)}/{proj.board.name} sha256 {placement[:12]}; "
        f"rules {rules[:12]}")
    return replay(proj, route_files(proj), placement, rules, through)


# ---- route ----------------------------------------------------------------------------------
def stage_module(proj: Project, n: int):
    found = sorted(proj.stages.glob(f"s{n:02d}_*.py")) if proj.stages.exists() else []
    if len(found) != 1:
        raise Refused(f"stage {n}: expected one module {proj.rel(proj.stages)}/"
                      f"s{n:02d}_<name>.py, found {[f.name for f in found]}")
    spec = importlib.util.spec_from_file_location(f"wl_route_stage_{n:02d}", found[0])
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if getattr(mod, "STAGE", None) != n:
        raise Refused(f"{found[0].name}: STAGE is {getattr(mod, 'STAGE', None)}, not {n}")
    for name in ("NAME", "nets", "zones", "layers", "order", "fixed"):
        if not hasattr(mod, name):
            raise Refused(f"{found[0].name}: no {name} (the stage interface)")
    return mod


def route_net(grid, result: RouteResult, net: str, layers: tuple, earlier=frozenset(),
              **kw) -> list[str]:
    """Join `net`'s pads on `layers`: the nearest unjoined pad each time, from the pads and
    copper joined so far. A net with fixed copper of this stage starts from that copper
    (every pad is then a goal); otherwise from its first pad by name. Returns the pads it
    failed to reach. Refuses a net in `earlier` (copper from an earlier stage), which this
    simple loop cannot tell joined from not."""
    from .route.search import Copper, route_connection
    if net in earlier:
        raise Refused(f"net {net} has copper from an earlier stage; the default loop joins "
                      f"only nets new to this stage (define route(ctx) in the stage module)")
    pads = sorted((p for p in grid.pads if p.net == net),
                  key=lambda p: (p.ref, len(p.num), p.num))

    def laid():
        return [i for i in grid.copper_objs(net) if grid.objs[i].kind != "pad"]
    anchors = []                    # where this stage's fixed copper of the net lies
    for f in result.fixed:
        if "track" in f and f["track"]["net"] == net:
            anchors += [tuple(q) for q in f["track"]["pts"]]
        if "via" in f and f["via"]["net"] == net:
            anchors.append(tuple(f["via"]["at"]))
    if len(pads) < 2 and not anchors:
        return []
    if anchors:
        joined, left = [], list(pads)
    else:
        joined, left = [pads[0]], pads[1:]
    failed = []
    while left:
        left.sort(key=lambda p: (min(math.dist(p.at, q) for q in
                                     [j.at for j in joined] + anchors), p.ref,
                                 len(p.num), p.num))
        goal = left.pop(0)
        sources = list(joined) + ([Copper(net, layers=tuple(layers))]
                                  if laid() else [])
        path = route_connection(grid, net, sources, [goal], tuple(layers), **kw)
        if path is None:
            failed.append(goal.key)
            continue
        result.add_path(path)
        grid.add_copper(result, origin=f"stage-{result.stage:02d}")
        joined.append(goal)
    return failed


def search(proj: Project, n: int, mod, placement: str, rules: Rules,
           earlier: list[RouteResult]):
    from .route.grid import Grid
    obs_path = proj.build / "obstacles.json"
    kicad(proj, "extract", str(proj.placed / proj.board.name), str(obs_path))
    obs = json.loads(obs_path.read_text())
    if obs["placement_sha256"] != placement:
        raise Refused("the extracted board is not the placed board")
    outer = obs["outline"]["outer"]
    window = (min(q[0] for q in outer), min(q[1] for q in outer),
              max(q[0] for q in outer), max(q[1] for q in outer))
    grid = Grid(window, rules=rules)
    # origins name who laid each piece of hard copper, for Grid.blockers: the board's own
    # copper, then each stage's; they decide nothing else
    grid.add_obstacles(obs, origin="board")
    earlier_nets = set()
    for r in earlier:
        grid.add_copper(r, origin=f"stage-{r.stage:02d}")
        cu = _copper_of(r)
        earlier_nets |= {c["net"] for c in cu["tracks"] + cu["vias"]}
    res = RouteResult(stage=n, name=mod.NAME, placement_sha256=placement,
                      rules_sha256=rules.sha256)
    res.fixed = _norm_fixed(mod.fixed())
    for f in res.fixed:
        res._net((f.get("track") or f.get("via"))["net"])
    grid.add_copper(res, origin=f"stage-{n:02d}")
    for z in mod.zones():
        res.add_zone(**z)
    board_nets = sorted({p.net for p in grid.pads if p.net})
    nets = list(mod.nets(board_nets))
    for net in nets:
        res._net(net)
    failed = {}
    t = time.time()
    if hasattr(mod, "route"):
        ctx = SimpleNamespace(grid=grid, result=res, nets=nets, obstacles=obs, rules=rules,
                              route_net=route_net, failed=failed, earlier_nets=earlier_nets,
                              earlier=list(earlier), placed=proj.placed / proj.board.name)
        mod.route(ctx)
    else:
        for net in mod.order(nets):
            bad = route_net(grid, res, net, tuple(mod.layers(net)), earlier_nets)
            if bad:
                failed[net] = bad
    say(f"stage {n} {mod.NAME}: {len(nets)} nets searched in {time.time() - t:.0f} s")
    pruned, gone = prune_dangling(res, grid.pads, existing=list(earlier) + [obs])
    say(f"pruned: {gone}")
    # the stage contract, recorded in the route file
    c = declared_complete(mod, pruned.nets)
    unknown = sorted(set(c or []) - set(board_nets))
    if unknown:
        raise Refused(f"stage {n}: COMPLETE names {unknown}, which are not nets of the board")
    pruned.complete = c
    pruned.due = sorted(set(getattr(mod, "DUE", [])))
    return pruned, failed


def route(proj: Project, n: int) -> int:
    mod = stage_module(proj, n)
    wrong = bad_due(proj, getattr(mod, "DUE", []))
    if wrong is None:
        if getattr(mod, "DUE", []):
            say(f"stage {n}: DUE not checked: the project names no judge (due_keys)")
    elif wrong:                          # before the search, not after it
        raise Refused(f"stage {n}: DUE names {wrong}, which are neither a check ID nor a "
                      f"check/clause key of the project's judge")
    placement, rules_sha = place(proj)
    files = route_files(proj)
    later = sorted(k for k in files if k > n)
    if later:
        raise Refused(f"stage files after {n} exist ({[files[k].name for k in later]}): they "
                      f"were routed on the old stage {n}'s copper. Delete them, route {n}, "
                      f"then re-route them after it.")
    earlier = check_fresh(proj, {k: f for k, f in files.items() if k < n}, placement,
                          rules_sha)
    check_committed(proj, files, skip={n})          # stage n's file is about to be replaced
    rules = Rules.load(proj.placed, proj.name)
    result, failed = search(proj, n, mod, placement, rules, earlier)
    if failed:
        part = proj.build / f"stage-{n:02d}.partial.json"
        part.write_text(result.to_json())
        raise Refused(f"stage {n}: {sum(map(len, failed.values()))} connection(s) not "
                      f"routed, in {len(failed)} net(s): "
                      + "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(failed.items()))
                      + f". Nothing written; the partial result is {proj.rel(part)}")
    proj.routes.mkdir(parents=True, exist_ok=True)
    new = proj.build / f"stage-{n:02d}.json"
    new.write_text(result.to_json())
    say(f"routed stage {n}: {len(result.tracks)} tracks, {len(result.vias)} vias, "
        f"{len(result.zones)} zones, {len(result.fixed)} fixed")
    files = dict(files)
    files[n] = new
    return replay(proj, files, placement, rules_sha, n, promote=(new, proj.routes / new.name))


def main(argv: list[str] | None = None, project: Project | None = None) -> int:
    """The command line. A board's own wrapper may pass `project` (built in Python) instead
    of --project; wl-sync's route_breakout.py would become such a wrapper."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    if project is None:
        ap.add_argument("--project", type=Path, required=True, help="the project's TOML file")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="replay the route files onto a fresh placement")
    b.add_argument("--through", type=int, default=None, help="replay stages <= N only")
    r = sub.add_parser("route", help="search stage N, write its route file, then build")
    r.add_argument("stage", type=int)
    a = ap.parse_args(argv)
    proj = project if project is not None else Project.load(a.project)
    try:
        return build(proj, a.through) if a.cmd == "build" else route(proj, a.stage)
    except Refused as e:
        print(f"REFUSED: {e}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
