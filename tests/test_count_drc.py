"""wl_pcbr/count_drc.py. New tests: wl-sync had none for hardware/breakout/bakeoff/
count_drc.py (at a49ee29). The region arithmetic needs nothing; the counts themselves need
KiCad, on the tiny board with a few tracks added.
"""
from __future__ import annotations

import json

import pytest

from wl_pcbr import count_drc as cd

from tests.helpers import gen_tiny, kicad, needs_kicad

# wl-sync's breakout regions, as the module docstring gives them
J45 = ("j45", (None, 226, None, None))
OPTO = ("opto_field", (55, None, None, 226))


def test_a_point_belongs_to_the_first_region_holding_it():
    assert cd.place(10, 230, [J45, OPTO]) == "j45"
    assert cd.place(60, 230, [J45, OPTO]) == "j45"           # both hold it: the first wins
    assert cd.place(60, 100, [J45, OPTO]) == "opto_field"
    assert cd.place(10, 100, [J45, OPTO]) == cd.ELSEWHERE
    assert cd.place(55, 226, [OPTO]) == cd.ELSEWHERE         # half-open: y1 is outside
    assert cd.place(55, 225.9, [OPTO]) == "opto_field"


def test_a_track_is_shared_among_regions_in_order():
    """A 100 mm track from x 0 to 100 at y 230, under regions [0, 30) and [20, 60): the
    first takes 30, the second only what the first left (30 to 60), the rest is elsewhere;
    the total is the track's length."""
    regions = [("a", (0, None, 30, None)), ("b", (20, None, 60, None))]
    got = cd.split_length((0, 230), (100, 230), 100.0, regions)
    assert got == pytest.approx({"a": 30.0, "b": 30.0, cd.ELSEWHERE: 40.0})
    diag = cd.split_length((0, 0), (10, 10), 14.142, [("q", (5, 5, None, None))])
    assert diag == pytest.approx({"q": 7.071, cd.ELSEWHERE: 7.071})
    assert cd.split_length((0, 0), (1, 0), 1.0) == {cd.ELSEWHERE: 1.0}
    # a track along a region's upper edge is outside it, as a point there is
    assert cd.split_length((0, 5), (10, 5), 10.0, [("r", (0, 0, 10, 5))])["r"] == 0.0


def test_tally_counts_clearance_by_rule_and_region():
    v = [{"type": "clearance", "description": "Clearance violation (rule 'C-2 panel nets, "
          "outer layers' clearance 0.6000 mm; actual 0.3 mm)", "items": [{"pos": {"x": 1, "y": 230}}]},
         {"type": "clearance", "description": "Clearance violation (netclass 'Default' "
          "clearance 0.2000 mm; actual 0.1 mm)", "items": [{"pos": {"x": 60, "y": 10}}]},
         {"type": "silk_overlap", "description": "x", "items": [{"pos": {"x": 0, "y": 0}}]}]
    got = cd.tally(v, [J45, OPTO])
    assert got["classes"] == {"clearance": 2, "silk_overlap": 1}
    assert got["clearance_by_rule"] == {"C-2 panel nets, outer layers": 1, "netclass Default": 1}
    assert got["clearance_by_region"] == {"j45": 1, "opto_field": 1, cd.ELSEWHERE: 0}


ADD = r"""
import sys, pcbnew
F = pcbnew.FromMM
b = pcbnew.LoadBoard(sys.argv[1])
nets = b.GetNetsByName()
def track(net, layer, a, c, w=0.2):
    t = pcbnew.PCB_TRACK(b)
    t.SetStart(pcbnew.VECTOR2I(F(a[0]), F(a[1]))); t.SetEnd(pcbnew.VECTOR2I(F(c[0]), F(c[1])))
    t.SetWidth(F(w)); t.SetLayer(layer); t.SetNet(nets[net]); b.Add(t)
track("SIG_A", pcbnew.In1_Cu, (5, 15), (35, 15))         # 30 mm inner, crossing x 20
track("GND", pcbnew.In2_Cu, (5, 16), (35, 16))           # a plane net's: not counted
track("PANEL_1", pcbnew.F_Cu, (10, 25), (12, 25))
track("SIG_B", pcbnew.F_Cu, (10, 25.4), (12, 25.4))      # 0.2 mm from PANEL_1 against 0.6
v = pcbnew.PCB_VIA(b)
v.SetPosition(pcbnew.VECTOR2I(F(35), F(15))); v.SetWidth(F(0.6)); v.SetDrill(F(0.3))
v.SetNet(nets["SIG_A"]); b.Add(v)
b.SetLayerName(pcbnew.In1_Cu, "Ground Layer 1")          # an outside router's renaming
pcbnew.SaveBoard(sys.argv[2], b)
"""


@needs_kicad
def test_counts_on_the_tiny_board(tmp_path):
    src = tmp_path / "src"
    gen_tiny(src)
    cand = tmp_path / "candidate.kicad_pcb"
    kicad(ADD, str(src / "tiny.kicad_pcb"), str(cand))
    out = kicad("import sys, runpy; sys.argv = sys.argv[1:]; "
                "runpy.run_module('wl_pcbr.count_drc', run_name='__main__')",
                "count_drc", "--project-dir", str(src), "--name", "tiny",
                "--plane-net", "GND", "--length-region", "west=-,-,20,-",
                "--drc-region", "south=-,24,-,-", str(cand))
    got = json.loads(out)
    assert got["tracks_by_layer"] == {"F.Cu": 2, "In1.Cu": 1, "In2.Cu": 1}   # by id
    assert got["vias"] == 1
    assert got["inner_signal_mm"]["In1.Cu"] == {"west": 15.0, "elsewhere": 15.0}
    assert got["inner_signal_mm"]["In2.Cu"] == {"west": 0.0, "elsewhere": 0.0}
    assert got["rule_areas"] == {"ko_test": ["F.Cu", "In1.Cu"]}
    drc = got["drc"]
    assert drc["clearance_by_rule"].get("C-2 panel nets, outer layers", 0) >= 1
    assert drc["clearance_by_region"]["south"] >= 1
    assert drc["classes"]["clearance"] == sum(drc["clearance_by_rule"].values())
