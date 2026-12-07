"""wl_pcbr/driver.py's pieces that need neither KiCad nor a board: the project file, the
board file's top-level blocks and their digests (the stamp), and the stage contract. New:
wl-sync tested these only through whole builds (tests/hardware/test_route_breakout.py),
which need KiCad; these run in CI.
"""
from __future__ import annotations

import json

import pytest

from wl_pcbr import driver
from wl_pcbr.route.stage import RouteResult

BOARD = '''(kicad_pcb
\t(version 20241229)
\t(generator "wl-sync-gen")
\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal))
\t(net 0 "")
\t(footprint "R" (layer "F.Cu") (property "Reference" "R1 (quoted ( paren"))
\t(segment (start 0 0) (end 1 0) (width 0.2) (layer "F.Cu") (net 1))
\t(via (at 1 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))
\t(zone (net 1) (layer "In1.Cu") (filled_polygon (layer "In1.Cu") (pts (xy 0 0) (xy 1 1))))
\t(gr_rect (start 0 0) (end 1 1) (layer "B.Cu"))
\t(gr_line (start 0 0) (end 1 1) (layer "Edge.Cuts"))
)
'''


def test_top_blocks_are_quote_aware():
    blocks = driver._top_blocks(BOARD)
    kinds = [b.split()[0][1:] for b in blocks]
    assert kinds == ["version", "generator", "layers", "net", "footprint", "segment", "via",
                     "zone", "gr_rect", "gr_line"]
    assert "( paren" in blocks[4]


def test_a_refill_is_not_a_hand_edit():
    zone = driver._top_blocks(BOARD)[7]
    assert driver._strip_fills(zone) == '(zone (net 1) (layer "In1.Cu") )'
    refilled = BOARD.replace("(xy 1 1)", "(xy 2 2)")
    assert driver.board_digests(refilled)[0] == driver.board_digests(BOARD)[0]


def test_board_digests_sort_blocks_by_kind():
    dig, counts, odd = driver.board_digests(BOARD)
    assert counts == {"tracks": 1, "vias": 1, "zones": 1, "copper drawings": 1,
                      "footprints": 1, "other": 5}
    assert odd == ["a gr_rect on B.Cu"]
    moved = BOARD.replace("(start 0 0) (end 1 0)", "(start 0 0) (end 2 0)")
    d2 = driver.board_digests(moved)[0]
    assert [k for k in dig if dig[k] != d2[k]] == ["tracks"]


def test_contract_is_the_union_over_stages():
    a = RouteResult(stage=1, name="a")
    a.add_track("N1", "F.Cu", 0.2, [[0, 0], [1, 0]])
    a.add_zone(net="GND", layer="In1.Cu", name="z", outline=[[0, 0], [1, 0], [1, 1]],
               priority=0, connect="solid", min_width=0.25)
    a.due = ["S-7"]
    b = RouteResult(stage=2, name="b")
    b.add_track("N2", "F.Cu", 0.2, [[0, 1], [1, 1]])
    b.complete = []
    b.due = ["G-1/overlap", "S-7"]
    assert driver.contract_of([a, b]) == {"complete": ["N1"], "touched": ["GND", "N1", "N2"],
                                          "due": ["G-1/overlap", "S-7"]}


def test_project_load_reads_the_toml(tmp_path):
    pytest.importorskip("tomllib")
    (tmp_path / "keys.py").write_text("def keys():\n    return ['G-1', 'S-7']\n")
    (tmp_path / "pcbr.toml").write_text('''[project]
name = "juicer"
board_dir = "hw/board"
routes = "hw/board/routes"
stages = "hw/stages"
place = ["{python}", "hw/gen.py", "--out", "{out}"]
due_keys = "keys:keys"
retired = ["routed.nets"]
''')
    p = driver.Project.load(tmp_path / "pcbr.toml")
    assert p.board == tmp_path / "hw" / "board" / "juicer.kicad_pcb"
    assert p.stamp == tmp_path / "hw" / "board" / "routes" / "built.json"
    assert p.placed == tmp_path / "build" / "route" / "placed"
    assert p.project_files == ("juicer.kicad_pro", "juicer.kicad_dru")
    assert p.command == "python -m wl_pcbr.driver --project pcbr.toml"
    assert p.stamp_schema == "wl-sync-route-built" and p.retired == ("routed.nets",)
    assert driver.bad_due(p, ["S-7", "S-8"]) == ["S-8"]
    assert p.rel(p.board) == driver.Path("hw/board/juicer.kicad_pcb")


