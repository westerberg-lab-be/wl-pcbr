## When you change what this package needs, or where it runs

Update `wl.yaml` in this repository, then run:

    pip install git+https://github.com/westerberg-lab-be/wl-manifest.git && wl-check

`wl-check` reads only this repository's manifest and fails only on this
repository's faults. It never reads another package, and once installed it
never touches the network — the install is the only step that does.

`wl-manifest` is public, so it needs no credential. It is not on PyPI, and that
name is unclaimed, so `pip install wl-manifest` installs something else.

The moments that require an edit:

| You changed | Update |
|---|---|
| a dependency on software the lab does not write | `third_party` |
| a dependency on another `wl-*` package | `requires` |
| where this software is deployed | `runs_on` |
| what a developer needs in order to work on it | `builds_on` |
| the package's stage, or what it is doing now | `lifecycle`, `status` |

`requires` is the only place an edge between two lab packages is written down
where the other package can see it. The dependency itself lives in
`pyproject.toml`, which nothing outside your repository reads.

A pinned version needs a `why`. The constraint is recoverable from the code;
the reason it exists is not, and it is the only part a future reader cannot
reconstruct.

`wlo stack <machine-class>` builds a real workstation from `runs_on`,
`builds_on` and `third_party` across every package, so a wrong line here puts
wrong software on a real machine. One of the eight original manifests declared
tools its own specs said the repository does not use.

## Before you write a claim about another repository

Open that repository's own documents and read the passage you are relying on.

Every falsehood found while building the registry came from not doing this: a
status copied from a checkpoint that had gone stale, three tool dependencies
read out of a paragraph describing the manual process a tool replaces, a
quotation that appears in no source. A green test suite caught none of them.

## What the lab already learned

Other sessions have paid for lessons and built tools you may be about to rebuild.
**Before starting work in a domain**, run `wlo learn <topic>` (`wlo learn` alone
lists the topics) and read what it points to. How to get `wlo` is in the
paragraph below.

**When you pay for a lesson**, write it in this repository's learnings file, in
the same commit, and declare the file under `learnings:` in `wl.yaml`.
**When you copy a tool from another repository**, declare it under `tools:` with
`forked_from`, at the full sha you copied. **When you carry a fix into a fork, or
decide not to**, move `forked_from.commit` to the commit you reconciled with.
**When you fix a tool here**, `wlo forks` compares against `origin/main`, so it
shows nothing until the fix is there. Once the fix is on `origin/main`, run
`wlo forks --of <this slug>`; every fork listed under the tool you fixed needs
the fix carried, or a decision recorded by moving its `forked_from.commit`.

For anything beyond this repository — what a package is called elsewhere, what
a machine class needs, which `wl-*` names resolve to nothing — use a
`wl-orchestrator` checkout (`pip install -e ".[dev]"`, editable matters):

    wlo show <slug>     what a package is, and what it is called elsewhere
    wlo stack dws       what a workstation needs, and why
    wlo host <name>     what one machine needs, from wl-stack's hosts.yaml
    wlo reconcile       wl-* names in the lab's docs that resolve to nothing
    wlo check .         this repository's manifest, from an orchestrator checkout
    wlo dependents <s>  who breaks if <s> changes what it publishes
    wlo learn [topic]   what the lab already learned about a topic
    wlo forks [--of s]  copies of a tool that are behind their original

Its `docs/known-gaps.md` records what is known broken; `docs/superpowers/specs/`
holds the design and the reasoning.

## This repository

wl-pcbr is the one original of the lab's PCB tools; other repositories import it or
hold declared forks of it (docs/porting.md). Two Pythons run it: the engine (numpy) in an
ordinary Python, and everything that imports `pcbnew` in KiCad's bundled Python 3.9
(README, "Two Pythons"). A module on the KiCad side must stay importable under 3.9 and
without numpy. Run the tests under both before claiming they pass.

Some identifiers still say `wl-sync` (the obstacle and stamp schema names, the uuid seed
namespace in kicad_pcb.py, the labels inside `rules_digest`). They are format constants,
kept so that wl-sync's committed boards and route files stay byte-identical when it
switches to this package; docs/v0-report.md lists them. Do not rename one without
rebuilding every board that records it.
