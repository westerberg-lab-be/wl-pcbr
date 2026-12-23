"""wl_pcbr/export_fab.py. Ported from wl-sync a49ee29 (tests/hardware/test_export_fab.py):
its tests of the module's own logic, as they were but for the board name each writer now
takes. Its tests of the breakout's committed fab outputs and parts map stay in wl-sync. In
their place, with KiCad: the tiny board and schematic, exported end to end with a
synthetic parts map, twice, byte for byte.
"""
from __future__ import annotations

import csv
import io
import shutil
from pathlib import Path

import pytest

from wl_pcbr import export_fab as ef

from tests.helpers import gen_tiny

from wl_pcbr import kicad_pcb

# the tiny board is generated from KiCad's stock footprints, at their macOS install path
KICAD_CLI = pytest.mark.skipif(
    shutil.which("kicad-cli") is None or not kicad_pcb.FPROOT.exists(),
    reason="kicad-cli not installed, or KiCad's stock footprints not at kicad_pcb.FPROOT")


def rows(path: Path) -> list[dict]:
    return list(csv.DictReader(io.StringIO(path.read_text())))


def test_assign_refuses_an_unmapped_part_and_a_map_that_would_fit_a_dnp_part():
    pmap = [{"Value": "10k", "Footprint": "R_0603*", "Placement": "jlc"},
            {"Value": "X", "Footprint": "*", "Placement": "dnp"}]
    with pytest.raises(ef.FabError, match="no row"):
        ef.assign([{"Reference": "R1", "Value": "22k", "Footprint": "L:R_0603_1608Metric",
                    "DNP": ""}], pmap)
    with pytest.raises(ef.FabError, match="DNP"):
        ef.assign([{"Reference": "R2", "Value": "X", "Footprint": "L:R_0603_1608Metric",
                    "DNP": ""}], pmap)
    got = ef.assign([{"Reference": "R3", "Value": "10k", "Footprint": "L:R_0603_1608Metric",
                      "DNP": "DNP"}], pmap)
    assert ef.placement({"DNP": "DNP"}, got["R3"]) == "dnp"


def test_pcbway_refuses_a_line_without_substitutes_or_a_yes_without_spec(tmp_path):
    part = [{"Reference": "R1", "Value": "10k", "Footprint": "L:R_0603_1608Metric", "DNP": ""}]
    pos = [{"Ref": "R1", "PosX": "1", "PosY": "2", "Side": "top", "Rot": "0"}]
    row = {"Value": "10k", "Footprint": "R_0603*", "Placement": "jlc", "MPN": "X",
           "Manufacturer": "M", "Note": "", "PCBWay": ""}
    for sub, spec, msg in (("", "", "Yes or No"), ("Yes", "", "Spec")):
        with pytest.raises(ef.FabError, match=msg):
            ef.pcbway(part, [dict(row, Substitutes=sub, Spec=spec)], pos, {"R1": "SMD"},
                      tmp_path, "t")
    got = ef.pcbway(part, [dict(row, Substitutes="Yes", Spec="10k, 1%")], pos, {"R1": "SMD"},
                    tmp_path, "t")
    assert got["pcbway_parts"] == 1
    line = rows(tmp_path / "t-bom-pcbway.csv")[0]
    assert (line["Description"], line["Substitutes"]) == ("Resistor, 10k, 1%", "Yes")
    got = ef.pcbway(part, [dict(row, Substitutes="Yes", Spec="10k, 1%", PCBWay="off")], pos,
                    {"R1": "SMD"}, tmp_path, "t")
    assert got["pcbway_off"] == ["R1"] and got["pcbway_parts"] == 0


def test_footprint_types_reads_the_attribute_then_the_pads():
    text = ("\t(footprint \"L:A\"\n\t\t(property \"Reference\" \"U1\")\n\t\t(attr smd)\n\t)\n"
            "\t(footprint \"L:B\"\n\t\t(property \"Reference\" \"J1\")\n\t\t(attr through_hole)\n\t)\n"
            "\t(footprint \"L:C\"\n\t\t(property \"Reference\" \"J56\")\n"
            "\t\t(attr exclude_from_pos_files exclude_from_bom)\n\t\t(pad \"1\" thru_hole circle)\n\t)\n")
    assert ef.footprint_types(text) == {"U1": "SMD", "J1": "THT", "J56": "THT"}


MAP_HEADER = ["Value", "Footprint", "Placement", "LCSC Part #", "Library", "Manufacturer",
              "MPN", "Rotation check", "Note", "JLC MPN", "PCBWay", "Substitutes", "Spec"]


def write_map(path: Path, lines: list[list[str]]) -> Path:
    ef.write_csv(path, MAP_HEADER, lines)
    return path


