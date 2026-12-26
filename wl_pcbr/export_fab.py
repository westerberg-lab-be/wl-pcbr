"""Fabrication and assembly outputs for a routed KiCad board, for JLCPCB and PCBWay.

    python -m wl_pcbr.export_fab --board BOARD --schematic SCH --parts MAP --out DIR

Moved from wl-sync a49ee29 (hardware/gen/export_fab.py), where it wrote the breakout
board's fab outputs (plan Task 15 Step 3; PCBWay's files added 2026-12-06). The breakout's
paths and its parts map (hardware/breakout/fab/jlc-parts.csv) were the defaults there;
here every path is the caller's, and the files are named after the board's stem, NAME
(kicad-cli names the Gerbers after the board file, so NAME is BOARD's stem). Writes, from
the routed board and its schematic, into DIR:

    gerber/NAME-*.g*             Gerbers: every copper layer the board declares, both pastes,
                                 both silkscreens, both masks, Edge.Cuts (outline and slots),
                                 Protel extensions; and the job file
    gerber/NAME-PTH.drl          Excellon, plated holes; NAME-NPTH.drl, unplated holes
    gerber/NAME-*-drl_map.gbr    the drill maps (Gerber X2)
    NAME-gerber-jlc.zip          gerber/ zipped, for JLCPCB's upload
    NAME-pos.csv                 KiCad's position file, every placed footprint (mm)
    NAME-bom-jlc.csv             JLCPCB's BOM: Comment, Designator, Footprint, LCSC Part #
    NAME-cpl-jlc.csv             JLCPCB's CPL: Designator, Mid X, Mid Y, Layer, Rotation,
                                 only the BOM's designators
    NAME-sourcing-jlc.csv        every part of the schematic: who places it and why
    NAME-bom-pcbway.csv          PCBWay's turnkey BOM: Line#, Qty, Designator, MPN,
                                 Manufacturer, Description, Package, Type (SMD/THT),
                                 Substitutes (Yes/No); every fitted part, connectors and
                                 through-hole parts included, but the map's `PCBWay` "off"
                                 rows
    NAME-cpl-pcbway.csv          PCBWay's centroid: Designator, Mid X, Mid Y, Layer,
                                 Rotation (mm), the BOM's SMD parts only

The settings follow JLCPCB's KiCad guide ("How to generate Gerber and drill files in KiCad
8", jlcpcb.com/help, read 2026-12-05): copper, paste, silkscreen, mask and Edge.Cuts, the
inner layers too; Protel filename extensions; soldermask subtracted from silkscreen;
Excellon in mm, decimal zeros, absolute origin, alternate drill mode for oval holes, PTH and
NPTH in separate files, with a map. One departure, on purpose: the guide asks to "check zone
fills before plotting". A routed board's fills are the routing driver's: a refill rewrites
them, so this never refills and plots the fills as committed. The copper
layers are the board's own, under KiCad's own names (F.Cu, In1.Cu ... B.Cu); a board that
renames one is refused.

THE PARTS MAP is a hand-kept CSV from each part (Value and Footprint, each an fnmatch
pattern, first row that matches) to its LCSC part and who places it, `Placement`: `jlc`
(in the BOM and CPL), `hand-fit` (through-hole and panel parts, bought and fitted by hand),
`dnp`, or `no-part` (a bare pad or a net tie). Its other columns: `LCSC Part #`, `Library`,
`Manufacturer`, `MPN`, `Rotation check`, `Note`, and optionally `JLC MPN`, `PCBWay`,
`Substitutes` and `Spec`. A part of the schematic that no row matches stops the run, as
does a part the schematic marks DNP that the map would place: the map never decides
population. A `jlc` row with no LCSC number stays in the BOM with the cell empty, so
JLCPCB's tool shows it unmatched. A row's `JLC MPN`, when set, is the part JLCPCB places in
place of `MPN` (in wl-sync, one fuse the user allowed a JLC substitute for); its BOM comment
and the sourcing CSV name it.

PCBWay buys every part itself by its MPN (turnkey), so its BOM is every part the map places
(`jlc` and `hand-fit`), DNP and `no-part` references left off, one line per MPN, from the
map's Manufacturer and MPN: the design's part, never the `JLC MPN`. That is the same source
the JLCPCB list is matched from: a schematic made with kicad_sch.py carries no MPN or
manufacturer field. A part with no MPN in the map keeps its line with the MPN cell empty
and its Description beginning "NO MPN", so PCBWay's quote flags it rather than guessing.
The map may say so in words: in PCBWay's files an MPN of "NO MPN" is read as none. A PENDING marker (in MPN,
or a `Status` of pending) stops the run: a part still being chosen is never ordered by its
marker (both fixes from wl-xshook fe8cb53).
Type is the footprint's own: SMD or through hole (KiCad's footprint attribute; one with
neither, by its pads). PCBWay's centroid lists "only surface mounting parts" (its assembly
file requirements page, pcbway.com/assembly-file-requirements.html, read 2026-12-06).

Three map columns serve PCBWay alone. PCBWay asks for "a column of substitutes (Yes or No)
in BOM", with "detailed specification of components" (its help page "Will you recommend
substitutes when you quote?", read 2026-12-06): `Substitutes` is that column, Yes or No on
every row the BOM uses, and a Yes row's `Spec` is the specification a substitute must meet,
which becomes the line's Description (a No row's Spec, when set, describes the part the
same way). Two rows on one MPN line must give the same Spec, or the run stops (a fix from
wl-xshook 22a401d: wl-sync kept the first row's and dropped the other silently). `PCBWay` "off" leaves a fitted part off the turnkey order (in wl-sync, a chassis
stud chosen with the panel); JLCPCB's files do not read it.

The KiCad tools stamp each file with the time it was written; this rewrites those stamps to
a fixed one (STAMP), so the same board gives the same bytes and a stale output shows in a
diff. Needs kicad-cli on PATH (KiCad 10.0.5). Standard library only.
"""
from __future__ import annotations