def test_no_judge_means_due_is_not_checked(tmp_path):
    p = driver.Project(root=tmp_path, name="t", board_dir=tmp_path, routes=tmp_path,
                       stages=tmp_path, build=tmp_path, place=[])
    assert driver.bad_due(p, ["anything"]) is None


def test_a_route_file_must_be_named_for_its_stage(tmp_path):
    p = driver.Project(root=tmp_path, name="t", board_dir=tmp_path, routes=tmp_path,
                       stages=tmp_path, build=tmp_path, place=[])
    (tmp_path / "stage-02.json").write_text(json.dumps({"stage": 3}))
    with pytest.raises(driver.Refused, match="holds stage 3, not 2"):
        driver.route_files(p)


def test_a_project_built_in_python_resolves_relative_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = driver.Project(root=".", name="b", board_dir="hw", routes="hw/routes",
                       stages="hw/stages", build="build/route", place=("{python}", "g.py"))
    assert p.root == tmp_path.resolve()
    assert p.board == tmp_path.resolve() / "hw" / "b.kicad_pcb"
    assert p.stamp == tmp_path.resolve() / "hw" / "routes" / "built.json"
    assert p.place == ["{python}", "g.py"]
    monkeypatch.chdir("/")                               # later, from anywhere else
    assert p.rel(p.board) == driver.Path("hw/b.kicad_pcb")


def test_due_keys_does_not_leave_the_project_on_sys_path(tmp_path):
    import sys
    pytest.importorskip("tomllib")
    (tmp_path / "wlpcbr_test_keys.py").write_text("def keys():\n    return ['S-7']\n")
    (tmp_path / "pcbr.toml").write_text('''[project]
name = "b"
board_dir = "hw"
routes = "hw/routes"
stages = "hw/stages"
place = []
due_keys = "wlpcbr_test_keys:keys"
''')
    p = driver.Project.load(tmp_path / "pcbr.toml")
    assert driver.bad_due(p, ["S-7", "X-1"]) == ["X-1"]
    assert str(tmp_path) not in sys.path


# ---- the stale-route refusals, without KiCad ---------------------------------------------
PLACED, RULES = "a" * 64, "b" * 64


def bare_project(tmp_path) -> "driver.Project":
    return driver.Project(root=tmp_path, name="b", board_dir=tmp_path / "hw",
                          routes=tmp_path / "hw" / "routes", stages=tmp_path / "stages",
                          build=tmp_path / "build", place=[])


def write_route(p, n: int, placement=PLACED, rules=RULES):
    r = RouteResult(stage=n, name="t", placement_sha256=placement, rules_sha256=rules)
    r.add_track("N1", "F.Cu", 0.2, [[0, 0], [1, 0]])
    p.routes.mkdir(parents=True, exist_ok=True)
    f = p.routes / f"stage-{n:02d}.json"
    f.write_text(r.to_json())
    return f


def test_check_fresh_refuses_a_route_file_from_another_placement_or_rules(tmp_path):
    p = bare_project(tmp_path)
    f = write_route(p, 1)
    got = driver.check_fresh(p, {1: f}, PLACED, RULES)                  # the control
    assert [r.stage for r in got] == [1]
    with pytest.raises(driver.Refused, match="stale placement: hw/routes/stage-01.json"):
        driver.check_fresh(p, {1: f}, "c" * 64, RULES)
    with pytest.raises(driver.Refused, match="stale rules: hw/routes/stage-01.json"):
        driver.check_fresh(p, {1: f}, PLACED, "c" * 64)


def test_check_route_files_refuses_a_route_file_edited_since_the_build(tmp_path):
    import hashlib
    p = bare_project(tmp_path)
    f = write_route(p, 1)
    p.stamp.write_text(json.dumps({"route_files": {
        f.name: hashlib.sha256(f.read_bytes()).hexdigest()}}))
    driver.check_route_files(p, {1: f})                                 # the control
    f.write_text(f.read_text().replace('"N1"', '"N2"'))
    with pytest.raises(driver.Refused, match="hand-edited route file: hw/routes/stage-01.json"):
        driver.check_route_files(p, {1: f})
    driver.check_route_files(p, {1: f}, skip={1})                       # route N replaces it
