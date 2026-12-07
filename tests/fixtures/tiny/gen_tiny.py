"""The tiny board: a synthetic four-layer project for wl-pcbr's tests.

    python gen_tiny.py --out DIR [--sch] [--nudge MM]

Writes DIR/tiny.kicad_pcb, placed with wl_pcbr.kicad_pcb from KiCad's stock footprints
(uuids seeded, so the same call gives the same bytes), and copies tiny.kicad_pro and
tiny.kicad_dru beside it from this file's own directory, or from --rules DIR. With --sch it
also writes DIR/tiny.kicad_sch, the same parts as a schematic (wl_pcbr.kicad_sch: stock
symbols, connectivity by global label). --nudge moves R4 right by MM, so a test can change
the placement.

It is the routing driver's `place` command in the driver's tests, as a board's own
generator is in a real project (wl-sync's is gen_breakout_pcb.py). Its nets: SIG_A (R1, R2),
SIG_B (R1, R4, J1), GND (R2, R3, J1), PANEL_1 (R3, R4); a mounting hole H1, and one rule
area, ko_test, on F.Cu and In1.Cu.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from wl_pcbr import kicad_pcb, kicad_sch

HERE = Path(__file__).resolve().parent
NAME = "tiny"
W, H = 40.0, 30.0
R0603 = ("Resistor_SMD", "R_0603_1608Metric")
HDR = ("Connector_PinHeader_2.54mm", "PinHeader_1x02_P2.54mm_Vertical")
HOLE = ("MountingHole", "MountingHole_3.2mm_M3")
# ref -> (footprint, value, x, y, rot, {pad: net}, (symbol lib, symbol))
PARTS = {
    "R1": (R0603, "10k", 10.0, 10.0, 0, {"1": "SIG_A", "2": "SIG_B"}, ("Device", "R")),
    "R2": (R0603, "10k", 30.0, 10.0, 0, {"1": "SIG_A", "2": "GND"}, ("Device", "R")),
    "R3": (R0603, "1k", 10.0, 20.0, 0, {"1": "PANEL_1", "2": "GND"}, ("Device", "R")),
    "R4": (R0603, "1k", 30.0, 20.0, 0, {"1": "PANEL_1", "2": "SIG_B"}, ("Device", "R")),
    "J1": (HDR, "Conn_01x02", 20.0, 24.0, 90, {"1": "SIG_B", "2": "GND"},
           ("Connector_Generic", "Conn_01x02")),
}


def board(nudge: float = 0.0) -> str:
    kicad_pcb.seed_uuids(NAME)
    b = kicad_pcb.Board(NAME, W, H, sch_filename=f"{NAME}.kicad_sch", copper_layers=4)
    for ref, (fp, value, x, y, rot, nets, _sym) in PARTS.items():
        if ref == "R4":
            x += nudge
        b.place(*fp, ref, value, x, y, rot, pad_nets=nets)
    b.place(*HOLE, "H1", "MountingHole", 4.0, 4.0, board_only=True)
    b.edge_rect(0.0, 0.0, W, H)
    b.keepout_rect(14.0, 2.0, 16.0, 6.0, "ko_test", layers=("F.Cu", "In1.Cu"))
    text = b.render()
    kicad_pcb.seed_uuids(None)
    return text


def schematic() -> str:
    """The same parts as a flat schematic: each pin carries a global label of its net."""
    s = kicad_sch.Sch(NAME)
    for k, (ref, (fp, value, _x, _y, _rot, nets, sym)) in enumerate(PARTS.items()):
        x, y = 50.8 + 25.4 * k, 50.8
        pins = s.place(*sym, ref, value, x, y, footprint=f"{fp[0]}:{fp[1]}")
        for num, pin in pins.items():
            px, py = kicad_sch.pin_pos(x, y, pin)
            s.label(nets[num], px, py)
    return s.render()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--rules", type=Path, default=HERE,
                    help="where tiny.kicad_pro and tiny.kicad_dru are copied from")
    ap.add_argument("--sch", action="store_true")
    ap.add_argument("--nudge", type=float, default=0.0)
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / f"{NAME}.kicad_pcb").write_text(board(a.nudge))
    for ext in ("kicad_pro", "kicad_dru"):
        src = a.rules / f"{NAME}.{ext}"
        if src.resolve() != (a.out / src.name).resolve():
            shutil.copyfile(src, a.out / src.name)
    if a.sch:
        (a.out / f"{NAME}.kicad_sch").write_text(schematic())
    return 0


if __name__ == "__main__":
    sys.exit(main())