import argparse
import csv
import fnmatch
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import defaultdict
from pathlib import Path

# The layers every board has besides copper. The copper layers come from the board itself
# (copper_layers()): a fixed list of four once sent a six-layer board out without In3 and In4
# (wl-sync docs/learnings.md, "An exporter's layer list goes stale when the board gains layers").
TECH = ["F.Paste", "B.Paste", "F.Silkscreen", "B.Silkscreen", "F.Mask", "B.Mask", "Edge.Cuts"]
# what kicad-cli names each layer's file, with Protel extensions (inner copper: gerber_name())
GERBERS = {"F.Cu": "F_Cu.gtl", "B.Cu": "B_Cu.gbl", "F.Paste": "F_Paste.gtp", "B.Paste": "B_Paste.gbp",
           "F.Silkscreen": "F_Silkscreen.gto", "B.Silkscreen": "B_Silkscreen.gbo",
           "F.Mask": "F_Mask.gts", "B.Mask": "B_Mask.gbs", "Edge.Cuts": "Edge_Cuts.gm1"}
DRILLS = ["PTH.drl", "NPTH.drl", "PTH-drl_map.gbr", "NPTH-drl_map.gbr"]
STAMP = "2000-01-01T00:00:00"    # what every write-time stamp is rewritten to
NO_MPN = "NO MPN"                # the parts map's marker for a part no source could fill



def gerber_name(layer: str) -> str:
    """What kicad-cli calls `layer`'s Gerber, after the board's name."""
    m = re.fullmatch(r"In(\d+)\.Cu", layer)
    return f"In{m.group(1)}_Cu.g{m.group(1)}" if m else GERBERS[layer]


def gerber_files(name: str, copper: list[str]) -> list[str]:
    return [f"{name}-{gerber_name(x)}" for x in copper + TECH] + [f"{name}-job.gbrjob"]


def drill_files(name: str) -> list[str]:
    return [f"{name}-{d}" for d in DRILLS]


def top_files(name: str) -> list[str]:
    return [f"{name}-gerber-jlc.zip", f"{name}-pos.csv", f"{name}-bom-jlc.csv",
            f"{name}-cpl-jlc.csv", f"{name}-sourcing-jlc.csv", f"{name}-bom-pcbway.csv",
            f"{name}-cpl-pcbway.csv"]


