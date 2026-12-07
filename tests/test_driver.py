"""wl_pcbr/driver.py, the routing driver, end to end. Ported from wl-sync a49ee29
(tests/hardware/test_route_breakout.py, its driver tests: task R1b and its fix rounds, R2's
stage contract, and the zone-fill order), onto a synthetic project instead of the breakout:
the tiny board (fixtures/tiny/gen_tiny.py is its `place` command), its rule files, a
pcbr.toml, and stage modules written by the tests.

Every test runs the driver as a person would, in a subprocess, on a project tree in a
temporary directory. The driver needs KiCad 10's bundled Python (pcbnew) and kicad-cli, so
these tests are skipped where KiCad is not installed, which includes CI. The tests that
search (`route N`) also need numpy. The breakout's own assertions (its 577 footprints, its
committed board, its stages' acceptance tests) stay in wl-sync.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.helpers import REPO, TINY, kicad, needs_kicad

pytestmark = needs_kicad
# the driver runs under the engine's Python (3.11 or later: tomllib), never KiCad's 3.9
pytest.importorskip("tomllib")

BOARD_PCB = Path("board/tiny.kicad_pcb")
ROUTES = Path("board/routes")
STAGES = Path("stages")
PLACED_PCB = Path("build/route/placed/tiny.kicad_pcb")
CONTRACT = ("complete.nets", "touched.nets", "due.txt")
N_FOOTPRINTS = 6
UNROUTED = 6            # SIG_A 1, SIG_B 2, GND 2, PANEL_1 1

PCBR_TOML = '''[project]
name = "tiny"
board_dir = "board"
routes = "board/routes"
stages = "stages"
build = "build/route"
place = ["{python}", "gen/gen_tiny.py", "--out", "{out}", "--rules", "board"]
command = "wl-pcbr-route --project pcbr.toml"
'''

# A two-pad net in open space on F.Cu (R1 pad 1 at (9.175, 10), R2 pad 1 at (29.175, 10)),
# for the hand-written route files: down, across under the parts, and up.
NET = "SIG_A"
TRACK = {"net": NET, "layer": "F.Cu", "width": 0.2,
         "pts": [[9.175, 10.0], [9.175, 12.0], [29.175, 12.0], [29.175, 10.0]]}


def make_tree(dst: Path, due_keys: bool = False) -> Path:
    """A project tree: the generator, the rule files, pcbr.toml. With `due_keys`, a judge's
    key list too (judge_keys.py), named by the project."""
    (dst / "gen").mkdir(parents=True)
    shutil.copy2(TINY / "gen_tiny.py", dst / "gen" / "gen_tiny.py")
    (dst / "board").mkdir()
    for f in ("tiny.kicad_pro", "tiny.kicad_dru"):
        shutil.copy2(TINY / f, dst / "board" / f)
    toml = PCBR_TOML
    if due_keys:
        (dst / "judge_keys.py").write_text(
            "def keys():\n    return {'G-1', 'G-1/overlap', 'S-7', 'K-2'}\n")
        toml += 'due_keys = "judge_keys:keys"\n'
    (dst / "pcbr.toml").write_text(toml)
    return dst


def drive(tree: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "wl_pcbr.driver", "--project",
                           str(tree / "pcbr.toml"), *args], cwd=tree, capture_output=True,
                          text=True, timeout=1800,
                          env={**os.environ, "PYTHONPATH": str(REPO)})


FOOTPRINTS = r'''
import json, sys, pcbnew
mm = pcbnew.ToMM
out = []
b = pcbnew.LoadBoard(sys.argv[1])
for fp in b.GetFootprints():
    pads = sorted((p.GetNumber(), p.GetNetname(), round(mm(p.GetPosition().x), 4),
                   round(mm(p.GetPosition().y), 4)) for p in fp.Pads())
    out.append([fp.GetReference(), fp.GetFPIDAsString(), round(mm(fp.GetPosition().x), 4),
                round(mm(fp.GetPosition().y), 4), round(fp.GetOrientationDegrees(), 4),
                b.GetLayerName(fp.GetLayer()), pads])
copper = [t.GetClass() for t in b.GetTracks()] + [z.GetZoneName() for z in b.Zones()
                                                  if not z.GetIsRuleArea()]
print(json.dumps({"footprints": sorted(out), "copper": copper}))
'''

TRACKS = r'''
import json, sys, pcbnew
mm = pcbnew.ToMM
b = pcbnew.LoadBoard(sys.argv[1])
out = []
for t in b.GetTracks():
    if t.GetClass() == "PCB_TRACK":
        out.append({"net": t.GetNetname(), "layer": b.GetLayerName(t.GetLayer()),
                    "width": round(mm(t.GetWidth()), 4),
                    "pts": [[round(mm(t.GetStart().x), 4), round(mm(t.GetStart().y), 4)],
                            [round(mm(t.GetEnd().x), 4), round(mm(t.GetEnd().y), 4)]]})
print(json.dumps(out))
'''

VIAS = r'''
import json, sys, pcbnew
mm = pcbnew.ToMM
b = pcbnew.LoadBoard(sys.argv[1])
print(json.dumps([[round(mm(t.GetPosition().x), 4), round(mm(t.GetPosition().y), 4)]
                  for t in b.GetTracks() if t.GetClass() == "PCB_VIA"]))
'''

ADD_TRACK = r'''
import sys, pcbnew
F = pcbnew.FromMM
b = pcbnew.LoadBoard(sys.argv[1])
t = pcbnew.PCB_TRACK(b)
t.SetStart(pcbnew.VECTOR2I(F(9.175), F(10.0))); t.SetEnd(pcbnew.VECTOR2I(F(9.175), F(12.0)))
t.SetWidth(F(0.2)); t.SetLayer(pcbnew.F_Cu); t.SetNet(b.FindNet("SIG_A"))
b.Add(t)
b.Save(sys.argv[1])
'''


def connectivity(out: str) -> tuple[int, int]:
    m = re.search(r"connectivity: complete nets (\d+) unconnected .*; whole board (\d+) "
                  r"unconnected", out)
    assert m, out
    return int(m.group(1)), int(m.group(2))


def hashes(tree: Path) -> tuple[str, str]:
    """(placement_sha256, rules_sha256) of the tree's last build, as a route file needs."""
    from wl_pcbr.route.rules import Rules
    placed = tree / PLACED_PCB
    return (hashlib.sha256(placed.read_bytes()).hexdigest(),
            Rules.load(placed.parent, "tiny").sha256)


