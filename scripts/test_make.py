#!/usr/bin/env python3
"""Tests for the Makefile's delegation to the agent-suite installer and for the pre-commit hook.

Each test builds a disposable dotfiles repository (a fresh Git repository holding
copies of the Makefile, .stowrc, the bootstrap script, the lock, the hook and the
Stow packages) and a disposable HOME. A fake launcher at
$HOME/.local/bin/agent-suite stands in for the installed suite: it records its
arguments and exits with the code in $FAKE_EXIT. Nothing touches this checkout,
the real home or the network.

    python3 scripts/test_make.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PINNED = json.loads((REPO / "agent-suite.lock").read_text())["revision"]
OTHER_SHA = "0123456789abcdef0123456789abcdef01234567"

HAS_STOW = shutil.which("stow") is not None
HAS_MAKE = shutil.which("make") is not None

# Stow packages copied as they are. codex and antigravity are selectors with no package directory.
PACKAGES_COPIED = ("claude", "ghostty", "neovim", "starship", "tmux", "zsh")

# The suite links the claude package tracked before the submodule retired: package entry -> link target.
LEGACY_CLAUDE_LINKS = {"skills": "../../agent-suite/skills", "agents": "../../agent-suite/platforms/claude/agents",
                       "CLAUDE.md": "../../agent-suite/platforms/claude/CLAUDE.md"}

FAKE_LAUNCHER = """\
#!{python}
# agent-suite launcher
import json, os, sys
home = os.environ["HOME"]
with open(os.path.join(home, "launcher.log"), "a") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("FAKE_PIN") and sys.argv[1] in ("update", "rollback"):
    lock = sys.argv[sys.argv.index("--lock-file") + 1]
    data = json.load(open(lock))
    data["revision"] = os.environ["FAKE_PIN"]
    with open(lock, "w") as handle:
        handle.write(json.dumps(data, indent=2) + "\\n")
print("fake launcher ran " + sys.argv[1])
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


