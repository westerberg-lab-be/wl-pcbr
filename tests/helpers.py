"""Shared pieces of wl-pcbr's tests: the KiCad gate, the synthetic fixtures, and the obstacle
schema builders that wl-sync's tests/hardware/test_route_engine.py defined (at a49ee29).

Every fixture is synthetic: the tiny board (fixtures/tiny/: gen_tiny.py, tiny.kicad_pro,
tiny.kicad_dru) and boards built in code. No test reads another repository's board.

`needs_kicad` follows wl-sync's pattern (tests/hardware/test_route_breakout.py: skip unless
KiCad 10's bundled Python and kicad-cli are both there), so CI, which has neither, skips
those tests and runs the rest.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from wl_pcbr import kicad as wk

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
TINY = FIXTURES / "tiny"
KICAD_PY = wk.KICAD_PY

needs_kicad = pytest.mark.skipif(
    not wk.available(), reason="needs KiCad 10's bundled Python and kicad-cli")

# the tiny rule set's outer-layer clearance rule that names nets on its A side, as the
# breakout's N-13 does: Rules.nets_named_by(PANEL_RULE)
PANEL_RULE = "C-2 "


def tiny_rules():
    from wl_pcbr.route.rules import Rules
    return Rules.load(TINY, "tiny")


def kicad(code: str, *args: str, timeout: float = 600) -> str:
    """Run `code` in KiCad's Python with `args` as sys.argv[1:] and wl_pcbr importable;
    its stdout."""
    p = subprocess.run([str(KICAD_PY), "-c", code, *args], capture_output=True, text=True,
                       timeout=timeout, env={**os.environ, "PYTHONPATH": wk.pythonpath()})
    assert p.returncode == 0, p.stderr[-3000:]
    return p.stdout


def gen_tiny(out: Path, *args: str) -> Path:
    """The tiny board (and with "--sch", its schematic) written into `out`."""
    p = subprocess.run([sys.executable, str(TINY / "gen_tiny.py"), "--out", str(out), *args],
                       capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(REPO)})
    assert p.returncode == 0, p.stdout + p.stderr
    return out / "tiny.kicad_pcb"


# ---- the obstacle schema (route/stage.py's OBSTACLES_SCHEMA), built by hand ---------------
def rect(cx, cy, w, h):
    return [[cx - w / 2, cy - h / 2], [cx + w / 2, cy - h / 2],
            [cx + w / 2, cy + h / 2], [cx - w / 2, cy + h / 2]]


def pad(ref, num, net, cx, cy, w=1.0, h=1.0, layers=("F.Cu",), smd=True):
    return {"ref": ref, "num": num, "net": net, "layers": list(layers), "smd": smd,
            "at": [cx, cy], "polygon": rect(cx, cy, w, h)}


def obstacles(pads=(), keepouts=(), holes=(), tracks=(), vias=()):
    """A 40 x 20 mm board, origin at its corner, with the given items. Its design block is
    the rule files' own board-level values, as extract() would read them from pcbnew."""
    from wl_pcbr.route.stage import DESIGN_KEYS
    board = tiny_rules().board
    return {"schema": "wl-sync-route-obstacles", "version": 1, "units": "mm",
            "board": "fixture", "placement_sha256": "0" * 64,
            "design": {k: board[k] for k in DESIGN_KEYS},
            "layers": ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"],
            "outline": {"outer": rect(20, 10, 40, 20), "holes": []},
            "pads": list(pads), "holes": list(holes), "keepouts": list(keepouts),
            "tracks": list(tracks), "vias": list(vias)}


def grid_for(obs, rules):
    from wl_pcbr.route import Grid
    g = Grid((0.0, 0.0, 40.0, 20.0), rules=rules)
    g.add_obstacles(obs)
    return g


def copy_tree(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return dst