def write_stage(tree: Path, n: int, complete=None, due=(), **copper) -> Path:
    place, rules = hashes(tree)
    d = {"stage": n, "name": "test", "placement_sha256": place, "rules_sha256": rules,
         "nets": sorted({c["net"] for k in ("tracks", "vias", "zones")
                         for c in copper.get(k, [])}),
         "tracks": copper.get("tracks", []), "vias": copper.get("vias", []),
         "zones": copper.get("zones", []), "fixed": [], "due": list(due)}
    if complete is not None:
        d["complete"] = list(complete)
    p = tree / ROUTES / f"stage-{n:02d}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, indent=1, sort_keys=True) + "\n")
    return p


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    """A project tree with no route files, built once: (tree, the driver's result)."""
    tree = make_tree(tmp_path_factory.mktemp("route") / "wt")
    p = drive(tree, "build", "--through", "0")
    return tree, p


@pytest.fixture
def tree(base, tmp_path):
    """A fresh copy of the base tree, its build directory included."""
    src, _ = base
    dst = tmp_path / "wt"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    return dst


def test_build_with_no_stages_is_placement(base):
    tree, p = base
    assert p.returncode == 0, p.stdout + p.stderr
    assert connectivity(p.stdout) == (0, UNROUTED)
    built = json.loads(kicad(FOOTPRINTS, str(tree / BOARD_PCB)))
    placed = json.loads(kicad(FOOTPRINTS, str(tree / PLACED_PCB)))
    assert len(built["footprints"]) == N_FOOTPRINTS
    assert built["footprints"] == placed["footprints"]
    assert built["copper"] == [] and placed["copper"] == []
    for f in CONTRACT:
        assert (tree / ROUTES / f).read_text() == ""
    stamp = json.loads((tree / ROUTES / "built.json").read_text())
    assert stamp["schema"] == "wl-sync-route-built" and stamp["through"] == 0


DGND_ZONE = {"net": "GND", "layer": "In1.Cu", "name": "test_GND",
             "outline": [[1.0, 1.0], [39.0, 1.0], [39.0, 29.0], [1.0, 29.0]],
             "priority": 0, "connect": "thermal", "min_width": 0.25}


