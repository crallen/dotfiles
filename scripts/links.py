#!/usr/bin/env python3
"""Check and repair the symlinks wiring the agent-suite submodule into the Stow packages.

The packages hold no suite content of their own — every agent, skill, command, and
index document is a symlink into `agent-suite/`. Two shapes exist:

  whole-directory  claude and antigravity link a directory (or file)
                   in one hop, so a skill added upstream is live with no action here
  per-skill        codex links each skill individually, because ~/.codex/skills is
                   Codex's own directory and holds its bundled .system set

The per-skill shape is the one that drifts: a skill shared to codex upstream needs a
matching link here, and the suite's own validator cannot see this repo.

    scripts/links.py            check the package links, the live entries under ~,
                                and settings; exit 1 on any problem
    scripts/links.py --relink   reconcile the package links only: create what is missing,
                                fix what points wrong (only when every source and package
                                directory checks out); restow afterwards
    scripts/links.py --live     check only the live entries under ~, after restowing
    scripts/links.py -q         only problems and the summary

--packages "<names>" selects the harnesses whose live entries are checked; other
names in it are ignored. Without it, packages.local decides, then all three.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(
    subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
)

SUITE = "agent-suite"

# Links whose target never changes. Relative, so they resolve on any machine.
FIXED: list[tuple[str, str]] = [
    ("claude/.claude/agents",              f"../../{SUITE}/platforms/claude/agents"),
    ("claude/.claude/skills",              f"../../{SUITE}/skills"),
    ("claude/.claude/CLAUDE.md",           f"../../{SUITE}/platforms/claude/CLAUDE.md"),
    ("codex/.codex/AGENTS.md",             f"../../{SUITE}/platforms/codex/AGENTS.md"),
    ("antigravity/.gemini/config/AGENTS.md", f"../../../{SUITE}/platforms/antigravity/AGENTS.md"),
    ("antigravity/.gemini/config/skills",    f"../../../{SUITE}/platforms/antigravity/skills"),
    ("antigravity/.gemini/config/hooks.json", f"../../../{SUITE}/platforms/antigravity/hooks.json"),
    ("antigravity/.gemini/config/hooks",     f"../../../{SUITE}/platforms/antigravity/hooks"),
]

# The harness packages holding suite links, and the real directories under ~ that
# each harness owns. A root that is itself a symlink is a folded stow layout.
HARNESSES = ("antigravity", "claude", "codex")
HARNESS_ROOTS = {
    "antigravity": (".gemini", ".gemini/config"),
    "claude": (".claude",),
    "codex": (".codex", ".codex/skills"),
}

SETTINGS = "claude/.claude/settings.json"
SETTINGS_SEED = f"{SUITE}/platforms/claude/settings.json.example"

CODEX_PKG = "codex/.codex/skills"
CODEX_SRC = f"{SUITE}/platforms/codex/skills"

problems: list[str] = []


def fail(msg: str) -> None:
    problems.append(msg)


def codex_expected() -> list[tuple[str, str]] | None:
    """One link per skill the suite shares with codex.

    None means the inventory is missing, so nothing can be judged stray; an empty
    list means the suite's codex directory exists and shares no skills.
    """
    src = ROOT / CODEX_SRC
    if not src.is_dir() or not within(src, ROOT / SUITE):
        fail(f"{CODEX_SRC} is missing — is the submodule checked out?")
        return None
    return [
        (f"{CODEX_PKG}/{d.name}", f"../../../{CODEX_SRC}/{d.name}")
        for d in sorted(src.iterdir())
        if d.is_dir() or d.is_symlink()
    ]


def within(path: Path, root: Path) -> bool:
    """Whether path, fully resolved, is root or lies under it."""
    target, base = path.resolve(), root.resolve()
    return target == base or base in target.parents


def suite_path(rel: str, target: str) -> str | None:
    """Where a package link's literal target lands, if that is inside the suite.

    This is the legacy mapping: a relative target that, read from the link's own
    directory without following anything, names a path under agent-suite/. An
    absolute target or one landing anywhere else is not ours to change.
    """
    if os.path.isabs(target):
        return None
    landed = os.path.normpath(os.path.join(os.path.dirname(rel), target))
    return landed if landed.startswith(f"{SUITE}/") else None


def source_problems(expected: list[tuple[str, str]]) -> list[str]:
    """Reasons the suite cannot back the expected links; empty when it can."""
    suite = ROOT / SUITE
    if suite.is_symlink() or not suite.is_dir():
        return [f"{SUITE} is not a directory in the repo — is the submodule checked out?"]
    found = []
    for rel, want in expected:
        landed = suite_path(rel, want)
        src = ROOT / landed if landed else None
        if src is None or not src.exists() or not within(src, suite):
            found.append(f"{rel}: source {want} is missing or leaves {SUITE}")
    return found


def directory_problem(rel_dir: str) -> str | None:
    """Why a package directory is unsafe to write in, if it is.

    It and each of its ancestors must be a real directory, or absent and so created
    as one; otherwise a write could land outside the repo through a redirect.
    """
    parts = Path(rel_dir).parts
    for i in range(1, len(parts) + 1):
        ancestor = ROOT.joinpath(*parts[:i])
        shown = ancestor.relative_to(ROOT)
        if ancestor.is_symlink():
            return f"{shown} is a symlink, not a real directory"
        if ancestor.exists() and not ancestor.is_dir():
            return f"{shown} is not a directory"
    return None


def inspect(rel: str, want: str) -> str:
    """Classify one expected link: ok, or the reason it is not."""
    p = ROOT / rel
    if not p.is_symlink():
        return "missing" if not p.exists() else "not a symlink"
    got = os.readlink(p)
    if got != want:
        return f"points at {got}"
    if not p.resolve().exists():
        return f"dangling -> {want}"
    return "ok"


def repair(rel: str, want: str, state: str) -> str:
    p = ROOT / rel
    if state == "not a symlink":
        return "refused: a real file or directory is in the way"
    if p.is_symlink() and suite_path(rel, os.readlink(p)) is None:
        return f"refused: it points outside {SUITE} at {os.readlink(p)}"
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_symlink():
        p.unlink()
    p.symlink_to(want)
    return "relinked" if state != "missing" else "created"


def stray_codex_links(expected: set[str]) -> tuple[list[Path], list[Path]]:
    """Links under the codex package with no counterpart upstream.

    Returns (stray, foreign): stray links follow the legacy mapping into the suite
    and may be removed; foreign ones point elsewhere and are left alone.
    """
    pkg = ROOT / CODEX_PKG
    if not pkg.is_dir():
        return [], []
    stray, foreign = [], []
    for d in sorted(pkg.iterdir()):
        rel = f"{CODEX_PKG}/{d.name}"
        if not d.is_symlink() or rel in expected:
            continue
        (stray if suite_path(rel, os.readlink(d)) else foreign).append(d)
    return stray, foreign


def selected_harnesses(packages: str | None) -> list[str]:
    """The harnesses to verify: --packages, else packages.local, else all three."""
    if packages is None:
        local = ROOT / "packages.local"
        packages = local.read_text() if local.is_file() else " ".join(HARNESSES)
    chosen = set(packages.split())
    return [h for h in HARNESSES if h in chosen]


def check_live(expected: list[tuple[str, str]], harnesses: list[str], quiet: bool) -> int:
    """Confirm every selected harness entry under ~ resolves to exactly its suite source.

    Each package link <pkg>/<path> has a live counterpart at ~/<path>. Resolving it
    follows stow's link, the package link and any folded harness root alike, so a
    legacy layout where ~/.codex itself links into the package is still verified
    entry by entry. Returns the number of entries checked.
    """
    home = Path.home()
    for harness in harnesses:
        for rel in HARNESS_ROOTS[harness]:
            root = home / rel
            if root.is_symlink() and not quiet:
                print(f"  note  ~/{rel} is a folded stow link -> {os.readlink(root)}; "
                      f"entries are verified through it")
    checked = 0
    for rel, want in expected:
        pkg, _, dest = rel.partition("/")
        if pkg not in harnesses:
            continue
        checked += 1
        live, shown = home / dest, f"~/{dest}"
        source = (ROOT / os.path.normpath(os.path.join(os.path.dirname(rel), want))).resolve()
        if not live.exists() and not live.is_symlink():
            fail(f"{shown}: missing")
            continue
        target = live.resolve()
        if not target.exists():
            fail(f"{shown}: dangles")
        elif target != source:
            fail(f"{shown}: resolves to {display(target)}, expected {display(source)}")
        elif not quiet:
            print(f"  ok    {shown}")
    return checked


def display(path: Path) -> str:
    """A path relative to the repo when it lies inside, else absolute."""
    return str(path.relative_to(ROOT.resolve())) if within(path, ROOT) else str(path)


def hook_commands(settings: dict) -> set[tuple[str, str, str]]:
    """Every hook as (event, matcher, command), so two files compare as sets."""
    return {
        (event, group.get("matcher", ""), hook.get("command", ""))
        for event, groups in settings.get("hooks", {}).items()
        for group in groups
        for hook in group.get("hooks", [])
    }


def check_settings(harnesses: list[str], quiet: bool) -> None:
    """The gitignored settings file exists and carries every deny rule and hook the example has.

    Stow says nothing when the file is missing, and the deny list guarding .env
    files and private keys goes missing with it. make install seeds the file only
    when it is absent, so a rule or hook added to the example later never reaches
    a machine that already has one. Other keys are machine-local by design and
    are not compared.
    """
    if "claude" not in harnesses:
        if not quiet:
            print("  --    settings     claude not selected")
        return
    live, seed = ROOT / SETTINGS, ROOT / SETTINGS_SEED
    if not live.is_file():
        fail(f"{SETTINGS} is missing — run 'make seed-settings'")
        return
    try:
        live_json = json.loads(live.read_text())
        seed_json = json.loads(seed.read_text())
    except (json.JSONDecodeError, OSError) as e:
        fail(f"could not read settings: {e}")
        return
    live_deny = set(live_json.get("permissions", {}).get("deny", []))
    seed_deny = set(seed_json.get("permissions", {}).get("deny", []))
    missing = sorted(seed_deny - live_deny)
    for rule in missing:
        fail(f"{SETTINGS}: deny rule {rule!r} from the suite example is absent")
    seed_hooks = hook_commands(seed_json)
    missing_hooks = sorted(seed_hooks - hook_commands(live_json))
    for event, matcher, _ in missing_hooks:
        fail(f"{SETTINGS}: {event} hook for {matcher!r} from the suite example is absent "
             f"or differs; copy it from {SETTINGS_SEED}")
    if not missing and not missing_hooks and not quiet:
        print(f"  ok    settings     {SETTINGS} carries all {len(seed_deny)} example deny rules "
              f"and {len(seed_hooks)} example hook{'' if len(seed_hooks) == 1 else 's'}")


def reconcile(expected: list[tuple[str, str]], codex: list | None,
              relink: bool, quiet: bool) -> int:
    """Check the package links, repairing them when relink is set; returns the changes made."""
    # Everything the repair could write under or read from is validated before the
    # first change; any doubt and --relink changes nothing at all.
    unsafe = {d: directory_problem(d)
              for d in {str(Path(rel).parent) for rel, _ in expected} | {CODEX_PKG}}
    blocked = source_problems(expected)
    blocked += sorted({f"{why}; refusing to write under it" for why in unsafe.values() if why})
    for why in blocked:
        fail(why)
    mutate = relink and not blocked and codex is not None
    if relink and not mutate:
        fail("refusing to relink: the suite sources or package directories are not "
             "safe to act on, so nothing was changed")

    acted = 0
    for rel, want in expected:
        if unsafe[str(Path(rel).parent)]:
            continue
        state = inspect(rel, want)
        if state == "ok":
            if not quiet:
                print(f"  ok    {rel}")
            continue
        if mutate:
            outcome = repair(rel, want, state)
            if outcome.startswith("refused"):
                fail(f"{rel}: {outcome}")
            else:
                print(f"  {outcome:<5} {rel}")
                acted += 1
        else:
            fail(f"{rel}: {state}")

    stray, foreign = ([], []) if codex is None or unsafe[CODEX_PKG] \
        else stray_codex_links({rel for rel, _ in expected})
    for link in stray:
        rel = link.relative_to(ROOT)
        if mutate:
            link.unlink()
            print(f"  removed {rel} (no longer shared upstream)")
            acted += 1
        else:
            fail(f"{rel}: linked here but not shared by the suite")
    for link in foreign:
        if not quiet:
            print(f"  --    {link.relative_to(ROOT)} points outside {SUITE}; left alone")
    return acted


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check and repair the agent-suite links in the Stow packages.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--relink", action="store_true",
                      help="reconcile the package links only")
    mode.add_argument("--live", action="store_true",
                      help="verify only the live entries under ~")
    parser.add_argument("--packages", metavar="NAMES",
                        help="space-separated package selection for the live check")
    parser.add_argument("-q", "--quiet", action="store_true")
    args = parser.parse_args()
    quiet = args.quiet

    codex = codex_expected()
    expected = FIXED + (codex or [])
    harnesses = selected_harnesses(args.packages)

    acted = 0
    if not args.live:
        print(f"{'relinking' if args.relink else 'checking'} {len(expected)} suite links "
              f"({len(FIXED)} whole-directory, {len(expected) - len(FIXED)} codex skills)\n")
        acted = reconcile(expected, codex, args.relink, quiet)
    checked = 0
    if not args.relink:
        if not args.live:
            print()
        print(f"verifying live entries for {' '.join(harnesses) or 'no selected harness'}\n")
        checked = check_live(expected, harnesses, quiet)
    if not args.relink and not args.live:
        check_settings(harnesses, quiet)

    if problems:
        print("\nproblems:")
        for p in problems:
            print(f"  - {p}")
        hint = "" if args.relink else "\nRun `make relink` to repair what it can."
        print(f"\n{len(problems)} problem(s).{hint}")
        return 1
    if args.live:
        print(f"\nall {checked} live entries good.")
        return 0
    print(f"\nall {len(expected)} links good{f'; {acted} changed' if acted else ''}"
          f"{f', {checked} live entries good' if checked else ''}.")
    if acted:
        print("Run `make relink` or `stow --restow codex` so the new links reach ~.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