def test_bom_merges_two_values_of_one_lcsc_part_and_keeps_unmatched_lines(tmp_path):
    """JLCPCB's BOM is one line per LCSC part (wl-sync fab fix round 1): two values mapped
    to one part share a line; a `jlc` row with no LCSC number keeps a line of its own, the
    cell empty. The CPL names exactly the BOM's parts."""
    pmap = ef.read_map(write_map(tmp_path / "map.csv", [
        ["10k", "R_0603*", "jlc", "C25804", "basic", "M", "R10K", "ok", "", "", "", "Yes", "10k"],
        ["10.0k", "R_0603*", "jlc", "C25804", "basic", "M", "R10K", "ok", "", "", "", "Yes", "10k"],
        ["1k", "R_0603*", "jlc", "", "", "M", "R1K", "ok", "", "", "", "No", ""],
        ["*", "PinHeader*", "hand-fit", "", "", "", "", "", "by hand", "", "", "No", ""],
    ]))
    fp = "Resistor_SMD:R_0603_1608Metric"
    parts = [{"Reference": "R1", "Value": "10k", "Footprint": fp, "DNP": ""},
             {"Reference": "R2", "Value": "10.0k", "Footprint": fp, "DNP": ""},
             {"Reference": "R3", "Value": "1k", "Footprint": fp, "DNP": ""},
             {"Reference": "J1", "Value": "Conn", "Footprint": "C:PinHeader_1x02", "DNP": ""}]
    pos = [{"Ref": r, "PosX": "1", "PosY": "2", "Side": "top", "Rot": "90"}
           for r in ("R1", "R2", "R3", "J1")]
    got = ef.bom_cpl(parts, pmap, pos, tmp_path, "t")
    bom = rows(tmp_path / "t-bom-jlc.csv")
    assert [(r["Comment"], r["Designator"], r["LCSC Part #"]) for r in bom] == [
        ("10k / 10.0k R10K", "R1,R2", "C25804"), ("1k R1K", "R3", "")]
    assert [r["Designator"] for r in rows(tmp_path / "t-cpl-jlc.csv")] == ["R1", "R2", "R3"]
    assert got["by_placement"] == {"jlc": 3, "hand-fit": 1}


def test_expected_files_are_named_after_the_board():
    files = ef.expected_files("tiny")
    assert len(files) == len(ef.gerber_files("x")) + len(ef.drill_files("x")) + 7
    assert all(f.split("/")[-1].startswith("tiny-") for f in files)
    assert "gerber/tiny-F_Cu.gtl" in files and "tiny-bom-pcbway.csv" in files


# ---- the module end to end, with KiCad ---------------------------------------------------
@pytest.fixture(scope="module")
def tiny_fab(tmp_path_factory):
    src = tmp_path_factory.mktemp("tiny")
    board = gen_tiny(src, "--sch")
    pmap = write_map(src / "parts.csv", [
        ["10k", "R_0603*", "jlc", "C25804", "basic", "UNI-ROYAL", "0603WAF1002T5E", "ok", "",
         "", "", "Yes", "10k 1% 0603"],
        ["1k", "R_0603*", "jlc", "C21190", "basic", "UNI-ROYAL", "0603WAF1001T5E", "ok", "",
         "", "", "Yes", "1k 1% 0603"],
        ["Conn_01x02", "PinHeader*", "hand-fit", "", "", "", "", "", "by hand", "", "",
         "No", ""],
    ])
    outs = []
    for k in range(2):
        out = tmp_path_factory.mktemp(f"fab{k}")
        outs.append((out, ef.export(board, src / "tiny.kicad_sch", out, pmap)))
    return outs


@KICAD_CLI
def test_export_writes_the_expected_files_the_same_twice(tiny_fab):
    (a, summary), (b, _) = tiny_fab
    for out in (a, b):
        have = sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())
        assert have == ef.expected_files("tiny")
    differ = [f for f in ef.expected_files("tiny") if (a / f).read_bytes() != (b / f).read_bytes()]
    assert not differ
    assert summary["placed"] == 4 and summary["by_placement"] == {"jlc": 4, "hand-fit": 1}
    pcbway = rows(a / "tiny-bom-pcbway.csv")
    assert {r["Type"] for r in pcbway} == {"SMD", "THT"}
    assert sorted(r["Designator"] for r in rows(a / "tiny-cpl-pcbway.csv")) == [
        "R1", "R2", "R3", "R4"]
    assert "C3.200" in (a / "gerber" / "tiny-NPTH.drl").read_text()     # H1, unplated


# ---- fixes carried from wl-xshook (docs/porting.md) ----------------------------------------
PART = {"Value": "10k", "Footprint": "L:R_0603_1608Metric", "DNP": ""}
POS = [{"Ref": r, "PosX": "1", "PosY": "2", "Side": "top", "Rot": "0"}
       for r in ("R1", "R2", "JP1", "RV1")]