def test_rebuild_is_byte_identical(tree):
    # a track, a via and a filled zone, so that the zone fill's order is under test too
    write_stage(tree, 1, tracks=[TRACK],
                vias=[{"net": NET, "at": [20.0, 12.0], "size": 0.6, "drill": 0.3}],
                zones=[DGND_ZONE])
    p1 = drive(tree, "build")
    assert p1.returncode == 0, p1.stdout + p1.stderr
    first = (tree / BOARD_PCB).read_bytes()
    assert b"test_GND" in first and b"(filled_polygon" in first
    p2 = drive(tree, "build")
    assert p2.returncode == 0, p2.stdout + p2.stderr
    assert (tree / BOARD_PCB).read_bytes() == first


def test_replay_refuses_stale_placement(tree):
    stage = write_stage(tree, 1, tracks=[TRACK])
    toml = tree / "pcbr.toml"
    toml.write_text(toml.read_text().replace('"--rules", "board"]',
                                             '"--rules", "board", "--nudge", "0.05"]'))
    before = (tree / BOARD_PCB).read_bytes()
    p = drive(tree, "build")
    assert p.returncode == 1, p.stdout + p.stderr
    assert stage.name in p.stdout + p.stderr
    assert "stale placement" in p.stdout
    assert "wl-pcbr-route --project pcbr.toml route 1" in p.stdout      # the project's command
    assert (tree / BOARD_PCB).read_bytes() == before


def test_replay_refuses_stale_rules(tree):
    """A board-level rule in the .kicad_pro (copper to edge) is a rule the engine reads, so
    a route file recorded under the old value is refused."""
    stage = write_stage(tree, 1, tracks=[TRACK])
    pro = tree / "board" / "tiny.kicad_pro"
    d = json.loads(pro.read_text())
    d["board"]["design_settings"]["rules"]["min_copper_edge_clearance"] = 0.6
    pro.write_text(json.dumps(d, indent=2) + "\n")
    p = drive(tree, "build")
    assert p.returncode == 1, p.stdout + p.stderr
    assert stage.name in p.stdout and "stale rules" in p.stdout
    assert "tiny.kicad_dru / net_settings" in p.stdout


def test_a_comment_in_the_rules_is_not_stale(tree):
    """A comment in the .kicad_dru changes no rule: the route file still replays."""
    write_stage(tree, 1, tracks=[TRACK])
    dru = tree / "board" / "tiny.kicad_dru"
    dru.write_text(dru.read_text() + "\n# a comment (sic)\n")
    p = drive(tree, "build")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "(sic)" in (tree / "build" / "route" / "placed" / "tiny.kicad_dru").read_text()


def test_refuses_unreplayed_copper(tree):
    kicad(ADD_TRACK, str(tree / BOARD_PCB))
    before = (tree / BOARD_PCB).read_bytes()
    nets = (tree / ROUTES / "complete.nets").read_bytes()
    p = drive(tree, "build")
    assert p.returncode == 1, p.stdout + p.stderr
    assert "REFUSED: hand edits" in p.stdout and "tracks (0 -> 1)" in p.stdout
    assert (tree / BOARD_PCB).read_bytes() == before
    assert (tree / ROUTES / "complete.nets").read_bytes() == nets


def test_with_no_stamp_the_board_must_be_a_prefix_of_the_route_files(tree):
    """A board with no stamp is accepted only if its copper equals the route files' through
    some stage: a hand-added track is refused as unreplayed copper."""
    (tree / ROUTES / "built.json").unlink()
    p = drive(tree, "build")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "no stamp; its copper is the route files' through stage 0" in p.stdout
    (tree / ROUTES / "built.json").unlink()
    kicad(ADD_TRACK, str(tree / BOARD_PCB))
    p = drive(tree, "build")
    assert p.returncode == 1, p.stdout + p.stderr
    assert "REFUSED: unreplayed copper" in p.stdout, p.stdout


