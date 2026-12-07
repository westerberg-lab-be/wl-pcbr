"""wl_pcbr/kicad_sch.py and kicad_pcb.py. wl-sync tested these only through its boards'
generators (at a49ee29 no test imports them directly), so these tests are new: the two
changes made here (the local library directories are the caller's), the constants kept
for byte-identical output, and, with KiCad, one schematic and one board made by them and
read back by KiCad itself.
"""
from __future__ import annotations

import re
import uuid

import pytest

from wl_pcbr import kicad_pcb, kicad_sch

from tests.helpers import TINY, gen_tiny, kicad, needs_kicad

stock_footprints = pytest.mark.skipif(not kicad_pcb.FPROOT.exists(),
                                      reason="needs KiCad's stock footprint libraries")

SYM_LIB = """(kicad_symbol_lib
\t(version 20231120)
\t(generator "wl-pcbr-test")
\t(symbol "TWO"
\t\t(property "Reference" "U" (at 0 2.54 0) (effects (font (size 1.27 1.27))))
\t\t(property "Value" "TWO" (at 0 -2.54 0) (effects (font (size 1.27 1.27))))
\t\t(symbol "TWO_1_1"
\t\t\t(pin passive line (at -5.08 0 0) (length 2.54)
\t\t\t\t(name "A" (effects (font (size 1.27 1.27))))
\t\t\t\t(number "1" (effects (font (size 1.27 1.27)))))
\t\t\t(pin passive line (at 5.08 0 180) (length 2.54)
\t\t\t\t(name "B" (effects (font (size 1.27 1.27))))
\t\t\t\t(number "2" (effects (font (size 1.27 1.27)))))
\t\t)
\t)
)
"""

FOOTPRINT = """(footprint "PAD2"
\t(layer "F.Cu")
\t(attr smd)
\t(fp_rect (start -2 -1) (end 2 1) (stroke (width 0.05) (type solid)) (fill none) (layer "F.CrtYd"))
\t(pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))
\t(pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))
)
"""


@pytest.fixture
def local_libs(tmp_path, monkeypatch):
    """A project library (lablib.kicad_sym, lablib.pretty/) in a directory of its own, and
    the stock directories pointed at an empty one, so only the local library can answer."""
    lib = tmp_path / "lib"
    (lib / "lablib.pretty").mkdir(parents=True)
    (lib / "lablib.kicad_sym").write_text(SYM_LIB)
    (lib / "lablib.pretty" / "PAD2.kicad_mod").write_text(FOOTPRINT)
    empty = tmp_path / "stock"
    empty.mkdir()
    monkeypatch.setattr(kicad_sch, "SYMDIR", empty)
    monkeypatch.setattr(kicad_pcb, "FPROOT", empty)
    monkeypatch.setattr(kicad_sch, "_SYMLIB_CACHE", {})
    monkeypatch.setattr(kicad_pcb, "_FOOTPRINT_CACHE", {})
    return lib


def test_no_local_library_by_default():
    """wl-sync's modules searched its own hardware/lib/; here nothing is searched but the
    stock directory until the caller names one."""
    assert kicad_sch.LOCAL_SYMDIR is None and kicad_pcb.LOCAL_FPROOT is None


def test_local_symbol_library_is_the_callers(local_libs, monkeypatch):
    with pytest.raises(FileNotFoundError, match="lablib.kicad_sym"):
        kicad_sch.extract_symbol("lablib", "TWO")
    monkeypatch.setattr(kicad_sch, "LOCAL_SYMDIR", local_libs)
    block = kicad_sch.extract_symbol("lablib", "TWO")
    assert block.startswith('(symbol "lablib:TWO"')            # keyed by full lib id
    s = kicad_sch.Sch("t")
    pins = s.place("lablib", "TWO", "U1", "TWO", 50.8, 50.8)
    assert sorted(pins) == ["1", "2"]
    assert '(lib_id "lablib:TWO")' in s.render()


def test_local_footprint_library_is_the_callers(local_libs, monkeypatch):
    with pytest.raises(AssertionError, match="no LOCAL_FPROOT"):
        kicad_pcb.extract_footprint("lablib", "PAD2")
    monkeypatch.setattr(kicad_pcb, "LOCAL_FPROOT", local_libs)
    kicad_pcb.seed_uuids("t")
    b = kicad_pcb.Board("t", 10, 10)
    b.place("lablib", "PAD2", "U1", "X", 5.0, 5.0, 90, pad_nets={"1": "A", "2": "B"})
    text = b.render()
    kicad_pcb.seed_uuids(None)
    assert '(footprint "lablib:PAD2"' in text
    assert '(net 1 "A")' in text and '(net 2 "B")' in text
    assert b.pad_pos("U1", "1") == pytest.approx((5.0, 6.0))   # rotated 90 about (5, 5)


def test_the_uuid_seed_and_generator_names_are_wl_syncs():
    """Kept so a board generated here is byte-identical to one wl-sync generated from the
    same calls: its placement hash is what its route files record."""
    kicad_pcb.seed_uuids("breakout")
    first = kicad_pcb.uid()
    kicad_pcb.seed_uuids(None)
    want = uuid.uuid5(uuid.uuid5(uuid.NAMESPACE_URL, "wl-sync:kicad_pcb:breakout"), "1")
    assert first == str(want)
    assert '(generator "wl-sync-gen")' in kicad_pcb.Board("t", 10, 10).render()
    assert '(generator "wl-sync-gen")' in kicad_sch.Sch("t").render()


@stock_footprints
def test_the_tiny_board_is_repeatable(tmp_path):
    a = gen_tiny(tmp_path / "a").read_bytes()
    b = gen_tiny(tmp_path / "b").read_bytes()
    assert a == b
    text = a.decode()
    assert len(re.findall(r"^\t\(footprint ", text, re.M)) == 6
    assert '(4 "In1.Cu" power)' in text


NETS = r'''
import json, sys, pcbnew
b = pcbnew.LoadBoard(sys.argv[1])
out = {}
for fp in b.GetFootprints():
    for p in fp.Pads():
        if p.GetNetname():
            out.setdefault(p.GetNetname(), []).append(fp.GetReference() + "." + p.GetNumber())
print(json.dumps({k: sorted(v) for k, v in out.items()}))
'''


@needs_kicad
def test_schematic_and_board_agree_through_kicad(tmp_path):
    """The tiny schematic, exported to a netlist by kicad-cli (an independent reading of
    kicad_sch.py's output), and the tiny board, read by pcbnew (kicad_pcb.py's), name the
    same pins on the same nets."""
    import json
    import subprocess
    board = gen_tiny(tmp_path, "--sch")
    net = tmp_path / "tiny.net"
    subprocess.run(["kicad-cli", "sch", "export", "netlist", "-o", str(net),
                    str(tmp_path / "tiny.kicad_sch")], check=True, capture_output=True)
    text = re.sub(r"\s+", " ", net.read_text())
    want = {}
    for chunk in text[text.index("(nets"):].split("(net (code ")[1:]:
        name = re.search(r'\(name "([^"]+)"\)', chunk).group(1)
        want[name] = sorted(f"{r}.{p}" for r, p in
                            re.findall(r'\(node \(ref "([^"]+)"\) \(pin "([^"]+)"\)', chunk))
    got = json.loads(kicad(NETS, str(board)))
    assert want == got
    assert set(got) == {"SIG_A", "SIG_B", "GND", "PANEL_1"}