class Sandbox:
    """A disposable dotfiles repository and home."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.root = tmp / "dotfiles"
        self.home = tmp / "home"
        self.root.mkdir()
        self.home.mkdir()
        self.env = self._isolated_env()
        for name in ("Makefile", ".stowrc", "agent-suite.lock"):
            shutil.copy2(REPO / name, self.root / name)
        (self.root / "scripts").mkdir()
        shutil.copy2(REPO / "scripts/bootstrap-agent-suite.py", self.root / "scripts")
        shutil.copytree(REPO / ".githooks", self.root / ".githooks")
        for package in PACKAGES_COPIED:
            shutil.copytree(REPO / package, self.root / package, symlinks=True,
                            ignore=shutil.ignore_patterns("settings.json"))
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "initial")

    def _isolated_env(self) -> dict[str, str]:
        env = {
            k: v for k, v in os.environ.items()
            if not k.startswith(("GIT_", "XDG_", "MAKE", "FAKE_"))
            and k not in ("MFLAGS", "STOW_DIR", "PACKAGES", "STOW_PKGS", "DRY_RUN", "REV")
        }
        env.update(
            HOME=str(self.home),
            XDG_CONFIG_HOME=str(self.home / ".config"),
            XDG_DATA_HOME=str(self.home / ".local/share"),
            XDG_STATE_HOME=str(self.home / ".local/state"),
            XDG_CACHE_HOME=str(self.home / ".cache"),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
            GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com",
        )
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        env["PATH"] = f"{bin_dir}:{env['PATH']}"
        return env

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=self.root, env=self.env, capture_output=True, text=True,
                              check=check)

    def shim(self, name: str, body: str) -> None:
        """A stand-in command first on PATH."""
        path = self.tmp / "bin" / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def place_launcher(self) -> None:
        launcher = self.home / ".local/bin/agent-suite"
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.write_text(FAKE_LAUNCHER.format(python=sys.executable))
        launcher.chmod(0o755)

    def launcher_calls(self) -> list[list[str]]:
        log = self.home / "launcher.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def make(self, *args: str, **extra_env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["make", "--no-print-directory", *args], cwd=self.root,
                              env={**self.env, **extra_env}, capture_output=True, text=True)

    def suite_args(self, command: str, *harnesses: str) -> list[str]:
        scoped = [part for h in harnesses for part in ("--harness", h)]
        return [command, *scoped, "--lock-file", str(self.root / "agent-suite.lock"),
                "--dotfiles-root", str(self.root)]


class SandboxTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="test-make-")
        self.addCleanup(tmp.cleanup)
        self.box = Sandbox(Path(tmp.name).resolve())

    def assertExit(self, result: subprocess.CompletedProcess[str], code: int) -> None:
        self.assertEqual(result.returncode, code,
                         f"exit {result.returncode}, expected {code}\n"
                         f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")

    def assertFailed(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertNotEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")


@unittest.skipUnless(HAS_MAKE, "make is not installed")
class Selection(SandboxTestCase):
    """packages.local, then PACKAGES, else ALL; harness names select the suite, not Stow."""

    def selection(self, *args: str) -> tuple[str, str, str]:
        result = self.box.make("-s", "--eval",
                               "_sel: ; @echo '$(PACKAGES)|$(STOW_PKGS)|$(HARNESS_ARGS)'", *args, "_sel")
        self.assertExit(result, 0)
        return tuple(" ".join(part.split()) for part in result.stdout.strip().split("|"))

    def test_every_package_by_default_but_stow_skips_codex_antigravity_and_t3code(self) -> None:
        packages, stow_pkgs, harness_args = self.selection()
        self.assertEqual(packages, "antigravity claude codex ghostty neovim starship t3code tmux zsh")
        self.assertEqual(stow_pkgs, "claude ghostty neovim starship tmux zsh")
        self.assertEqual(harness_args, "--harness antigravity --harness claude --harness codex")

    def test_packages_local_selects_a_subset(self) -> None:
        (self.box.root / "packages.local").write_text("claude\nzsh\nt3code\n")
        self.assertEqual(self.selection(), ("claude zsh t3code", "claude zsh", "--harness claude"))

    def test_packages_override_beats_packages_local(self) -> None:
        (self.box.root / "packages.local").write_text("claude\n")
        self.assertEqual(self.selection("PACKAGES=codex zsh starship"),
                         ("codex zsh starship", "zsh starship", "--harness codex"))

    def test_unknown_package_names_fail_before_any_shell_runs_them(self) -> None:
        pwned = self.box.tmp / "pwned"
        for text in (f"claude\n$(touch {pwned})\n", f"zsh;touch${{IFS}}{pwned}\n", "claud\n"):
            with self.subTest(text=text):
                (self.box.root / "packages.local").write_text(text)
                result = self.box.make("install")
                self.assertFailed(result)
                self.assertIn("unknown package name", result.stderr)
                self.assertFalse(pwned.exists())
                self.assertFalse((self.box.home / ".zsh_secrets").exists())
        (self.box.root / "packages.local").unlink()
        result = self.box.make("stow", f"PACKAGES=zsh `touch {pwned}`")
        self.assertIn("unknown package name", result.stderr)
        self.assertFalse(pwned.exists())

    def test_the_checkout_comes_from_the_makefile_not_the_working_directory(self) -> None:
        (self.box.root / "packages.local").write_text("zsh\n")
        elsewhere = self.box.tmp / "elsewhere"
        elsewhere.mkdir()
        result = subprocess.run(["make", "--no-print-directory", "-f", str(self.box.root / "Makefile"), "-s",
                                 "--eval", "_sel: ; @echo '$(ROOT)|$(PACKAGES)'", "_sel"],
                                cwd=elsewhere, env=self.box.env, capture_output=True, text=True)
        self.assertExit(result, 0)
        self.assertEqual(result.stdout.strip(), f"{self.box.root}|zsh")

    def test_seed_settings_is_gone(self) -> None:
        result = self.box.make("seed-settings")
        self.assertFailed(result)
        self.assertIn("No rule to make target", result.stderr)
        self.assertNotIn("SETTINGS", (self.box.root / "Makefile").read_text())


@unittest.skipUnless(HAS_MAKE and HAS_STOW, "make and GNU Stow are required")
class Install(SandboxTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.box.shim("systemctl", "exit 1")
        self.box.shim("loginctl", "echo yes")
        t3 = self.box.home / ".local/bin/t3"
        t3.parent.mkdir(parents=True)
        t3.write_text('#!/bin/sh\necho "$*" >> "$HOME/t3.log"\n')
        t3.chmod(0o755)

    def test_selected_harnesses_reach_the_launcher_and_the_rest_is_stowed(self) -> None:
        self.box.place_launcher()

        result = self.box.make("install", PACKAGES="codex zsh starship")

        self.assertExit(result, 0)
        self.assertEqual(self.box.launcher_calls(), [self.box.suite_args("install", "codex")])
        self.assertTrue((self.box.home / ".zshrc").is_symlink())
        self.assertEqual((self.box.home / ".config/starship.toml").resolve(),
                         self.box.root / "starship/.config/starship.toml")
        codex = self.box.home / ".codex"
        self.assertTrue(codex.is_dir() and not codex.is_symlink())
        self.assertEqual(list(codex.iterdir()), [], "nothing from the codex package is stowed")
        self.assertNotIn("stowed    codex", result.stdout)

    def test_every_harness_root_is_a_real_directory_before_the_suite_runs(self) -> None:
        self.box.place_launcher()
        self.assertExit(self.box.make("install", PACKAGES="antigravity claude codex"), 0)
        for root in (".claude", ".codex", ".gemini", ".gemini/config"):
            path = self.box.home / root
            self.assertTrue(path.is_dir() and not path.is_symlink(), root)
        self.assertEqual(list((self.box.home / ".gemini/config").iterdir()), [])

    def test_no_harness_selected_skips_the_suite_without_an_installation(self) -> None:
        result = self.box.make("install", PACKAGES="zsh tmux")

        self.assertExit(result, 0)
        self.assertIn("no harness selected", result.stderr)
        self.assertTrue((self.box.home / ".tmux.conf").is_symlink())
        self.assertFalse((self.box.home / ".claude").exists())

    def test_a_failed_suite_step_skips_stow_and_the_service(self) -> None:
        self.box.place_launcher()

        result = self.box.make("install", PACKAGES="claude zsh t3code", FAKE_EXIT="4")

        self.assertFailed(result)
        self.assertIn("agent-suite install failed (exit 4)", result.stdout)
        self.assertFalse((self.box.home / ".zshrc").exists())
        self.assertFalse((self.box.home / ".claude/output-styles").exists())
        self.assertFalse((self.box.home / "t3.log").exists())

    def test_a_missing_launcher_and_unreachable_pin_fails_before_stow(self) -> None:
        self.box.shim("git", "exit 128")  # retrieval cannot reach anything

        result = self.box.make("install", PACKAGES="codex zsh")

        self.assertFailed(result)
        self.assertFalse((self.box.home / ".zshrc").exists())

    def test_the_service_runs_after_a_successful_suite_step(self) -> None:
        self.box.place_launcher()
        self.assertExit(self.box.make("install", PACKAGES="claude t3code"), 0)
        self.assertEqual((self.box.home / "t3.log").read_text(), "service install\n")

    def test_claude_stows_only_allowed_personal_content_past_runtime_files(self) -> None:
        """Runtime files that land in the package, and Stow's own default ignores, never reach ~/.claude."""
        self.box.place_launcher()
        package = self.box.root / "claude/.claude"
        (package / ".credentials.json").write_text('{"token": "synthetic"}\n')
        (package / "history.jsonl").write_text("{}\n")
        (package / "projects/x").mkdir(parents=True)
        (package / "projects/x/session.jsonl").write_text("{}\n")
        (package / "output-styles/mine.md").write_text("# mine\n")
        (package / "output-styles/mine.md~").write_text("backup\n")
        (package / "output-styles/.#mine.md").write_text("lock\n")
        (package / "output-styles/.git").mkdir()
        (package / "output-styles/.git/config").write_text("[core]\n")

        preview = subprocess.run(["stow", "-n", "-v", "--no-folding", "claude"], cwd=self.box.root,
                                 env=self.box.env, capture_output=True, text=True)
        linked = sorted(line.split()[1] for line in preview.stderr.splitlines() if line.startswith("LINK:"))
        self.assertEqual(linked, [".claude/output-styles/eli5.md", ".claude/output-styles/mine.md"],
                         preview.stderr)

        self.assertExit(self.box.make("install", PACKAGES="claude"), 0)

        claude = self.box.home / ".claude"
        self.assertEqual(sorted(p.name for p in claude.iterdir()), ["output-styles"])
        self.assertEqual(sorted(p.name for p in (claude / "output-styles").iterdir()), ["eli5.md", "mine.md"])

    def add_legacy_package_links(self) -> None:
        """The claude package as a rollback to the transitional revision has it: the old links into agent-suite/."""
        for name, target in LEGACY_CLAUDE_LINKS.items():
            (self.box.root / "claude/.claude" / name).symlink_to(target)

    def test_claude_stows_only_personal_content_past_the_legacy_entries(self) -> None:
        """The package holds the old suite links and a settings file; Stow takes none of them."""
        self.box.place_launcher()
        self.add_legacy_package_links()
        (self.box.root / "claude/.claude/settings.json").write_text('{"synthetic": true}\n')

        result = self.box.make("install", PACKAGES="claude")

        self.assertExit(result, 0)
        self.assertIn("stowed    claude", result.stdout)
        claude = self.box.home / ".claude"
        self.assertEqual(sorted(p.name for p in claude.iterdir()), ["output-styles"])
        self.assertTrue((claude / "output-styles/eli5.md").is_file())
        self.assertEqual((claude / "output-styles/eli5.md").resolve(),
                         self.box.root / "claude/.claude/output-styles/eli5.md")

    def legacy_home_links(self, resolving: bool) -> dict[str, Path]:
        """The links the old Stow layout left in ~/.claude, resolving through the package and the submodule
        checkout, or dangling as they do once the package no longer holds the old links."""
        claude = self.box.home / ".claude"
        claude.mkdir()
        if resolving:
            self.add_legacy_package_links()
            suite = self.box.root / "agent-suite"
            (suite / "skills/alpha").mkdir(parents=True)
            (suite / "platforms/claude/agents").mkdir(parents=True)
            (suite / "platforms/claude/CLAUDE.md").write_text("# index\n")
        legacy = {name: self.box.root / "claude/.claude" / name for name in ("skills", "agents", "CLAUDE.md")}
        for name, target in legacy.items():
            (claude / name).symlink_to(os.path.relpath(target, claude))
        return legacy

    def test_claude_restows_with_legacy_home_links_present_then_removed(self) -> None:
        """Resolving links the old Stow layout left in ~ survive install and restow; removing them changes nothing."""
        self.box.place_launcher()
        claude = self.box.home / ".claude"
        legacy = self.legacy_home_links(resolving=True)
        self.assertExit(self.box.make("install", PACKAGES="claude"), 0)

        relink = self.box.make("relink", PACKAGES="claude")

        self.assertExit(relink, 0)
        self.assertIn("restowed  claude", relink.stdout)
        for name, target in legacy.items():
            self.assertEqual(os.readlink(claude / name), os.path.relpath(target, claude))
        self.assertTrue((claude / "output-styles/eli5.md").is_file())
        for name in legacy:
            (claude / name).unlink()
            (self.box.root / "claude/.claude" / name).unlink()
        self.assertExit(self.box.make("relink", PACKAGES="claude"), 0)
        self.assertEqual(sorted(p.name for p in claude.iterdir()), ["output-styles"])
        self.assertEqual((claude / "output-styles/eli5.md").resolve(),
                         self.box.root / "claude/.claude/output-styles/eli5.md")

    def test_a_restow_never_folds_the_claude_root(self) -> None:
        """Stow drops dangling links into its own package; ~/.claude must still stay a real directory."""
        self.box.place_launcher()
        self.legacy_home_links(resolving=False)
        self.assertExit(self.box.make("install", PACKAGES="claude"), 0)

        self.assertExit(self.box.make("relink", PACKAGES="claude"), 0)

        claude = self.box.home / ".claude"
        self.assertTrue(claude.is_dir() and not claude.is_symlink())
        self.assertTrue((claude / "output-styles").is_dir() and not (claude / "output-styles").is_symlink())
        self.assertTrue((claude / "output-styles/eli5.md").is_file())

    def test_a_stow_conflict_fails_install_with_the_diagnostic(self) -> None:
        self.box.place_launcher()
        (self.box.home / ".tmux.conf").write_text("personal\n")

        result = self.box.make("install", PACKAGES="claude tmux zsh t3code")

        self.assertFailed(result)
        self.assertIn("CONFLICT  tmux", result.stdout)
        self.assertIn("stowed    zsh", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^ {12}.*\.tmux\.conf")
        self.assertFalse((self.box.home / "t3.log").exists())
        self.assertEqual((self.box.home / ".tmux.conf").read_text(), "personal\n")

    def test_a_folded_claude_root_is_never_stowed_through(self) -> None:
        self.box.place_launcher()  # the fake accepts anything; the real installer refuses a fold
        (self.box.home / ".claude").symlink_to(self.box.root / "claude/.claude")

        result = self.box.make("install", PACKAGES="claude")

        self.assertFailed(result)
        self.assertIn("SKIPPED   claude", result.stdout)
        self.assertEqual(sorted(p.name for p in (self.box.root / "claude/.claude").iterdir()), ["output-styles"])

    def test_a_folded_gemini_root_gets_no_directory_inside_the_package(self) -> None:
        """A formerly folded root leaves the package directory behind, holding only what the harness wrote."""
        self.box.place_launcher()
        (self.box.root / "antigravity/.gemini").mkdir(parents=True)
        (self.box.root / "antigravity/.gemini/settings.json").write_text('{"synthetic": true}\n')
        (self.box.home / ".gemini").symlink_to(self.box.root / "antigravity/.gemini")
        before = sorted(p.name for p in (self.box.root / "antigravity/.gemini").iterdir())
        self.box.make("install", PACKAGES="antigravity")
        self.assertEqual(sorted(p.name for p in (self.box.root / "antigravity/.gemini").iterdir()), before)

    def test_dry_run_install_previews_without_changing_anything(self) -> None:
        self.box.place_launcher()
        result = self.box.make("install", "DRY_RUN=1", PACKAGES="claude codex zsh t3code")

        self.assertExit(result, 0)
        self.assertEqual(self.box.launcher_calls(),
                         [self.box.suite_args("install", "claude", "codex") + ["--dry-run"]])
        self.assertIn("would stow zsh", result.stdout)
        self.assertIn("would stow claude into a new ~/.claude", result.stdout)
        for path in (".zshrc", ".zsh_secrets", ".claude", ".codex", "t3.log"):
            self.assertFalse((self.box.home / path).exists(), path)
        self.assertEqual(self.box.git("config", "core.hooksPath", check=False).stdout, "")

    def test_install_from_another_directory_uses_the_makefiles_checkout(self) -> None:
        self.box.place_launcher()
        elsewhere = self.box.tmp / "elsewhere"
        elsewhere.mkdir()
        result = subprocess.run(["make", "--no-print-directory", "-f", str(self.box.root / "Makefile"), "install"],
                                cwd=elsewhere, env={**self.box.env, "PACKAGES": "codex zsh"},
                                capture_output=True, text=True)
        self.assertExit(result, 0)
        self.assertEqual(self.box.launcher_calls(), [self.box.suite_args("install", "codex")])
        self.assertEqual((self.box.home / ".zshrc").resolve(), self.box.root / "zsh/.zshrc")
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_repeat_install_changes_nothing(self) -> None:
        self.box.place_launcher()
        self.assertExit(self.box.make("install", PACKAGES="claude zsh"), 0)
        self.assertExit(self.box.make("install", PACKAGES="claude zsh"), 0)
        self.assertEqual(self.box.git("status", "--porcelain").stdout, "")


@unittest.skipUnless(HAS_MAKE and HAS_STOW, "make and GNU Stow are required")
class Delegation(SandboxTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.box.place_launcher()

    def test_check_passes_the_selection_and_the_lock(self) -> None:
        self.box.git("config", "core.hooksPath", ".githooks")
        result = self.box.make("check", PACKAGES="claude codex zsh")
        self.assertExit(result, 0)
        self.assertEqual(self.box.launcher_calls(), [self.box.suite_args("check", "claude", "codex")])
        self.assertNotIn("warn", result.stdout)

    def test_check_propagates_drift(self) -> None:
        self.assertFailed(self.box.make("check", PACKAGES="codex", FAKE_EXIT="1"))

    def test_check_fails_on_an_invalid_pin_before_running_anything(self) -> None:
        (self.box.root / "agent-suite.lock").write_text('{"version": 1}\n')
        result = self.box.make("check", PACKAGES="codex")
        self.assertFailed(result)
        self.assertIn("must have exactly version, repository and revision", result.stderr)
        self.assertEqual(self.box.launcher_calls(), [])

    def test_check_without_an_installation_fails(self) -> None:
        (self.box.home / ".local/bin/agent-suite").unlink()
        result = self.box.make("check", PACKAGES="codex")
        self.assertFailed(result)
        self.assertIn("not installed", result.stderr)

    def test_status_combines_packages_and_suite_health(self) -> None:
        result = self.box.make("status", PACKAGES="claude codex zsh")
        self.assertExit(result, 0)
        self.assertRegex(result.stdout, r"codex +agent-suite, below")
        self.assertRegex(result.stdout, r"zsh +not stowed")
        self.assertRegex(result.stdout, r"tmux +skipped here")
        self.assertIn("fake launcher ran status", result.stdout)
        self.assertEqual(self.box.launcher_calls(), [self.box.suite_args("status", "claude", "codex")])

    def test_update_delegates_with_the_lock_and_shows_the_pin_to_commit(self) -> None:
        result = self.box.make("update", PACKAGES="codex zsh", DRY_RUN="1", FAKE_PIN=OTHER_SHA)
        self.assertExit(result, 0)
        self.assertEqual(self.box.launcher_calls(),
                         [["update", "--lock-file", str(self.box.root / "agent-suite.lock"), "--dry-run"]])
        self.assertIn(f"+  \"revision\": \"{OTHER_SHA}\"", result.stdout)
        self.assertIn("git add agent-suite.lock", result.stdout)

    def test_update_failure_propagates_and_still_reports_the_pin(self) -> None:
        result = self.box.make("update", PACKAGES="codex", FAKE_EXIT="3")
        self.assertFailed(result)
        self.assertIn("agent-suite.lock unchanged.", result.stdout)

    def test_rollback_passes_an_explicit_revision(self) -> None:
        result = self.box.make("rollback", f"REV={OTHER_SHA}", PACKAGES="claude", FAKE_PIN=OTHER_SHA)
        self.assertExit(result, 0)
        self.assertEqual(self.box.launcher_calls(),
                         [["rollback", "--lock-file", str(self.box.root / "agent-suite.lock"),
                           "--revision", OTHER_SHA]])
        self.assertIn("git add agent-suite.lock", result.stdout)

    def test_rollback_never_runs_rev_or_python_as_shell_text(self) -> None:
        pwned = self.box.tmp / "pwned"
        for rev in (f'x"; touch {pwned}; "', f"{OTHER_SHA};touch {pwned}", OTHER_SHA.upper(), OTHER_SHA[:12]):
            with self.subTest(rev=rev):
                result = self.box.make("rollback", f"REV={rev}", PACKAGES="claude")
                self.assertExit(result, 2)
                self.assertIn("REV must be a full 40-character", result.stderr)
        self.assertFalse(pwned.exists())
        self.assertEqual(self.box.launcher_calls(), [])
        result = self.box.make("check", f"PYTHON=true; touch {pwned}; true", PACKAGES="claude")
        self.assertFailed(result)
        self.assertFalse(pwned.exists())

    def test_update_with_no_harness_selected_does_nothing(self) -> None:
        result = self.box.make("update", PACKAGES="zsh")
        self.assertExit(result, 0)
        self.assertEqual(self.box.launcher_calls(), [])

    def test_repair_reconciles_the_selection(self) -> None:
        self.assertExit(self.box.make("repair", PACKAGES="antigravity zsh"), 0)
        self.assertEqual(self.box.launcher_calls(), [self.box.suite_args("repair", "antigravity")])

    def test_relink_skips_the_restow_when_repair_fails(self) -> None:
        (self.box.home / ".claude").mkdir()
        result = self.box.make("relink", PACKAGES="claude", FAKE_EXIT="1")
        self.assertFailed(result)
        self.assertNotIn("restowed", result.stdout)
        self.assertFalse((self.box.home / ".claude/output-styles").exists())

    def test_dry_run_relink_previews_the_repair_and_the_restow(self) -> None:
        (self.box.home / ".claude").mkdir()
        result = self.box.make("relink", "DRY_RUN=1", PACKAGES="claude")
        self.assertExit(result, 0)
        self.assertEqual(self.box.launcher_calls(), [self.box.suite_args("repair", "claude") + ["--dry-run"]])
        self.assertIn("would restow claude", result.stdout)
        self.assertEqual(list((self.box.home / ".claude").iterdir()), [])

    def test_help_documents_dry_run_for_install_and_relink(self) -> None:
        result = self.box.make("help")
        self.assertExit(result, 0)
        self.assertIn("preview install, update, rollback, repair or relink", result.stdout)
        self.assertIn("Stow runs with -n", result.stdout)

    def test_relink_refuses_a_claude_root_that_is_not_a_real_directory(self) -> None:
        result = self.box.make("relink", PACKAGES="claude")
        self.assertFailed(result)
        self.assertIn("SKIPPED   claude", result.stdout)
        self.assertFalse((self.box.home / ".claude").exists())

    def test_relink_reports_a_stow_conflict(self) -> None:
        (self.box.home / ".claude").mkdir()
        (self.box.home / ".claude/output-styles").mkdir()
        (self.box.home / ".claude/output-styles/eli5.md").write_text("mine\n")
        result = self.box.make("relink", PACKAGES="claude")
        self.assertFailed(result)
        self.assertIn("CONFLICT  claude", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^ {12}.*eli5\.md")

    def test_hooks_configure_only_this_repository(self) -> None:
        result = self.box.make("hooks")
        self.assertExit(result, 0)
        self.assertEqual(self.box.git("config", "core.hooksPath").stdout.strip(), ".githooks")
        self.assertNotIn("agent-suite", result.stdout)


class GitIgnore(unittest.TestCase):
    """Runtime files in the harness packages, the old suite links and the residual checkout stay out of Git."""

    def ignored(self, path: str) -> bool:
        result = subprocess.run(["git", "-C", str(REPO), "check-ignore", "--no-index", "-q", path],
                                capture_output=True, text=True)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        return result.returncode == 0

    def test_runtime_files_in_the_harness_packages_are_ignored(self) -> None:
        for path in ("claude/.claude/.credentials.json", "claude/.claude/history.jsonl",
                     "claude/.claude/projects/x", "claude/.claude/settings.json", ".claude/worktrees/x",
                     "codex/.codex/auth.json", "codex/.codex/skills/.system/x/SKILL.md",
                     "antigravity/.gemini/oauth_creds.json", "antigravity/.gemini/config/auth.json"):
            with self.subTest(path=path):
                self.assertTrue(self.ignored(path))

    def test_the_old_suite_links_and_the_residual_checkout_are_ignored(self) -> None:
        for path in ("claude/.claude/CLAUDE.md", "claude/.claude/skills", "claude/.claude/agents",
                     "codex/.codex/AGENTS.md", "codex/.codex/skills/spec", "antigravity/.gemini/config/AGENTS.md",
                     "antigravity/.gemini/config/hooks", "agent-suite/", "agent-suite/skills/spec/SKILL.md"):
            with self.subTest(path=path):
                self.assertTrue(self.ignored(path))

    def test_personal_content_the_lock_and_the_stow_rules_are_not_ignored(self) -> None:
        for path in ("claude/.claude/output-styles/x.md", "claude/.stow-local-ignore", "agent-suite.lock"):
            with self.subTest(path=path):
                self.assertFalse(self.ignored(path))


class Retirement(unittest.TestCase):
    """This repository tracks no submodule and no second inventory of the suite's skills."""

    def tracked(self) -> list[str]:
        result = subprocess.run(["git", "-C", str(REPO), "ls-files", "--stage"], capture_output=True, text=True,
                                check=True)
        return result.stdout.splitlines()

    def test_no_gitlink_gitmodules_or_suite_paths_are_tracked(self) -> None:
        paths = [line.split("\t", 1)[1] for line in self.tracked()]
        self.assertEqual([line for line in self.tracked() if line.startswith("160000 ")], [])
        self.assertNotIn(".gitmodules", paths)
        self.assertEqual([p for p in paths if p == "agent-suite" or p.startswith(("agent-suite/", "codex/",
                                                                                 "antigravity/"))], [])

    def test_no_tracked_link_leads_into_the_suite(self) -> None:
        links = [line.split("\t", 1)[1] for line in self.tracked() if line.startswith("120000 ")]
        into_suite = [p for p in links if "agent-suite" in os.readlink(REPO / p)]
        self.assertEqual(into_suite, [])

    def test_the_legacy_repair_script_is_gone_and_nothing_refers_to_it(self) -> None:
        name = "links" + ".py"  # spelled apart so this file does not match itself
        self.assertFalse((REPO / "scripts" / name).exists())
        grep = subprocess.run(["git", "-C", str(REPO), "grep", "-l", "-F", name], capture_output=True, text=True)
        self.assertEqual(grep.stdout, "")


class PreCommitHook(SandboxTestCase):
    """The hook validates the staged pin offline; drift from the installation only warns."""

    def setUp(self) -> None:
        super().setUp()
        self.box.git("config", "core.hooksPath", ".githooks")
        self.lock = self.box.root / "agent-suite.lock"

    def stage_pin(self, text: str) -> None:
        self.lock.write_text(text)
        self.box.git("add", "agent-suite.lock")

    def pin(self, **fields: object) -> str:
        data = {"version": 1, "repository": "https://github.com/crallen/agent-suite.git", "revision": OTHER_SHA}
        data.update(fields)
        return json.dumps(data, indent=2) + "\n"

    def commit(self) -> subprocess.CompletedProcess[str]:
        return self.box.git("commit", "-q", "-m", "change", check=False)

    def install_stable(self, sha: str) -> None:
        store = self.box.home / ".local/share/agent-suite"
        (store / "versions" / sha).mkdir(parents=True)
        (store / "current").symlink_to(f"versions/{sha}")

    def test_valid_pin_commits_with_no_installation(self) -> None:
        self.stage_pin(self.pin())
        result = self.commit()
        self.assertExit(result, 0)
        self.assertEqual(result.stderr, "")

    def test_invalid_staged_pin_blocks_the_commit(self) -> None:
        for text, fragment in ((self.pin(repository="https://github.com/fork/agent-suite.git"), "repository must be"),
                               (self.pin(revision="main"), "revision must be")):
            with self.subTest(fragment=fragment):
                self.stage_pin(text)
                result = self.commit()
                self.assertFailed(result)
                self.assertIn(fragment, result.stderr)

    def test_the_staged_pin_is_checked_not_the_working_tree(self) -> None:
        self.stage_pin(self.pin(revision="main"))
        self.lock.write_text(self.pin())
        self.assertFailed(self.commit())

    def test_drift_from_the_installed_stable_version_only_warns(self) -> None:
        self.install_stable(PINNED)
        self.stage_pin(self.pin())
        result = self.commit()
        self.assertExit(result, 0)
        self.assertIn("warning", result.stderr)
        self.assertIn(PINNED, result.stderr)

    def test_removing_the_lock_is_blocked(self) -> None:
        self.box.git("rm", "-q", "agent-suite.lock")
        result = self.commit()
        self.assertFailed(result)
        self.assertIn("removes agent-suite.lock", result.stderr)

    def test_other_commits_skip_the_check(self) -> None:
        self.lock.write_text("not json\n")  # unstaged: the hook never reads it
        (self.box.root / "notes.txt").write_text("hello\n")
        self.box.git("add", "notes.txt")
        self.assertExit(self.commit(), 0)

    def test_the_clone_local_hook_still_runs_first(self) -> None:
        local = self.box.root / ".git/hooks/pre-commit"
        local.write_text("#!/bin/sh\necho local hook >&2\nexit 1\n")
        local.chmod(0o755)
        self.stage_pin(self.pin())
        result = self.commit()
        self.assertFailed(result)
        self.assertIn("local hook", result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