EDITS = {
    # a filled rectangle drawn on B.Cu
    "rectangle": r'''
s = pcbnew.PCB_SHAPE(b); s.SetShape(pcbnew.SHAPE_T_RECT)
s.SetStart(pcbnew.VECTOR2I(F(34), F(24))); s.SetEnd(pcbnew.VECTOR2I(F(37), F(27)))
s.SetFilled(True); s.SetLayer(pcbnew.B_Cu); s.SetWidth(F(0.2)); b.Add(s)
''',
    # copper text on F.Cu
    "text": r'''
t = pcbnew.PCB_TEXT(b); t.SetText("HAND"); t.SetPosition(pcbnew.VECTOR2I(F(35), F(5)))
t.SetLayer(pcbnew.F_Cu); b.Add(t)
''',
    # an arc track (the driver cannot replay one)
    "arc": r'''
a = pcbnew.PCB_ARC(b); a.SetStart(pcbnew.VECTOR2I(F(34), F(5)))
a.SetMid(pcbnew.VECTOR2I(F(35), F(6))); a.SetEnd(pcbnew.VECTOR2I(F(36), F(5)))
a.SetWidth(F(0.25)); a.SetLayer(pcbnew.F_Cu); a.SetNet(b.FindNet("GND")); b.Add(a)
''',
    # a footprint moved by hand
    "moved": r'''
fp = b.FindFootprintByReference("R4")
fp.SetPosition(pcbnew.VECTOR2I(fp.GetPosition().x + F(0.5), fp.GetPosition().y))
''',
}
WANT = {"rectangle": ("copper drawings (0 -> 1)", "a gr_rect on B.Cu"),
        "text": ("copper drawings (0 -> 1)", "a gr_text on F.Cu"),
        "arc": ("tracks (0 -> 1)", "an arc track"),
        "moved": (f"footprints ({N_FOOTPRINTS} -> {N_FOOTPRINTS})", "")}


@pytest.mark.parametrize("edit", sorted(EDITS))
def test_refuses_every_hand_edit(tree, edit):
    code = ("import sys, pcbnew\nF = pcbnew.FromMM\nb = pcbnew.LoadBoard(sys.argv[1])\n"
            + EDITS[edit] + "\nb.Save(sys.argv[1])\n")
    kicad(code, str(tree / BOARD_PCB))
    before = (tree / BOARD_PCB).read_bytes()
    p = drive(tree, "build")
    assert p.returncode == 1, p.stdout + p.stderr
    assert "REFUSED: hand edits" in p.stdout and "Traceback" not in p.stdout + p.stderr
    for w in WANT[edit]:
        assert w in p.stdout, p.stdout
    assert (tree / BOARD_PCB).read_bytes() == before


def test_route_file_roundtrip(tree):
    write_stage(tree, 1, tracks=[TRACK])
    p = drive(tree, "build")
    assert p.returncode == 0, p.stdout + p.stderr
    got = json.loads(kicad(TRACKS, str(tree / BOARD_PCB)))
    want = [{"net": NET, "layer": "F.Cu", "width": 0.2, "pts": [a, b]}
            for a, b in zip(TRACK["pts"], TRACK["pts"][1:])]
    assert sorted(got, key=json.dumps) == sorted(want, key=json.dumps)
    assert (tree / ROUTES / "complete.nets").read_text() == NET + "\n"   # a track completes it
    assert (tree / ROUTES / "touched.nets").read_text() == NET + "\n"
    assert (tree / ROUTES / "due.txt").read_text() == ""
    assert connectivity(p.stdout) == (0, UNROUTED - 1)


PROBE_STAGE = '''"""A one-net stage for test_driver.py: route SIG_A on F.Cu."""
STAGE = 1
NAME = "probe"


def nets(board_nets):
    return [n for n in board_nets if n == "SIG_A"]


def zones():
    return ZONES


def layers(net):
    return LAYERS


def order(nets):
    return sorted(nets)


def fixed():
    return FIXED


ZONES = []
LAYERS = ("F.Cu",)
FIXED = []
'''
FIXED_VIA = {"via": {"net": NET, "at": [20.0, 14.0], "size": 0.6, "drill": 0.3}}
FIXED_TRACK = {"track": {"net": NET, "layer": "F.Cu", "width": 0.2,
                         "pts": [[9.175, 10.0], [9.175, 12.0]]}}
STAGE_01 = ROUTES / "stage-01.json"


def probe(tree: Path, **kw) -> Path:
    """Write the probe stage module, with ZONES, LAYERS or FIXED replaced."""
    text = PROBE_STAGE
    for k, v in kw.items():
        old = {"zones": "ZONES = []", "layers": 'LAYERS = ("F.Cu",)', "fixed": "FIXED = []"}[k]
        text = text.replace(old, f"{k.upper()} = {v!r}")
    (tree / STAGES).mkdir(exist_ok=True)
    f = tree / STAGES / "s01_probe.py"
    f.write_text(text)
    return f