def expected_files(name: str, copper: list[str]) -> list[str]:
    """Every file this writes for a board named `name` with these copper layers
    (copper_layers()), relative to the output directory."""
    return sorted([f"gerber/{f}" for f in gerber_files(name, copper) + drill_files(name)]
                  + top_files(name))


class FabError(Exception):
    pass


def kicad_cli(*args: str) -> None:
    p = subprocess.run(["kicad-cli", *args], capture_output=True, text=True)
    if p.returncode != 0:
        raise FabError(f"kicad-cli {' '.join(args[:3])} failed ({p.returncode}):\n"
                       f"{p.stdout[-2000:]}{p.stderr[-2000:]}")


# ---- fixed stamps ----------------------------------------------------------------------
_STAMPS = [
    # the Gerber comment and attribute, the drill-file header, the job file
    (re.compile(r"(G04 Created by KiCad \([^)]*\) date )[0-9-]+ [0-9:]+"),
     r"\g<1>" + STAMP.replace("T", " ")),
    (re.compile(r"(TF\.CreationDate,)[^*\n]*"), r"\g<1>" + STAMP),
    (re.compile(r"(; DRILL file .* date )\S+"), r"\g<1>" + STAMP),
    (re.compile(r'("CreationDate":\s*")[^"]*(")'), r"\g<1>" + STAMP + r"\g<2>"),
]


def fix_stamps(path: Path) -> None:
    text = path.read_text()
    for pat, rep in _STAMPS:
        text = pat.sub(rep, text)
    path.write_text(text)


# ---- the board's copper ----------------------------------------------------------------
_COPPER_ROW = re.compile(r'\(\s*\d+\s+"([^"]+\.Cu)"')


def copper_layers(board_text: str) -> list[str]:
    """The copper layers the board declares, in its layer table's order. A table this cannot
    read, or one that is not F.Cu, In1.Cu to InN.Cu and B.Cu, is refused: a copper layer with
    no Gerber would be made as bare laminate, or not at all."""
    m = re.search(r"\(layers\s*\(\s*\d", board_text)
    if not m:
        raise FabError("the board has no layer table")
    depth = 0
    for tok in _TOKEN.finditer(board_text, m.start()):
        depth += {"(": 1, ")": -1}.get(tok.group(0), 0)
        if depth == 0:
            break
    have = _COPPER_ROW.findall(board_text[m.start():tok.end()])
    want = ["F.Cu"] + [f"In{i}.Cu" for i in range(1, len(have) - 1)] + ["B.Cu"]
    if len(have) < 2 or sorted(have) != sorted(want):
        raise FabError(f"the board's copper layers are {have}, not a stack this can name")
    # items on one layer only (tracks, arcs, fills): a library pad's (layers ...) list may name
    # all thirty inner layers whatever the board has
    used = set(re.findall(r'\(layer\s+"((?:F|B|In\d+)\.Cu)"\s*\)', board_text)) - set(have)
    if used:
        raise FabError(f"the board has copper on {sorted(used)}, which its layer table "
                       f"({have}) does not declare: KiCad would drop it")
    return have


def check_job_layers(job: Path, copper: list[str]) -> None:
    """KiCad's own count of the board's copper layers, from the job file it wrote, against the
    layers plotted: a second reader of the board, so a table misread here does not pass."""
    n = json.loads(job.read_text())["GeneralSpecs"]["LayerNumber"]
    if n != len(copper):
        raise FabError(f"KiCad counts {n} copper layers; this plotted {len(copper)}: {copper}")


# ---- the steps -------------------------------------------------------------------------
def gerbers(board: Path, out: Path, copper: list[str]) -> None:
    kicad_cli("pcb", "export", "gerbers", "--output", str(out) + "/", "--layers",
              ",".join(copper + TECH), "--subtract-soldermask", "--no-x2", "--no-netlist", str(board))
    for f in gerber_files(board.stem, copper):
        if not (out / f).exists():
            raise FabError(f"kicad-cli wrote no {f} (a copper layer with a name of its own, "
                           f"such as GND, is not supported: its file is named after it)")
        fix_stamps(out / f)
    check_job_layers(out / f"{board.stem}-job.gbrjob", copper)


