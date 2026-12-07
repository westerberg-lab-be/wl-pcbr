"""KiCad's bundled Python, and how this package's pcbnew modules run in it.

Everything here that imports `pcbnew` (route/board_io.py, route/plane_necks.py's main,
zone_fill.py, count_drc.count) runs only in the Python that ships inside KiCad: KiCad
10.0.5's is Python 3.9, with no numpy. The engine runs in an ordinary Python with numpy and
calls those modules in a subprocess, `python -m wl_pcbr.<module>`. That boundary is the
same one wl-sync's driver kept (hardware/gen/route_breakout.py at a49ee29); this module is
the one place that knows where the other Python is.

`KICAD_PY` is KiCad's Python: $WL_KICAD_PYTHON, or the macOS application bundle's (the
lab's workstations). `run_module()` runs one of this package's modules in it with only
this package on PYTHONPATH: a directory holding a single link, `wl_pcbr`, to this package.
Pointing PYTHONPATH at the package's own parent would, for a pip install, put the other
Python's whole site-packages ahead of KiCad's standard library.
"""
from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

KICAD_PY = Path(os.environ.get(
    "WL_KICAD_PYTHON",
    "/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/"
    "bin/python3"))
PACKAGE = Path(__file__).resolve().parent

_SHIM: Path | None = None


def pythonpath() -> str:
    """A directory whose only entry is a link named `wl_pcbr` to this package."""
    global _SHIM
    if _SHIM is None or not (_SHIM / "wl_pcbr").exists():
        d = Path(tempfile.mkdtemp(prefix="wl-pcbr-kicad-"))
        (d / "wl_pcbr").symlink_to(PACKAGE, target_is_directory=True)
        atexit.register(shutil.rmtree, d, True)
        _SHIM = d
    return str(_SHIM)


def run_module(module: str, *args: str, cwd: Path | str | None = None,
               timeout: float | None = None) -> subprocess.CompletedProcess:
    """`KICAD_PY -m <module> args...`, with this package importable; output captured."""
    return subprocess.run([str(KICAD_PY), "-m", module, *args], cwd=cwd, capture_output=True,
                          text=True, timeout=timeout,
                          env={**os.environ, "PYTHONPATH": pythonpath()})


def available() -> bool:
    """KiCad's Python is where KICAD_PY says, and kicad-cli is on PATH."""
    return KICAD_PY.exists() and shutil.which("kicad-cli") is not None