def test_route_writes_a_stage_and_builds(tree):
    pytest.importorskip("numpy")
    probe(tree)
    p = drive(tree, "route", "1")
    assert p.returncode == 0, p.stdout + p.stderr
    d = json.loads((tree / STAGE_01).read_text())
    place, rules = hashes(tree)
    assert (d["stage"], d["name"], d["nets"]) == (1, "probe", [NET])
    assert (d["placement_sha256"], d["rules_sha256"]) == (place, rules)
    assert d["tracks"] and all(t["net"] == NET and t["layer"] == "F.Cu" for t in d["tracks"])
    assert connectivity(p.stdout) == (0, UNROUTED - 1)
    got = json.loads(kicad(TRACKS, str(tree / BOARD_PCB)))
    assert got and {t["net"] for t in got} == {NET}
    # and the stage file replays: a plain build gives the same board
    before = (tree / BOARD_PCB).read_bytes()
    p2 = drive(tree, "build")
    assert p2.returncode == 0, p2.stdout + p2.stderr
    assert (tree / BOARD_PCB).read_bytes() == before


def test_reroute_with_changed_copper(tree):
    """Route, change the plan, route again: the normal loop. Then the board builds, through
    0 and in full."""
    pytest.importorskip("numpy")
    probe(tree)
    p = drive(tree, "route", "1")
    assert p.returncode == 0, p.stdout + p.stderr
    probe(tree, zones=[dict(DGND_ZONE, name="probe_GND")])
    p = drive(tree, "route", "1")
    assert p.returncode == 0, p.stdout + p.stderr
    assert json.loads((tree / STAGE_01).read_text())["zones"][0]["name"] == "probe_GND"
    assert b"probe_GND" in (tree / BOARD_PCB).read_bytes()
    for args in (("build",), ("build", "--through", "0"), ("build",)):
        p = drive(tree, *args)
        assert p.returncode == 0, p.stdout + p.stderr


def test_failed_route_leaves_the_tree_buildable(tree):
    """A stage that cannot route (its pads are on F.Cu, it may use In1.Cu only) writes
    nothing, and the tree still builds."""
    pytest.importorskip("numpy")
    probe(tree, layers=("In1.Cu",))
    before = (tree / BOARD_PCB).read_bytes()
    p = drive(tree, "route", "1")
    assert p.returncode == 1 and "not routed" in p.stdout, p.stdout + p.stderr
    assert not (tree / STAGE_01).exists()
    assert (tree / BOARD_PCB).read_bytes() == before
    p = drive(tree, "build")
    assert p.returncode == 0, p.stdout + p.stderr
    assert (tree / BOARD_PCB).read_bytes() == before


def test_fixed_via_is_replayed_and_edits_go_through_the_module(tree):
    """A fixed() via reaches the route file and the board. A route file's `fixed` edited by
    hand is refused, pointing at the module; editing fixed() and routing carries the edit."""
    pytest.importorskip("numpy")
    probe(tree, fixed=[FIXED_VIA])
    p = drive(tree, "route", "1")
    assert p.returncode == 0, p.stdout + p.stderr
    assert json.loads((tree / STAGE_01).read_text())["fixed"] == [FIXED_VIA]
    assert len(json.loads(kicad(VIAS, str(tree / BOARD_PCB)))) == 1
    d = json.loads((tree / STAGE_01).read_text())
    moved = {"via": dict(FIXED_VIA["via"], at=[20.0, 15.0])}
    d["fixed"] = [moved]
    (tree / STAGE_01).write_text(json.dumps(d, indent=1, sort_keys=True) + "\n")
    p = drive(tree, "build")
    assert p.returncode == 1, p.stdout + p.stderr
    assert "stage-01.json's `fixed`" in p.stdout and "module's fixed()" in p.stdout, p.stdout
    probe(tree, fixed=[moved])
    p = drive(tree, "route", "1")
    assert p.returncode == 0, p.stdout + p.stderr
    assert json.loads((tree / STAGE_01).read_text())["fixed"] == [moved]
    assert json.loads(kicad(VIAS, str(tree / BOARD_PCB))) == [[20.0, 15.0]]
    assert drive(tree, "build").returncode == 0