ROW = {"Value": "10k", "Footprint": "R_0603*", "Placement": "jlc", "MPN": "X",
       "Manufacturer": "M", "Note": "", "PCBWay": "", "Substitutes": "Yes", "Spec": "10k, 1%"}


def test_pcbway_refuses_one_mpn_line_with_two_specs(tmp_path):
    """Two map rows on one MPN line whose Spec differs: refused, not the first row's Spec
    kept silently (wl-xshook 22a401d). The control: the same Spec passes."""
    parts = [dict(PART, Reference="R1"), dict(PART, Reference="R2", Value="10.0k")]
    other = dict(ROW, Value="10.0k", Spec="10k, 0.1%")
    with pytest.raises(ef.FabError, match="two Specs"):
        ef.pcbway(parts, [ROW, other], POS, {"R1": "SMD", "R2": "SMD"}, tmp_path, "t")
    got = ef.pcbway(parts, [ROW, dict(other, Spec=ROW["Spec"])], POS,
                    {"R1": "SMD", "R2": "SMD"}, tmp_path, "t")
    assert got["pcbway_lines"] == 1 and got["pcbway_parts"] == 2


BACK = '''(kicad_pcb
\t(footprint "L:A"
\t\t(layer "F.Cu")
\t\t(fp_line (start 0 0) (end 1 1) (layer "B.SilkS"))
\t\t(pad "1" smd rect (at 0 0) (size 1 1) (layers "B.Cu" "B.Paste"))
\t)
\t(footprint "L:B" (property "Reference" "U2" (layer "F.SilkS")) (layer "B.Cu") (attr smd))
)
'''


def test_footprint_layers_reads_each_footprints_own_token():
    """Each footprint's own (layer ...), by depth, whatever the layout: a one-line footprint
    whose layer follows a property, and a front footprint with back graphics and pads
    (wl-xshook 22a401d; its has_back_parts read the line after "(footprint")."""
    assert ef.footprint_layers(BACK) == ["F.Cu", "B.Cu"]
    assert ef.has_back_parts(BACK)
    front = BACK.replace('(layer "B.Cu") (attr smd)', '(layer "F.Cu") (attr smd)')
    assert ef.footprint_layers(front) == ["F.Cu", "F.Cu"] and not ef.has_back_parts(front)
    with pytest.raises(ef.FabError, match="no layer"):
        ef.footprint_layers('(kicad_pcb (footprint "L:C" (attr smd)))')


def test_jumpers_and_trimmers_have_their_kinds(tmp_path):
    """JP is "Jumper" and RV "Trimmer" (wl-xshook 0f58962); before, both read "Part, ..."."""
    parts = [dict(PART, Reference="JP1", Value="Jumper", Footprint="L:JP_0603"),
             dict(PART, Reference="RV1", Value="10k", Footprint="L:RV_3296W")]
    pmap = [dict(ROW, Value="Jumper", Footprint="JP_*", MPN="J1", Spec="2-pin jumper"),
            dict(ROW, Value="10k", Footprint="RV_*", MPN="T1", Spec="10k trimmer")]
    ef.pcbway(parts, pmap, POS, {"JP1": "SMD", "RV1": "THT"}, tmp_path, "t")
    got = {r["Designator"]: r["Description"] for r in rows(tmp_path / "t-bom-pcbway.csv")}
    assert got == {"JP1": "Jumper, 2-pin jumper", "RV1": "Trimmer, 10k trimmer"}



def test_read_map_refuses_pending_and_no_mpn_is_an_empty_mpn(tmp_path):
    """A PENDING marker in MPN or Status stops the run; the map's "NO MPN" marker is read as
    an empty MPN, so the line keeps its NO MPN flag and no part is ordered by that name
    (wl-xshook fe8cb53). The control: a map with neither reads."""
    header = MAP_HEADER + ["Status"]
    base = ["10k", "R_0603*", "jlc", "C25804", "basic", "M", "R10K", "ok", "", "", "", "Yes",
            "10k", ""]
    for i, v in ((6, "PENDING (quote)"), (13, "pending")):
        bad = list(base)
        bad[i] = v
        ef.write_csv(tmp_path / "m.csv", header, [bad])
        with pytest.raises(ef.FabError, match="PENDING"):
            ef.read_map(tmp_path / "m.csv")
    ef.write_csv(tmp_path / "m.csv", header, [base])
    assert ef.read_map(tmp_path / "m.csv")[0]["MPN"] == "R10K"
    part = [dict(PART, Reference="R1")]
    got = ef.pcbway(part, [dict(ROW, MPN="NO MPN", Manufacturer="")], POS, {"R1": "SMD"},
                    tmp_path, "t")
    line = rows(tmp_path / "t-bom-pcbway.csv")[0]
    assert line["MPN"] == "" and line["Description"].startswith("NO MPN in the sources")
    assert got["pcbway_no_mpn"] == ["R1"]
