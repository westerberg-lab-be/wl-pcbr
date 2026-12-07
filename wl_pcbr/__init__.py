"""wl-pcbr: the Westerberg lab's PCB design engine.

    kicad_sch, kicad_pcb, silk_art   generate KiCad schematics and boards from Python
    export_fab                       fabrication and assembly outputs, through kicad-cli
    zone_fill                        deterministic zone filling (KiCad's Python)
    route/                           the router: rules, grid, search, negotiation, board I/O
    driver                           the route-file protocol: build | route N
    count_drc                        counts that compare router outputs (KiCad's Python)
    kicad                            where KiCad's Python is, and how this package reaches it

Moved from wl-sync a49ee29 (README.md has the module map and what came from where). This
file imports nothing, so that KiCad's bundled Python can import any submodule that does
not need numpy.
"""
__version__ = "0.0.0"