def test_a_net_with_fixed_copper_routes_onto_it(tree):
    """The default loop starts from the stage's own fixed copper of a net instead of
    refusing the net."""
    pytest.importorskip("numpy")
    probe(tree, fixed=[FIXED_TRACK])
    p = drive(tree, "route", "1")
    assert p.returncode == 0, p.stdout + p.stderr
    assert connectivity(p.stdout) == (0, UNROUTED - 1)
    got = json.loads(kicad(TRACKS, str(tree / BOARD_PCB)))
    assert {"net": NET, "layer": "F.Cu", "width": 0.2,
            "pts": [[9.175, 10.0], [9.175, 12.0]]} in got


EXTRACT = r'''
import json, sys
from pathlib import Path
from wl_pcbr.route import board_io
from wl_pcbr.route.stage import validate_obstacles
board_io.extract(Path(sys.argv[1]), Path(sys.argv[2]))
d = json.load(open(sys.argv[2]))
validate_obstacles(d)
print(json.dumps({"pads": len(d["pads"]), "holes": len(d["holes"]),
                  "cutouts": len(d["outline"]["holes"]), "design": d["design"],
                  "keepouts": sorted({k["name"] for k in d["keepouts"]}),
                  "sha": d["placement_sha256"],
                  "mh": sum(1 for h in d["holes"] if not h["plated"] and h["diameter"] == 3.2)}))
'''


def test_extract_writes_the_obstacle_schema(base, tmp_path):
    from tests.helpers import tiny_rules
    from wl_pcbr.route.stage import DESIGN_KEYS
    tree, p = base
    assert p.returncode == 0, p.stdout + p.stderr
    placed = tree / PLACED_PCB
    d = json.loads(kicad(EXTRACT, str(placed), str(tmp_path / "obs.json")))
    assert d["sha"] == hashlib.sha256(placed.read_bytes()).hexdigest()
    board = tiny_rules().board
    assert d["design"] == {k: board[k] for k in DESIGN_KEYS}   # pcbnew's reading = Rules'
    assert d["cutouts"] == 0
    assert "ko_test" in d["keepouts"]
    assert d["mh"] == 1                                       # H1, unplated
    assert d["pads"] == 8 + 2                                 # four 0603s, the header


RWD = {"net": "PANEL_1", "layer": "F.Cu", "width": 0.2,
       "pts": [[9.175, 20.0], [9.175, 22.0], [29.175, 22.0], [29.175, 20.0]]}


def contract_files(tree: Path) -> dict:
    return {f: (tree / ROUTES / f).read_text().split() for f in CONTRACT}


def test_the_stage_contract_for_two_stages(tree):
    """complete.nets, touched.nets and due.txt are the union over the stages replayed.
    Stage 1 track-routes NET (complete by default) and pours GND (a zone never completes a
    net); stage 99 declares its PANEL_1 track complete and adds two DUE entries."""
    write_stage(tree, 1, tracks=[TRACK], zones=[DGND_ZONE], due=["S-7"])
    write_stage(tree, 99, tracks=[RWD], complete=["PANEL_1"], due=["G-1/overlap", "S-7"])
    p = drive(tree, "build")
    assert p.returncode == 0, p.stdout + p.stderr
    assert contract_files(tree) == {"complete.nets": sorted([NET, "PANEL_1"]),
                                    "touched.nets": sorted([NET, "GND", "PANEL_1"]),
                                    "due.txt": ["G-1/overlap", "S-7"]}
    assert "complete.nets (2 nets), touched.nets (3 nets) and due.txt (2 entries)" in p.stdout
    p = drive(tree, "build", "--through", "1")
    assert p.returncode == 0, p.stdout + p.stderr
    assert contract_files(tree) == {"complete.nets": [NET],
                                    "touched.nets": sorted([NET, "GND"]), "due.txt": ["S-7"]}
    for f in (tree / ROUTES).glob("stage-*.json"):
        f.unlink()
    write_stage(tree, 98, zones=[DGND_ZONE])
    assert drive(tree, "build").returncode == 0
    assert contract_files(tree) == {"complete.nets": [], "touched.nets": ["GND"], "due.txt": []}


