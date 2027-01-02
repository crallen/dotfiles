#!/usr/bin/env python3
"""Characterization tests for the legacy suite wiring: scripts/links.py and the Makefile.

Every test builds a disposable dotfiles root (a fresh Git repository holding copies of
links.py, the Makefile, and .stowrc), a synthetic agent-suite tree in place of the
submodule, and a disposable HOME. Nothing touches this checkout or the real home.

The failures described in the spec's "Context and ownership" section were first pinned
here as known defects, then flipped into tests of the fixed behavior.

    python3 scripts/test_links.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

SUITE_FILES = {
    "platforms/claude/CLAUDE.md": "# claude index\n",
    "platforms/claude/agents/reviewer.md": "# agent\n",
    "platforms/claude/settings.json.example": json.dumps(
        {"permissions": {"deny": ["Read(./.env)"]}}
    ),
    "platforms/codex/AGENTS.md": "# codex index\n",
    "platforms/codex/skills/alpha/SKILL.md": "# alpha\n",
    "platforms/codex/skills/beta/SKILL.md": "# beta\n",
    "platforms/antigravity/AGENTS.md": "# antigravity index\n",
    "platforms/antigravity/skills/alpha/SKILL.md": "# alpha\n",
    "platforms/antigravity/hooks.json": "{}\n",
    "platforms/antigravity/hooks/noop.sh": "#!/bin/sh\n",
    "skills/alpha/SKILL.md": "# alpha\n",
}

# The package links the real repo tracks, as (package path, target).
PACKAGE_LINKS = [
    ("claude/.claude/agents", "../../agent-suite/platforms/claude/agents"),
    ("claude/.claude/skills", "../../agent-suite/skills"),
    ("claude/.claude/CLAUDE.md", "../../agent-suite/platforms/claude/CLAUDE.md"),
    ("codex/.codex/AGENTS.md", "../../agent-suite/platforms/codex/AGENTS.md"),
    ("codex/.codex/skills/alpha", "../../../agent-suite/platforms/codex/skills/alpha"),
    ("codex/.codex/skills/beta", "../../../agent-suite/platforms/codex/skills/beta"),
    ("antigravity/.gemini/config/AGENTS.md", "../../../agent-suite/platforms/antigravity/AGENTS.md"),
    ("antigravity/.gemini/config/skills", "../../../agent-suite/platforms/antigravity/skills"),
    ("antigravity/.gemini/config/hooks.json", "../../../agent-suite/platforms/antigravity/hooks.json"),
    ("antigravity/.gemini/config/hooks", "../../../agent-suite/platforms/antigravity/hooks"),
]

HAS_STOW = shutil.which("stow") is not None
HAS_MAKE = shutil.which("make") is not None


class DotfilesSandbox:
    """A disposable dotfiles root plus home, wired the way a healthy machine is."""

    def __init__(self, tmp: Path) -> None:
        self.root = tmp / "dotfiles"
        self.home = tmp / "home"
        self.root.mkdir()
        self.home.mkdir()
        self.env = self._isolated_env(tmp)
        self._git("init", "-q")
        (self.root / "scripts").mkdir()
        shutil.copy2(REPO / "scripts/links.py", self.root / "scripts/links.py")
        shutil.copy2(REPO / "Makefile", self.root / "Makefile")
        shutil.copy2(REPO / ".stowrc", self.root / ".stowrc")
        self.write_suite()
        for rel, target in PACKAGE_LINKS:
            link = self.root / rel
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
        seed = self.root / "agent-suite/platforms/claude/settings.json.example"
        shutil.copy(seed, self.root / "claude/.claude/settings.json")

    def _isolated_env(self, tmp: Path) -> dict[str, str]:
        env = {
            k: v for k, v in os.environ.items()
            if not k.startswith(("GIT_", "XDG_", "MAKE")) and k not in ("MFLAGS", "STOW_DIR", "PACKAGES", "STOW_PKGS")
        }
        env.update(
            HOME=str(self.home),
            XDG_CONFIG_HOME=str(self.home / ".config"),
            XDG_DATA_HOME=str(self.home / ".local/share"),
            XDG_STATE_HOME=str(self.home / ".local/state"),
            XDG_CACHE_HOME=str(self.home / ".cache"),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        return env

    def _git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True)

    def write_suite(self) -> None:
        for rel, body in SUITE_FILES.items():
            path = self.root / "agent-suite" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)

    def link_home(self, rel: str, package_rel: str) -> None:
        """Stand in for stow: link ~/<rel> to <root>/<package_rel>."""
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(self.root / package_rel)

    def stow_by_hand(self, codex_skills: tuple[str, ...] = ("alpha", "beta")) -> None:
        """The live entries a healthy machine has, without needing stow installed."""
        self.link_home(".claude/skills", "claude/.claude/skills")
        self.link_home(".claude/agents", "claude/.claude/agents")
        self.link_home(".claude/CLAUDE.md", "claude/.claude/CLAUDE.md")
        self.link_home(".claude/settings.json", "claude/.claude/settings.json")
        for entry in ("AGENTS.md", "skills", "hooks.json", "hooks"):
            self.link_home(f".gemini/config/{entry}", f"antigravity/.gemini/config/{entry}")
        self.link_home(".codex/AGENTS.md", "codex/.codex/AGENTS.md")
        (self.home / ".codex/skills").mkdir(parents=True, exist_ok=True)
        for name in codex_skills:
            self.link_home(f".codex/skills/{name}", f"codex/.codex/skills/{name}")

    def shim(self, name: str, body: str) -> None:
        """Put a stand-in for a command first on this sandbox's PATH."""
        bin_dir = self.root.parent / "bin"
        bin_dir.mkdir(exist_ok=True)
        path = bin_dir / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
        if not self.env["PATH"].startswith(f"{bin_dir}:"):
            self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"

    def run(self, *argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(argv), cwd=self.root, env=self.env, capture_output=True, text=True,
        )

    def links(self, *args: str) -> subprocess.CompletedProcess[str]:
        return self.run("scripts/links.py", *args)

    def make(self, *args: str) -> subprocess.CompletedProcess[str]:
        return self.run("make", "--no-print-directory", *args)


class SandboxTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-links-")
        self.addCleanup(tmp.cleanup)
        self.box = DotfilesSandbox(Path(tmp.name))

    def assertExit(self, result: subprocess.CompletedProcess[str], code: int) -> None:
        self.assertEqual(
            result.returncode, code,
            f"exit {result.returncode}, expected {code}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )


class LinksCheck(SandboxTestCase):
    """scripts/links.py against a complete suite."""

    def test_healthy_package_and_home_pass(self) -> None:
        self.box.stow_by_hand()
        result = self.box.links()
        self.assertExit(result, 0)
        self.assertIn("all 10 links good", result.stdout)

    def test_missing_codex_package_link_fails_and_relink_creates_it(self) -> None:
        (self.box.root / "codex/.codex/skills/beta").unlink()
        self.assertExit(self.box.links(), 1)
        relink = self.box.links("--relink")
        self.assertExit(relink, 0)
        self.assertIn("created codex/.codex/skills/beta", relink.stdout)
        self.assertEqual(
            os.readlink(self.box.root / "codex/.codex/skills/beta"),
            "../../../agent-suite/platforms/codex/skills/beta",
        )

    def test_stray_codex_package_link_fails_check_and_relink_removes_it(self) -> None:
        shutil.rmtree(self.box.root / "agent-suite/platforms/codex/skills/beta")
        check = self.box.links()
        self.assertExit(check, 1)
        self.assertIn("codex/.codex/skills/beta: linked here but not shared", check.stdout)
        self.assertExit(self.box.links("--relink"), 0)
        self.assertFalse((self.box.root / "codex/.codex/skills/beta").is_symlink())


class LinksGuards(SandboxTestCase):
    """--relink validates sources and package directories before changing anything."""

    REFUSAL = "refusing to relink: the suite sources or package directories are not safe"

    def package_links(self) -> dict[str, str]:
        return {rel: os.readlink(self.box.root / rel) for rel, _ in PACKAGE_LINKS}

    def test_absent_inventory_relink_preserves_every_link_and_fails(self) -> None:
        """An unchecked-out submodule used to make every codex skill link look stray."""
        shutil.rmtree(self.box.root / "agent-suite")
        (self.box.root / "agent-suite").mkdir()  # what an uninitialized submodule leaves
        before = self.package_links()

        result = self.box.links("--relink")

        self.assertExit(result, 1)
        self.assertIn("is missing — is the submodule checked out?", result.stdout)
        self.assertIn(self.REFUSAL, result.stdout)
        self.assertNotIn("removed", result.stdout)
        self.assertEqual(self.package_links(), before)

    def test_one_missing_source_blocks_every_repair_and_removal(self) -> None:
        shutil.rmtree(self.box.root / "agent-suite/platforms/antigravity/hooks")
        shutil.rmtree(self.box.root / "agent-suite/platforms/codex/skills/beta")
        (self.box.root / "claude/.claude/agents").unlink()

        result = self.box.links("--relink")

        self.assertExit(result, 1)
        self.assertIn("antigravity/.gemini/config/hooks: source", result.stdout)
        self.assertIn(self.REFUSAL, result.stdout)
        self.assertFalse((self.box.root / "claude/.claude/agents").is_symlink())
        self.assertTrue((self.box.root / "codex/.codex/skills/beta").is_symlink())

    def test_validated_empty_inventory_removes_stale_suite_links(self) -> None:
        for name in ("alpha", "beta"):
            shutil.rmtree(self.box.root / f"agent-suite/platforms/codex/skills/{name}")

        result = self.box.links("--relink")

        self.assertExit(result, 0)
        self.assertIn("0 codex skills", result.stdout)
        self.assertIn("removed codex/.codex/skills/alpha", result.stdout)
        self.assertEqual(list((self.box.root / "codex/.codex/skills").iterdir()), [])

    def test_redirected_package_directory_is_refused(self) -> None:
        """codex/.codex/skills redirected outside the repo: nothing is written there."""
        pkg = self.box.root / "codex/.codex/skills"
        elsewhere = self.box.root.parent / "elsewhere"
        pkg.rename(elsewhere)
        pkg.symlink_to(elsewhere)
        shutil.rmtree(self.box.root / "agent-suite/platforms/codex/skills/beta")
        (elsewhere / "alpha").unlink()
        before = sorted(p.name for p in elsewhere.iterdir())

        check = self.box.links()
        relink = self.box.links("--relink")

        self.assertExit(check, 1)
        self.assertIn("codex/.codex/skills is a symlink, not a real directory", check.stdout)
        self.assertExit(relink, 1)
        self.assertIn(self.REFUSAL, relink.stdout)
        self.assertEqual(sorted(p.name for p in elsewhere.iterdir()), before)
        self.assertTrue((elsewhere / "beta").is_symlink(), "stale link kept")

    def test_redirected_ancestor_blocks_fixed_links_too(self) -> None:
        claude = self.box.root / "claude/.claude"
        elsewhere = self.box.root.parent / "elsewhere"
        claude.rename(elsewhere)
        claude.symlink_to(elsewhere)
        (elsewhere / "CLAUDE.md").unlink()

        result = self.box.links("--relink")

        self.assertExit(result, 1)
        self.assertIn("claude/.claude is a symlink", result.stdout)
        self.assertFalse((elsewhere / "CLAUDE.md").is_symlink())

    def test_expected_link_pointing_outside_suite_is_not_replaced(self) -> None:
        personal = self.box.root.parent / "personal.md"
        personal.write_text("mine\n")
        link = self.box.root / "claude/.claude/CLAUDE.md"
        link.unlink()
        link.symlink_to(personal)

        result = self.box.links("--relink")

        self.assertExit(result, 1)
        self.assertIn("claude/.claude/CLAUDE.md: refused: it points outside agent-suite",
                      result.stdout)
        self.assertEqual(os.readlink(link), str(personal))

    def test_expected_link_with_stale_suite_target_is_replaced(self) -> None:
        link = self.box.root / "claude/.claude/CLAUDE.md"
        link.unlink()
        link.symlink_to("../../agent-suite/platforms/claude/OLD.md")

        result = self.box.links("--relink")

        self.assertExit(result, 0)
        self.assertIn("relinked claude/.claude/CLAUDE.md", result.stdout)
        self.assertEqual(os.readlink(link), "../../agent-suite/platforms/claude/CLAUDE.md")

    def test_unrelated_codex_link_is_left_alone(self) -> None:
        self.box.stow_by_hand()
        mine = self.box.root.parent / "my-skill"
        mine.mkdir()
        (self.box.root / "codex/.codex/skills/mine").symlink_to(mine)
        (self.box.root / "codex/.codex/skills/sneaky").symlink_to("../../../scripts")

        check = self.box.links()
        relink = self.box.links("--relink")

        self.assertExit(check, 0)
        self.assertExit(relink, 0)
        self.assertIn("codex/.codex/skills/mine points outside agent-suite; left alone",
                      relink.stdout)
        self.assertNotIn("removed", relink.stdout)
        self.assertEqual(os.readlink(self.box.root / "codex/.codex/skills/mine"), str(mine))
        self.assertTrue((self.box.root / "codex/.codex/skills/sneaky").is_symlink())


class LinksLive(SandboxTestCase):
    """Every selected harness entry under ~ must resolve to exactly its suite source."""

    def test_every_codex_skill_is_checked_not_just_the_first(self) -> None:
        self.box.stow_by_hand(codex_skills=("alpha",))

        result = self.box.links()

        self.assertExit(result, 1)
        self.assertIn("~/.codex/skills/beta: missing", result.stdout)

    def test_dangling_later_codex_skill_fails(self) -> None:
        self.box.stow_by_hand(codex_skills=("alpha",))
        (self.box.home / ".codex/skills/beta").symlink_to(self.box.root / "nowhere")

        result = self.box.links()

        self.assertExit(result, 1)
        self.assertIn("~/.codex/skills/beta: dangles", result.stdout)

    def test_entry_resolving_to_wrong_in_repo_target_fails(self) -> None:
        self.box.stow_by_hand(codex_skills=("alpha",))
        self.box.link_home(".codex/skills/beta", "codex/.codex/skills/alpha")

        result = self.box.links()

        self.assertExit(result, 1)
        self.assertIn("~/.codex/skills/beta: resolves to agent-suite/platforms/codex/skills/alpha, "
                      "expected agent-suite/platforms/codex/skills/beta", result.stdout)

    def test_missing_whole_directory_entry_fails(self) -> None:
        self.box.stow_by_hand()
        (self.box.home / ".gemini/config/hooks.json").unlink()

        result = self.box.links()

        self.assertExit(result, 1)
        self.assertIn("~/.gemini/config/hooks.json: missing", result.stdout)

    def test_real_directory_in_place_of_entry_fails(self) -> None:
        self.box.stow_by_hand()
        (self.box.home / ".claude/agents").unlink()
        (self.box.home / ".claude/agents").mkdir()

        result = self.box.links()

        self.assertExit(result, 1)
        self.assertIn("~/.claude/agents: resolves to", result.stdout)

    def test_without_selection_all_three_harnesses_are_checked(self) -> None:
        self.box.stow_by_hand()
        shutil.rmtree(self.box.home / ".gemini")

        result = self.box.links()

        self.assertExit(result, 1)
        self.assertIn("~/.gemini/config/skills: missing", result.stdout)

    def test_packages_argument_limits_the_live_check(self) -> None:
        self.box.stow_by_hand()
        shutil.rmtree(self.box.home / ".gemini")
        shutil.rmtree(self.box.home / ".codex")

        result = self.box.links("--packages", "claude zsh starship")

        self.assertExit(result, 0)
        self.assertNotIn("~/.codex", result.stdout)

    def test_packages_local_is_the_fallback_selection(self) -> None:
        self.box.stow_by_hand()
        shutil.rmtree(self.box.home / ".codex")
        (self.box.root / "packages.local").write_text("antigravity\nclaude\nzsh\n")

        self.assertExit(self.box.links(), 0)

    def test_packages_argument_beats_packages_local(self) -> None:
        self.box.stow_by_hand()
        shutil.rmtree(self.box.home / ".codex")
        (self.box.root / "packages.local").write_text("claude\n")

        result = self.box.links("--packages", "codex")

        self.assertExit(result, 1)
        self.assertIn("~/.codex/AGENTS.md: missing", result.stdout)

    def test_relink_reconciles_the_package_without_checking_home(self) -> None:
        (self.box.root / "codex/.codex/skills/beta").unlink()

        result = self.box.links("--relink")

        self.assertExit(result, 0)
        self.assertIn("created codex/.codex/skills/beta", result.stdout)
        self.assertNotIn("~/", result.stdout)

    def test_live_mode_checks_home_without_judging_the_package(self) -> None:
        self.box.stow_by_hand()
        (self.box.root / "codex/.codex/skills/gamma").symlink_to(
            "../../../agent-suite/platforms/codex/skills/gamma")
        self.assertExit(self.box.links(), 1)

        self.assertExit(self.box.links("--live"), 0)
        (self.box.home / ".codex/skills/alpha").unlink()
        live = self.box.links("--live")
        self.assertExit(live, 1)
        self.assertIn("~/.codex/skills/alpha: missing", live.stdout)
        self.assertNotIn("gamma", live.stdout)

    def test_settings_are_checked_when_claude_is_selected_even_if_unstowed(self) -> None:
        (self.box.root / "claude/.claude/settings.json").unlink()

        result = self.box.links("--packages", "claude")

        self.assertExit(result, 1)
        self.assertIn("claude/.claude/settings.json is missing", result.stdout)

    def test_settings_are_skipped_when_claude_is_not_selected(self) -> None:
        self.box.stow_by_hand()
        (self.box.root / "claude/.claude/settings.json").unlink()

        result = self.box.links("--packages", "codex antigravity")

        self.assertExit(result, 0)
        self.assertIn("settings     claude not selected", result.stdout)

    def test_folded_codex_root_is_verified_through_the_fold(self) -> None:
        """A legacy install where ~/.codex is itself a stow link keeps working."""
        self.box.stow_by_hand()
        shutil.rmtree(self.box.home / ".codex")
        (self.box.home / ".codex").symlink_to(self.box.root / "codex/.codex")

        result = self.box.links()

        self.assertExit(result, 0)
        self.assertIn("~/.codex is a folded stow link", result.stdout)
        (self.box.root / "codex/.codex/skills/beta").unlink()
        self.assertIn("~/.codex/skills/beta: missing", self.box.links("--live").stdout)


@unittest.skipUnless(HAS_MAKE, "make is not installed")
class MakePackageSelection(SandboxTestCase):
    """Which packages make acts on: packages.local, then PACKAGES, else ALL."""

    ALL = "antigravity claude codex ghostty neovim starship t3code tmux zsh"

    def selection(self, *args: str) -> tuple[str, str]:
        result = self.box.make(
            "-s", "--eval", "_sel: ; @echo '$(PACKAGES)|$(STOW_PKGS)'", *args, "_sel",
        )
        self.assertExit(result, 0)
        packages, stow_pkgs = result.stdout.strip().split("|")
        return " ".join(packages.split()), " ".join(stow_pkgs.split())

    def test_no_packages_local_selects_every_package(self) -> None:
        packages, stow_pkgs = self.selection()
        self.assertEqual(packages, self.ALL)
        self.assertEqual(stow_pkgs, self.ALL.replace(" t3code", ""))

    def test_packages_local_one_per_line_selects_that_subset(self) -> None:
        (self.box.root / "packages.local").write_text("claude\nzsh\nt3code\n")
        packages, stow_pkgs = self.selection()
        self.assertEqual(packages, "claude zsh t3code")
        self.assertEqual(stow_pkgs, "claude zsh")

    def test_packages_override_beats_packages_local(self) -> None:
        (self.box.root / "packages.local").write_text("claude\n")
        packages, _ = self.selection("PACKAGES=codex tmux")
        self.assertEqual(packages, "codex tmux")

    def test_packages_from_environment_beats_packages_local(self) -> None:
        (self.box.root / "packages.local").write_text("claude\n")
        self.box.env["PACKAGES"] = "antigravity"
        packages, _ = self.selection()
        self.assertEqual(packages, "antigravity")


@unittest.skipUnless(HAS_MAKE, "make is not installed")
@unittest.skipUnless(HAS_STOW, "GNU Stow is not installed; make relink needs it")
class MakeRelink(SandboxTestCase):
    """make relink with real stow into the disposable home."""

    def setUp(self) -> None:
        super().setUp()
        (self.box.home / ".gemini/config").mkdir(parents=True)
        (self.box.home / ".codex/skills").mkdir(parents=True)

    def test_relink_restows_only_selected_suite_packages(self) -> None:
        (self.box.root / "packages.local").write_text("claude\nzsh\n")
        result = self.box.make("relink")
        self.assertExit(result, 0)
        self.assertIn("restowed  claude", result.stdout)
        self.assertNotIn("restowed  codex", result.stdout)
        self.assertNotIn("restowed  antigravity", result.stdout)
        self.assertTrue((self.box.home / ".claude/skills/alpha/SKILL.md").is_file())
        self.assertFalse((self.box.home / ".codex/skills/alpha").exists())

    def test_relink_stows_every_codex_skill_into_home(self) -> None:
        (self.box.root / "packages.local").write_text("antigravity\nclaude\ncodex\n")
        self.assertExit(self.box.make("relink"), 0)
        for name in ("alpha", "beta"):
            self.assertTrue((self.box.home / f".codex/skills/{name}/SKILL.md").is_file())
        self.assertExit(self.box.links(), 0)

    def test_one_relink_repairs_a_missing_live_skill(self) -> None:
        """A skill missing from both the package and ~ reaches ~ in one relink."""
        (self.box.root / "packages.local").write_text("antigravity\nclaude\ncodex\n")
        self.assertExit(self.box.make("relink"), 0)
        (self.box.home / ".codex/skills/alpha").unlink()
        (self.box.root / "codex/.codex/skills/alpha").unlink()
        self.assertExit(self.box.links(), 1)

        self.assertExit(self.box.make("relink"), 0)

        self.assertTrue((self.box.home / ".codex/skills/alpha/SKILL.md").is_file())
        self.assertExit(self.box.links(), 0)

    def block_codex_beta(self) -> None:
        """A real file where stow must link ~/.codex/skills/beta: an isolated conflict."""
        (self.box.home / ".codex/skills/beta").write_text("personal file\n")

    def test_relink_fails_on_a_stow_conflict_and_shows_the_diagnostic(self) -> None:
        """Stow links nothing from the conflicted codex package; relink must say so and fail.

        claude restows after codex and succeeds, so the exit status cannot come from
        whichever operation ran last.
        """
        (self.box.root / "packages.local").write_text("antigravity\nclaude\ncodex\n")
        self.block_codex_beta()

        relink = self.box.make("relink")

        self.assertNotEqual(relink.returncode, 0, relink.stdout)
        self.assertIn("CONFLICT  codex", relink.stdout)
        self.assertIn("restowed  claude", relink.stdout)
        # Stow 2.3 and 2.4 word the conflict differently; both name the path, outside the live check's "~/" lines.
        self.assertRegex(relink.stdout + relink.stderr, r"(?m)^(?!\s*~/).*\.codex/skills/beta")
        self.assertIn("~/.codex/skills/alpha: missing", relink.stdout)
        self.assertEqual((self.box.home / ".codex/skills/beta").read_text(), "personal file\n")

    def test_relink_fails_when_a_live_entry_is_still_wrong_after_restowing(self) -> None:
        """Stow succeeds but a live entry still misses its source: the live check fails relink."""
        (self.box.root / "packages.local").write_text("claude\n")
        (self.box.home / ".claude").mkdir()
        (self.box.home / ".claude/agents").mkdir()  # a real directory stow will not replace

        relink = self.box.make("relink")

        self.assertNotEqual(relink.returncode, 0, relink.stdout)
        self.assertIn("~/.claude/agents: resolves to", relink.stdout)

    def test_relink_of_one_harness_verifies_only_that_harness(self) -> None:
        """PACKAGES=claude must not fail over codex and antigravity never being stowed."""
        relink = self.box.make("relink", "PACKAGES=claude")
        self.assertExit(relink, 0)
        self.assertIn("all 3 live entries good", relink.stdout)

    def test_update_fails_on_a_stow_conflict_but_still_shows_the_pointer(self) -> None:
        self.box.shim("git", 'case "$1" in submodule) exit 0 ;; esac\nexec {git} "$@"'
                      .format(git=shutil.which("git")))
        (self.box.root / "packages.local").write_text("antigravity\nclaude\ncodex\n")
        self.block_codex_beta()

        update = self.box.make("update")

        self.assertNotEqual(update.returncode, 0, update.stdout)
        self.assertIn("CONFLICT  codex", update.stdout)
        self.assertIn("agent-suite pointer unchanged.", update.stdout)

    def test_install_conflict_exits_nonzero_with_the_stow_diagnostic(self) -> None:
        self.box.shim("git", 'case "$1" in submodule) exit 0 ;; esac\nexec {git} "$@"'
                      .format(git=shutil.which("git")))
        self.block_codex_beta()

        install = self.box.make("install", "PACKAGES=claude codex")

        self.assertNotEqual(install.returncode, 0, install.stdout)
        self.assertIn("CONFLICT  codex", install.stdout)
        self.assertIn("stowed    claude", install.stdout)
        # Stow 2.3 and 2.4 word the conflict differently; both name the path, outside the live check's "~/" lines.
        self.assertRegex(install.stdout + install.stderr, r"(?m)^(?!\s*~/).*\.codex/skills/beta")
        self.assertIn("A real file sits at the target for: codex", install.stdout)

    def test_check_passes_the_selection_to_the_live_check(self) -> None:
        self.box.shim("uv", "exit 0")
        validator = self.box.root / "agent-suite/scripts/validate-config.py"
        validator.parent.mkdir(parents=True)
        validator.write_text("#!/bin/sh\necho validator ran\n")
        validator.chmod(0o755)
        self.assertExit(self.box.make("relink", "PACKAGES=claude"), 0)

        check = self.box.make("check", "PACKAGES=claude")

        self.assertExit(check, 0)
        self.assertIn("verifying live entries for claude", check.stdout)
        self.assertIn("validator ran", check.stdout)

if __name__ == "__main__":
    unittest.main(verbosity=2)