def drills(board: Path, out: Path) -> None:
    kicad_cli("pcb", "export", "drill", "--output", str(out) + "/", "--format", "excellon",
              "--drill-origin", "absolute", "--excellon-zeros-format", "decimal",
              "--excellon-oval-format", "alternate", "--excellon-units", "mm",
              "--excellon-separate-th", "--generate-map", "--map-format", "gerberx2",
              str(board))
    for f in drill_files(board.stem):
        if not (out / f).exists():
            raise FabError(f"kicad-cli wrote no {f}")
        fix_stamps(out / f)


def zip_gerbers(gdir: Path, dest: Path, name: str, copper: list[str]) -> None:
    """The Gerbers and drill files, in a zip with fixed member times and order."""
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(gerber_files(name, copper) + drill_files(name)):
            info = zipfile.ZipInfo(f, date_time=(2000, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, (gdir / f).read_bytes())


def positions(board: Path, dest: Path) -> list[dict]:
    kicad_cli("pcb", "export", "pos", "--output", str(dest), "--format", "csv", "--units",
              "mm", "--side", "both", str(board))
    return list(csv.DictReader(io.StringIO(dest.read_text())))


def schematic_parts(sch: Path) -> list[dict]:
    """One row per placed symbol: Reference, Value, Footprint (lib:name), DNP."""
    with tempfile.TemporaryDirectory() as t:
        f = Path(t) / "bom.csv"
        kicad_cli("sch", "export", "bom", "--output", str(f), "--fields",
                  "Reference,Value,Footprint,${DNP}", "--labels",
                  "Reference,Value,Footprint,DNP", "--group-by", "", str(sch))
        return list(csv.DictReader(io.StringIO(f.read_text())))


def read_map(path: Path) -> list[dict]:
    rows = list(csv.DictReader(io.StringIO(path.read_text())))
    for r in rows:
        if r["Placement"] not in ("jlc", "hand-fit", "dnp", "no-part"):
            raise FabError(f"{path.name}: placement {r['Placement']!r} for {r['Value']!r}")
        if r.get("PCBWay", "") not in ("", "off"):
            raise FabError(f"{path.name}: PCBWay {r['PCBWay']!r} for {r['Value']!r}")
        if r.get("Substitutes", "") not in ("", "Yes", "No"):
            raise FabError(f"{path.name}: Substitutes {r['Substitutes']!r} for {r['Value']!r}")
        # a fix from wl-xshook fe8cb53: an unresolved part is never ordered by its marker
        if "PENDING" in r.get("MPN", "").upper() or r.get("Status", "").lower() == "pending":
            raise FabError(f"{path.name}: {r['Value']!r} is PENDING; write {NO_MPN!r} or a part")
    return rows


def _key(ref: str):
    m = re.match(r"([A-Za-z]+)(\d+)$", ref)
    return (m.group(1), int(m.group(2))) if m else (ref, 0)


def assign(parts: list[dict], pmap: list[dict]) -> dict[str, dict]:
    """Each reference's map row; refuses a part no row matches."""
    out, missing = {}, []
    for p in parts:
        fp = p["Footprint"].split(":", 1)[-1]
        row = next((r for r in pmap if fnmatch.fnmatchcase(p["Value"], r["Value"])
                    and fnmatch.fnmatchcase(fp, r["Footprint"])), None)
        if row is None:
            missing.append(f"{p['Reference']} ({p['Value']!r}, {fp})")
            continue
        if row["Placement"] == "dnp" and not p["DNP"]:
            raise FabError(f"{p['Reference']}: the map says DNP, the schematic fits it")
        out[p["Reference"]] = row
    if missing:
        raise FabError("no row of the parts map matches: " + "; ".join(missing))
    return out


def placement(part: dict, row: dict) -> str:
    return "dnp" if part["DNP"] else row["Placement"]


def _mpn(row: dict) -> str:
    """The row's MPN for PCBWay's files, or "" for none: an empty cell or the map's NO MPN
    marker (a fix from wl-xshook fe8cb53: the marker was otherwise ordered as if it were a part
    number). JLCPCB's files order by LCSC number and do not read it."""
    mpn = row["MPN"]
    return "" if mpn in ("", NO_MPN) or (row["Value"] == "*" and not mpn) else mpn


def jlc_mpn(row: dict) -> str:
    """The part JLCPCB places for a map row: its `JLC MPN` if set, else its MPN. The map's NO
    MPN marker is read only by PCBWay's files (_mpn()), as in wl-xshook, which writes no JLCPCB
    files."""
    return row.get("JLC MPN") or row["MPN"]


def write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    path.write_text(buf.getvalue())


def bom_cpl(parts: list[dict], pmap: list[dict], pos: list[dict], out: Path,
            name: str) -> dict:
    rows = assign(parts, pmap)
    by_ref = {p["Reference"]: p for p in parts}
    groups = defaultdict(list)       # (placement, map row index, value, footprint) -> refs
    for ref, row in rows.items():
        p = by_ref[ref]
        fp = p["Footprint"].split(":", 1)[-1]
        groups[(placement(p, row), pmap.index(row), p["Value"], fp)].append(ref)
    order = sorted(groups, key=lambda k: (_key(sorted(groups[k], key=_key)[0])))

    # JLCPCB's BOM: one line per LCSC part (wl-sync fab fix round 1). Two schematic values
    # can map to one part ("10.0k" and "10k", both C25804; two MCP23017s told apart by their
    # I2C address, both C47023): their lines are merged, the values joined by " / ".
    lines = {}                       # LCSC part -> [values, refs, footprint, MPN]
    sourcing = []
    for k in order:
        how, i, value, fp = k
        refs = sorted(groups[k], key=_key)
        r = pmap[i]
        if how == "jlc":
            # an unmatched part (an empty LCSC cell) keeps a line of its own
            line = lines.setdefault(r["LCSC Part #"] or k,
                                    [[], [], fp, "" if r["Value"] == "*" else jlc_mpn(r)])
            if line[2] != fp:
                raise FabError(f"{r['LCSC Part #']}: one part on two footprints, "
                               f"{line[2]} and {fp}")
            line[0].append(value)
            line[1] += refs
        why = r["Note"] if how != "dnp" or r["Placement"] == "dnp" else \
            "DNP in the schematic: not fitted"
        sourcing.append([",".join(refs), len(refs), value[:80], fp, how,
                         r["LCSC Part #"] if how != "no-part" else "", r["Library"],
                         r["Manufacturer"], jlc_mpn(r) if how == "jlc" else r["MPN"],
                         r["Rotation check"], why])
    bom = []
    for key, (values, refs, fp, mpn) in lines.items():
        value = " / ".join(dict.fromkeys(values))
        comment = f"{value} {mpn}" if mpn else value
        bom.append([comment, ",".join(sorted(refs, key=_key)), fp,
                    key if isinstance(key, str) else ""])
    write_csv(out / f"{name}-bom-jlc.csv", ["Comment", "Designator", "Footprint",
                                            "LCSC Part #"], bom)
    write_csv(out / f"{name}-sourcing-jlc.csv",
              ["Designators", "Qty", "Value", "Footprint", "Placement", "LCSC Part #",
               "Library", "Manufacturer", "MPN", "Rotation check", "Note"], sourcing)

    placed = {ref for row in bom for ref in row[1].split(",")}
    at = {p["Ref"]: p for p in pos}
    lost = sorted(placed - set(at), key=_key)
    if lost:
        raise FabError(f"in the BOM but not in the position file: {lost}")
    cpl = [[ref, f"{float(at[ref]['PosX']):.4f}mm", f"{float(at[ref]['PosY']):.4f}mm",
            "Top" if at[ref]["Side"] == "top" else "Bottom", f"{float(at[ref]['Rot']):g}"]
           for ref in sorted(placed, key=_key)]
    write_csv(out / f"{name}-cpl-jlc.csv", ["Designator", "Mid X", "Mid Y", "Layer",
                                            "Rotation"], cpl)
    count = defaultdict(int)
    for s in sourcing:
        count[s[4]] += s[1]
    return {"bom_lines": len(bom), "placed": len(placed), "by_placement": dict(count)}


# ---- PCBWay ------------------------------------------------------------------------------
KINDS = {"C": "Capacitor", "R": "Resistor", "L": "Inductor", "FB": "Ferrite bead",
         "D": "Diode", "F": "PTC resettable fuse", "U": "IC", "J": "Connector",
         "SW": "Switch", "Q": "Transistor",
         "JP": "Jumper", "RV": "Trimmer"}    # a fix from wl-xshook 0f58962


def footprint_types(board_text: str) -> dict[str, str]:
    """Each footprint's mounting type, "SMD" or "THT", by reference: KiCad's footprint
    attribute (smd or through_hole), else by its pads (any plated or unplated hole: THT)."""
    out = {}
    starts = [m.start() for m in re.finditer(r"^\t\(footprint ", board_text, re.M)]
    for a, b in zip(starts, starts[1:] + [len(board_text)]):
        block = board_text[a:b]
        ref = re.search(r'\(property "Reference" "([^"]*)"', block).group(1)
        attr = re.search(r"\(attr ([^)]*)\)", block)
        words = attr.group(1).split() if attr else []
        if "smd" in words:
            out[ref] = "SMD"
        elif "through_hole" in words or re.search(r"\(pad \S+ (np_)?thru_hole", block):
            out[ref] = "THT"
        else:
            out[ref] = "SMD"
    return out


_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[()]')
_LAYER = re.compile(r'\(layer\s+"([^"]+)"\s*\)')


def footprint_layers(board_text: str) -> list[str]:
    """Each footprint's own layer, in file order: the `(layer ...)` that is a direct child of
    its (footprint ...) list, wherever the file's layout puts it (a pad's, a graphic's or a
    property's layer is deeper and is not read). A footprint with none is refused. A fix
    from wl-xshook 22a401d, whose has_back_parts() had read the line after "(footprint"."""
    out = []
    for m in re.finditer(r'\(footprint\s+"', board_text):
        depth, layer = 0, None
        for tok in _TOKEN.finditer(board_text, m.start()):
            if tok.group(0) == "(":
                if depth == 1 and layer is None:
                    lm = _LAYER.match(board_text, tok.start())
                    layer = lm.group(1) if lm else None
                depth += 1
            elif tok.group(0) == ")":
                depth -= 1
                if depth == 0:
                    break
        if layer is None:
            raise FabError(f"a footprint with no layer of its own, at offset {m.start()}")
        out.append(layer)
    return out


def has_back_parts(board_text: str) -> bool:
    """True when any footprint sits on the back (footprint_layers()). wl-sync a49ee29 has no
    such function; wl-xshook's assembly drawing uses it to decide whether to draw the back,
    the next step for this module (docs/porting.md)."""
    return "B.Cu" in footprint_layers(board_text)


def pcbway(parts: list[dict], pmap: list[dict], pos: list[dict], types: dict[str, str],
           out: Path, name: str) -> dict:
    """PCBWay's turnkey BOM and its centroid (see the module docstring)."""
    rows = assign(parts, pmap)
    by_ref = {p["Reference"]: p for p in parts}
    lines: dict = {}           # (MPN, Manufacturer) or (row, value, fp) -> [refs, values, fp, row]
    off = []                   # fitted, but left off the turnkey order (the map's `PCBWay`)
    for ref in sorted(rows, key=_key):
        p, r = by_ref[ref], rows[ref]
        if placement(p, r) not in ("jlc", "hand-fit"):
            continue
        if r.get("PCBWay") == "off":
            off.append(ref)
            continue
        fp = p["Footprint"].split(":", 1)[-1]
        mpn = _mpn(r)
        k = (mpn, r["Manufacturer"]) if mpn else (pmap.index(r), p["Value"], fp)
        line = lines.setdefault(k, [[], [], fp, r])
        if line[2] != fp:
            raise FabError(f"{mpn}: one part on two footprints, {line[2]} and {fp}")
        if line[3].get("Substitutes") != r.get("Substitutes"):
            raise FabError(f"{mpn}: one part, Substitutes both Yes and No")
        if line[3].get("Spec", "") != r.get("Spec", ""):
            raise FabError(f"{mpn}: one part, two Specs: {line[3].get('Spec', '')!r} and "
                           f"{r.get('Spec', '')!r}")
        line[0].append(ref)
        if p["Value"] not in line[1]:
            line[1].append(p["Value"])
    bom, missing = [], []
    for refs, values, fp, r in sorted(lines.values(), key=lambda v: _key(v[0][0])):
        kinds = {types[x] for x in refs}
        if len(kinds) != 1:
            raise FabError(f"{refs}: SMD and THT on one line")
        prefix = re.match(r"[A-Za-z]+", refs[0]).group(0)
        sub, spec = r.get("Substitutes", ""), r.get("Spec", "")
        if sub not in ("Yes", "No"):
            raise FabError(f"{refs}: Substitutes must be Yes or No, not {sub!r}")
        if sub == "Yes" and not spec:
            raise FabError(f"{refs}: Substitutes Yes needs the Spec a substitute must meet")
        desc = f"{KINDS.get(prefix, 'Part')}, {spec or ' / '.join(values)}"
        mpn = _mpn(r)
        if not mpn:
            desc = f"NO MPN in the sources: {desc}. {r['Note']}"
            missing += refs
        bom.append([len(bom) + 1, len(refs), ",".join(refs), mpn, r["Manufacturer"], desc, fp,
                    kinds.pop(), sub])
    write_csv(out / f"{name}-bom-pcbway.csv", ["Line#", "Qty", "Designator", "MPN",
                                               "Manufacturer", "Description", "Package",
                                               "Type", "Substitutes"], bom)
    at = {p["Ref"]: p for p in pos}
    smd = sorted((x for row in bom if row[7] == "SMD" for x in row[2].split(",")), key=_key)
    lost = [x for x in smd if x not in at]
    if lost:
        raise FabError(f"in PCBWay's BOM but not in the position file: {lost}")
    cpl = [[x, f"{float(at[x]['PosX']):.4f}mm", f"{float(at[x]['PosY']):.4f}mm",
            "Top" if at[x]["Side"] == "top" else "Bottom", f"{float(at[x]['Rot']):g}"]
           for x in smd]
    write_csv(out / f"{name}-cpl-pcbway.csv", ["Designator", "Mid X", "Mid Y", "Layer",
                                               "Rotation"], cpl)
    return {"pcbway_lines": len(bom), "pcbway_parts": sum(r[1] for r in bom),
            "pcbway_smd": len(smd), "pcbway_no_mpn": missing, "pcbway_off": off}


def export(board: Path, sch: Path, out: Path, parts_map: Path) -> dict:
    """Every output (the module docstring) for `board`, named after its stem."""
    board, out = Path(board), Path(out)
    name = board.stem
    out.mkdir(parents=True, exist_ok=True)
    for f in top_files(name):               # a failed run must leave no old zip to send
        (out / f).unlink(missing_ok=True)
    copper = copper_layers(board.read_text())
    gdir = out / "gerber"
    if gdir.exists():
        shutil.rmtree(gdir)
    gdir.mkdir()
    gerbers(board, gdir, copper)
    drills(board, gdir)
    extra = sorted(set(f.name for f in gdir.iterdir())
                   - set(gerber_files(name, copper) + drill_files(name)))
    if extra:
        raise FabError(f"unexpected files from kicad-cli: {extra}")
    zip_gerbers(gdir, out / f"{name}-gerber-jlc.zip", name, copper)
    pos = positions(board, out / f"{name}-pos.csv")
    parts, pmap = schematic_parts(sch), read_map(parts_map)
    summary = bom_cpl(parts, pmap, pos, out, name)
    summary["copper"] = copper
    summary.update(pcbway(parts, pmap, pos, footprint_types(board.read_text()), out, name))
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--board", type=Path, required=True)
    ap.add_argument("--schematic", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--parts", type=Path, required=True, help="the parts map (CSV)")
    a = ap.parse_args(argv)
    try:
        s = export(a.board, a.schematic, a.out, a.parts)
    except FabError as e:
        print(f"FAILED: {e}")
        return 1
    print(f"wrote {len(expected_files(a.board.stem, s['copper']))} files into {a.out}, copper "
          f"{', '.join(s['copper'])}: {s['bom_lines']} BOM lines, "
          f"{s['placed']} parts placed by JLCPCB; by placement {s['by_placement']}; PCBWay: "
          f"{s['pcbway_lines']} lines, {s['pcbway_parts']} parts ({s['pcbway_smd']} SMD), "
          f"no MPN: {','.join(s['pcbway_no_mpn']) or 'none'}; off the turnkey order: "
          f"{','.join(s['pcbway_off']) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