def test_build_refuses_a_stage_module_that_does_not_import(tree):
    """A stage module that is there and does not import is a refusal, not a note. The
    control: the same module importing, the same route file builds."""
    write_stage(tree, 1, tracks=[TRACK])
    f = probe(tree)
    f.write_text(f.read_text() + "\nraise ImportError('broken on purpose')\n")
    before = (tree / BOARD_PCB).read_bytes()
    p = drive(tree, "build")
    assert p.returncode == 1, p.stdout + p.stderr
    assert "REFUSED: stage 1's module s01_probe.py does not import (ImportError: broken on " \
           "purpose)" in p.stdout, p.stdout
    assert (tree / BOARD_PCB).read_bytes() == before
    probe(tree)
    p = drive(tree, "build")
    assert p.returncode == 0, p.stdout + p.stderr


def test_build_refuses_a_hand_edited_route_file(tree):
    """A route file that is not the one the board was last built from (built.json's digest)
    was edited by hand. Refused, by name, with the board untouched; the file restored, the
    build goes through."""
    stage = write_stage(tree, 1, tracks=[TRACK])
    assert drive(tree, "build").returncode == 0
    good = stage.read_bytes()
    stamp = json.loads((tree / ROUTES / "built.json").read_text())
    assert stamp["route_files"]["stage-01.json"] == hashlib.sha256(good).hexdigest()
    d = json.loads(good)
    d["tracks"][0]["pts"][-1] = [29.175, 10.1]
    stage.write_text(json.dumps(d, indent=1, sort_keys=True) + "\n")
    before = (tree / BOARD_PCB).read_bytes()
    p = drive(tree, "build")
    assert p.returncode == 1, p.stdout + p.stderr
    assert "REFUSED: hand-edited route file: board/routes/stage-01.json" in p.stdout, p.stdout
    assert (tree / BOARD_PCB).read_bytes() == before
    stage.write_bytes(good)
    p = drive(tree, "build")
    assert p.returncode == 0, p.stdout + p.stderr
    assert (tree / BOARD_PCB).read_bytes() == before


def test_partial_build_keeps_the_later_route_files_digests(tree):
    """`build --through N` keeps the digests of the route files after N in the stamp: a hand
    edit to one of them after the partial build is refused by the next full build."""
    write_stage(tree, 1, tracks=[TRACK])
    later = write_stage(tree, 99, tracks=[RWD], complete=["PANEL_1"])
    assert drive(tree, "build").returncode == 0
    good = later.read_bytes()
    p = drive(tree, "build", "--through", "1")
    assert p.returncode == 0, p.stdout + p.stderr
    stamp = json.loads((tree / ROUTES / "built.json").read_text())
    assert stamp["through"] == 1
    assert stamp["route_files"]["stage-99.json"] == hashlib.sha256(good).hexdigest()
    d = json.loads(good)
    d["tracks"][0]["pts"][-1] = [29.175, 20.1]
    later.write_text(json.dumps(d, indent=1, sort_keys=True) + "\n")
    before = (tree / BOARD_PCB).read_bytes()
    p = drive(tree, "build")
    assert p.returncode == 1, p.stdout + p.stderr
    assert "REFUSED: hand-edited route file: board/routes/stage-99.json" in p.stdout, p.stdout
    assert (tree / BOARD_PCB).read_bytes() == before
    later.write_bytes(good)
    p = drive(tree, "build")
    assert p.returncode == 0, p.stdout + p.stderr
    assert json.loads((tree / ROUTES / "built.json").read_text())["through"] == 99


def test_route_records_the_module_contract(tree):
    """`route N` records the module's DUE and COMPLETE in the route file; a module whose
    DUE has changed since is refused at build, by name, until the stage is routed again.
    With no judge named (no due_keys), DUE is recorded and the driver says it was not
    checked."""
    pytest.importorskip("numpy")
    f = probe(tree)
    f.write_text(f.read_text() + '\nDUE = ["K-2", "G-1/overlap"]\nCOMPLETE = []\n')
    p = drive(tree, "route", "1")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "DUE not checked" in p.stdout
    d = json.loads((tree / STAGE_01).read_text())
    assert (d["due"], d["complete"]) == (["G-1/overlap", "K-2"], [])
    assert contract_files(tree) == {"complete.nets": [], "touched.nets": [NET],
                                    "due.txt": ["G-1/overlap", "K-2"]}
    f.write_text(f.read_text().replace('DUE = ["K-2", "G-1/overlap"]', 'DUE = ["K-2"]'))
    p = drive(tree, "build")
    assert p.returncode == 1, p.stdout + p.stderr
    assert "stage-01.json's DUE is not what stage 1's module now declares" in p.stdout, p.stdout
    p = drive(tree, "route", "1")
    assert p.returncode == 0, p.stdout + p.stderr
    assert contract_files(tree)["due.txt"] == ["K-2"]


def test_route_refuses_a_due_typo_before_the_search(tmp_path):
    """With the project's judge named (due_keys), a DUE entry that is neither a check ID nor
    a check/clause key is refused by `route N` before it places or searches, naming the
    entry; nothing is written."""
    tree = make_tree(tmp_path / "wt", due_keys=True)
    f = probe(tree)
    f.write_text(f.read_text() + '\nDUE = ["G-1/overlapp", "S-7"]\n')
    p = drive(tree, "route", "1")
    assert p.returncode == 1, p.stdout + p.stderr
    assert "REFUSED: stage 1: DUE names ['G-1/overlapp']" in p.stdout, p.stdout
    assert "searched" not in p.stdout and "placed:" not in p.stdout
    assert not (tree / STAGE_01).exists()


# ---- the zone fill: KiCad's priority order, filled one by one ------------------------------
ZONES_3 = [dict(DGND_ZONE, name="z_gnd", priority=0),
           {"net": "SIG_B", "layer": "In1.Cu", "name": "z_sigb",
            "outline": [[15.0, 15.0], [25.0, 15.0], [25.0, 27.0], [15.0, 27.0]],
            "priority": 1, "connect": "solid", "min_width": 0.25},
           {"net": "PANEL_1", "layer": "In1.Cu", "name": "z_panel",
            "outline": [[3.0, 17.0], [13.0, 17.0], [13.0, 23.0], [3.0, 23.0]],
            "priority": 2, "connect": "solid", "min_width": 0.25}]

FILLS = r"""
import collections, hashlib, json, sys
from pathlib import Path
root = Path(sys.argv[1])
import pcbnew
from wl_pcbr.route import board_io
b = board_io._load(root / "build/route/placed/tiny.kicad_pcb")
board_io.apply_to(b, sorted((root / "board/routes").glob("stage-*.json")))
zones = board_io.fill_order(list(b.Zones()))
def unfill():
    for z in zones:
        z.UnFill()
        for l in z.GetLayerSet().Seq():
            z.SetFillFlag(l, False)
def digest(z):
    h = hashlib.sha256()
    for l in z.GetLayerSet().Seq():
        p = z.GetFilledPolysList(l)
        for i in range(p.OutlineCount()):
            for c in [p.COutline(i)] + [p.CHole(i, k) for k in range(p.HoleCount(i))]:
                for j in range(c.PointCount()):
                    q = c.CPoint(j)
                    h.update(b"%d,%d;" % (q.x, q.y))
    return h.hexdigest()
mode = sys.argv[2]
if mode == "order":
    print(json.dumps({"order": [z.GetNetname() for z in zones],
                      "total": all(a.HigherPriority(c) for k, a in enumerate(zones)
                                   for c in zones[k + 1:])}))
elif mode == "repeat":
    seen = collections.defaultdict(set)
    for _ in range(int(sys.argv[3])):
        unfill()
        board_io.fill_zones(b)
        for z in zones:
            seen[z.GetNetname()].add(digest(z))
    print(json.dumps({n: len(v) for n, v in seen.items()}))
"""


def fills(root: Path, *args: str) -> dict:
    return json.loads(kicad(FILLS, str(root), *args).strip().splitlines()[-1])


def test_fill_order_is_kicads_priority_order(tree):
    """board_io fills zones in KiCad's own priority order (ZONE.HigherPriority: priority,
    then uuid), a strict total order, highest first."""
    write_stage(tree, 1, zones=ZONES_3)
    p = drive(tree, "build")
    assert p.returncode == 0, p.stdout + p.stderr
    got = fills(tree, "order")
    assert got["total"], got
    assert got["order"] == ["PANEL_1", "SIG_B", "GND"], got


def test_zone_fills_repeat_exactly(tree):
    """Ten refills of the stage's zones by board_io.fill_zones give one fill per zone."""
    write_stage(tree, 1, zones=ZONES_3)
    p = drive(tree, "build")
    assert p.returncode == 0, p.stdout + p.stderr
    got = fills(tree, "repeat", "10")
    assert got == {"PANEL_1": 1, "SIG_B": 1, "GND": 1}, got
