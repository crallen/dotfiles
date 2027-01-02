#!/usr/bin/env python3
"""Migration rehearsals: this repo's move from the agent-suite submodule to the pinned installer.

Every scenario runs real GNU Stow, Make, Git and the pinned agent-suite
installer in a disposable HOME against a disposable clone of this repository:

- direct migration from the legacy layout (the submodule plus per-package
  Stow links, set up by the legacy revision's own `make install`) through the
  transition pull and the current `make install`, across the Section 4 matrix;
- real Stow install and restow of Claude's personal content, with the legacy
  package entries present and then removed;
- the documented return to legacy Stow;
- the documented preservation of local work in the submodule checkout, and the
  transition and retirement pulls under both `submodule.recurse` settings.

"Current" is this checkout's HEAD plus its uncommitted and untracked changes,
committed into the disposable origin. "Legacy" is LEGACY below, the last revision
that stowed the suite. The suite itself comes from a bare clone of the public
repository, so these tests need the network, and fail loudly rather than skip
without it, or without Stow, Make, Git or Python 3.12.

    python3 scripts/test_agent_suite.py
"""

from __future__ import annotations

import glob
import json
import re
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SUITE_URL = "https://github.com/crallen/agent-suite.git"
PIN = json.loads((REPO / "agent-suite.lock").read_text())["revision"]
# The legacy arrangement: the submodule, its tracked package links and scripts/links.py.
LEGACY = "b171aa2"
ALL_PACKAGES = "antigravity claude codex ghostty neovim starship t3code tmux zsh"
HARNESSES = ("claude", "codex", "antigravity")
TIMEOUT = 300

# The legacy links each harness package tracked: home entry -> path in the suite checkout.
LEGACY_FIXED = {
    "claude": {".claude/agents": "platforms/claude/agents", ".claude/skills": "skills",
               ".claude/CLAUDE.md": "platforms/claude/CLAUDE.md"},
    "codex": {".codex/AGENTS.md": "platforms/codex/AGENTS.md"},
    "antigravity": {f".gemini/config/{name}": f"platforms/antigravity/{name}"
                    for name in ("AGENTS.md", "skills", "hooks.json", "hooks")},
}
PACKAGE_ROOT = {"claude": "claude/.claude", "codex": "codex/.codex", "antigravity": "antigravity/.gemini/config"}

# Synthetic personal content a machine carries beside the suite. None of it is real data.
PERSONAL = {
    ".claude/history.jsonl": '{"display":"synthetic history"}\n',
    ".claude/plugins/known_marketplaces.json": '{"synthetic-marketplace": {}}\n',
    ".claude/projects/synthetic/session.jsonl": '{"synthetic": true}\n',
    ".codex/config.toml": 'model = "synthetic"\n',
    ".codex/auth.json": '{"token": "synthetic-not-a-secret"}\n',
    ".codex/skills/.system/bundled-skill/SKILL.md": "---\nname: bundled-skill\n---\nsynthetic bundled skill\n",
    ".codex/skills/my-codex-skill/SKILL.md": "---\nname: my-codex-skill\n---\nsynthetic personal skill\n",
    ".gemini/settings.json": '{"synthetic": "gemini"}\n',
    ".gemini/config/config.json": '{"synthetic": "antigravity"}\n',
    ".gemini/config/mcp_config.json": '{"mcpServers": {}}\n',
    "notes/unrelated.txt": "synthetic unrelated file\n",
}
PERSONAL_STYLE = "---\nname: synthetic-personal\ndescription: synthetic\n---\nA synthetic personal style.\n"
SETTINGS_MARKER = "x-synthetic-personal"

# The installer's storage; everything else in a home is compared byte for byte.
INSTALLER_PATHS = (".local/share/agent-suite", ".local/state/agent-suite", ".local/bin/agent-suite",
                   ".cache/agent-suite")

FIXTURES: "Fixtures | None" = None


# ---------------------------------------------------------------- module fixtures


def _require_tools() -> None:
    missing = [tool for tool in ("git", "make", "stow") if shutil.which(tool) is None]
    if missing:
        raise RuntimeError(f"these rehearsals need {', '.join(missing)} on PATH; they never skip")
    if sys.version_info < (3, 12):
        raise RuntimeError("these rehearsals need Python 3.12 or newer, the installer's minimum")


def _git(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None,
         check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(["git", *args], cwd=cwd, env=env or _base_env(), capture_output=True, text=True,
                            timeout=TIMEOUT)
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}:\n{result.stdout}{result.stderr}")
    return result


def _base_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GIT_", "XDG_", "MAKE", "FAKE_"))
           and k not in ("MFLAGS", "STOW_DIR", "PACKAGES", "STOW_PKGS", "DRY_RUN", "REV")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0",
               GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
               GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com",
               # The legacy submodule is cloned from a local bare repository.
               GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="protocol.file.allow", GIT_CONFIG_VALUE_0="always")
    return env


class Fixtures:
    """Shared, read-only after setup: the suite upstream and the dotfiles origin."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.suite = tmp / "suite.git"
        self.origin = tmp / "origin.git"
        clone = subprocess.run(["git", "clone", "--quiet", "--bare", SUITE_URL, str(self.suite)],
                               env=_base_env(), capture_output=True, text=True, timeout=TIMEOUT)
        if clone.returncode != 0:
            raise RuntimeError(f"cannot clone {SUITE_URL}; these rehearsals need the network and never "
                               f"skip:\n{clone.stderr}")
        # Fetched, not cloned: a CI checkout may have a detached HEAD and no local branches.
        _git("init", "--quiet", "--bare", str(self.origin))
        _git("fetch", "--quiet", "--no-tags", str(REPO), "+HEAD:refs/heads/under-test", cwd=self.origin)
        found = _git("rev-parse", "--verify", "--quiet", f"{LEGACY}^{{commit}}", cwd=self.origin, check=False)
        if found.returncode != 0:
            raise RuntimeError(f"the legacy revision {LEGACY} is not in this checkout's history; "
                               "a shallow clone needs a full fetch (actions/checkout fetch-depth: 0)")
        self.legacy = found.stdout.strip()
        self.gitlink = _git("rev-parse", f"{self.legacy}:agent-suite", cwd=self.origin).stdout.strip()
        for sha in (PIN, self.gitlink):
            _git("cat-file", "-e", f"{sha}^{{commit}}", cwd=self.suite)
        self.current = self._commit_worktree()
        _git("merge-base", "--is-ancestor", self.legacy, self.current, cwd=self.origin)
        _git("update-ref", "refs/heads/main", self.legacy, cwd=self.origin)
        _git("symbolic-ref", "HEAD", "refs/heads/main", cwd=self.origin)
        self.retire = self._commit_retirement()

    def _commit_worktree(self) -> str:
        """Commit this checkout's working tree onto its HEAD in the origin, as refs/heads/current."""
        scratch = self.tmp / "scratch"
        head = _git("rev-parse", "HEAD", cwd=REPO).stdout.strip()
        _git("clone", "--quiet", "--no-checkout", "--branch", "under-test", str(self.origin), str(scratch))
        _git("-c", "advice.detachedHead=false", "checkout", "--quiet", "--detach", head, cwd=scratch)
        changed = _git("diff", "--name-only", "-z", "HEAD", cwd=REPO).stdout.split("\0")
        untracked = _git("ls-files", "--others", "--exclude-standard", "-z", cwd=REPO).stdout.split("\0")
        for name in filter(None, changed + untracked):
            if name == "agent-suite" or name.startswith("agent-suite/"):
                continue
            source, target = REPO / name, scratch / name
            if target.is_symlink() or target.is_file():
                target.unlink()
            if source.is_symlink() or source.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target, follow_symlinks=False)
        _git("add", "--all", "--", ".", ":!agent-suite", cwd=scratch)
        _git("commit", "--quiet", "--allow-empty", "-m", "test: the working tree under test", cwd=scratch)
        _git("push", "--quiet", "origin", "HEAD:refs/heads/current", cwd=scratch)
        return _git("rev-parse", "HEAD", cwd=scratch).stdout.strip()

    def _commit_retirement(self) -> str:
        """A stand-in for the retirement commit on top of current, as refs/heads/retire.

        Only the index entry goes (`git rm --cached`), the .gitmodules entry is
        edited explicitly, and the residual checkout is ignored.
        """
        scratch = self.tmp / "scratch"
        _git("-c", "advice.detachedHead=false", "checkout", "--quiet", "--detach", self.current, cwd=scratch)
        _git("rm", "--cached", "--quiet", "--", "agent-suite", cwd=scratch)
        _git("config", "--file", ".gitmodules", "--remove-section", "submodule.agent-suite", cwd=scratch)
        if not (scratch / ".gitmodules").read_text().strip():
            _git("rm", "--quiet", "--force", "--", ".gitmodules", cwd=scratch)
        else:
            _git("add", ".gitmodules", cwd=scratch)
        with open(scratch / ".gitignore", "a") as handle:
            handle.write("\n# The residual submodule checkout.\n/agent-suite/\n")
        _git("add", ".gitignore", cwd=scratch)
        _git("commit", "--quiet", "-m", "test: retire the submodule", cwd=scratch)
        _git("push", "--quiet", "origin", "HEAD:refs/heads/retire", cwd=scratch)
        return _git("rev-parse", "HEAD", cwd=scratch).stdout.strip()


def setUpModule() -> None:
    global FIXTURES
    _require_tools()
    tmp = tempfile.TemporaryDirectory(prefix="test-agent-suite-")
    unittest.addModuleCleanup(_cleanup, tmp)
    FIXTURES = Fixtures(Path(tmp.name).resolve())


def _cleanup(tmp: tempfile.TemporaryDirectory) -> None:
    _make_writable(Path(tmp.name))
    tmp.cleanup()


def _make_writable(root: Path) -> None:
    """The installer seals its versions read-only; open them up so cleanup can remove them."""
    for path, dirs, _files in os.walk(root):
        for name in dirs:
            full = os.path.join(path, name)
            if not os.path.islink(full):
                os.chmod(full, os.stat(full).st_mode | stat.S_IRWXU)


# ---------------------------------------------------------------- one machine


class Machine:
    """A disposable home with a dotfiles clone at ~/dotfiles, tracking the disposable origin."""

    def __init__(self, tmp: Path, fixtures: Fixtures) -> None:
        self.tmp = tmp
        self.fx = fixtures
        self.home = tmp / "home"
        self.root = self.home / "dotfiles"
        self.t3_log = tmp / "t3.log"
        self.home.mkdir()
        self.env = _base_env()
        self.env.update(
            HOME=str(self.home),
            XDG_CONFIG_HOME=str(self.home / ".config"),
            XDG_DATA_HOME=str(self.home / ".local/share"),
            XDG_STATE_HOME=str(self.home / ".local/state"),
            XDG_CACHE_HOME=str(self.home / ".cache"),
        )
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"
        # The T3 Code service step must never reach the real user session or network.
        self._script(bin_dir / "systemctl", "exit 3")
        self._script(bin_dir / "loginctl", "echo yes")
        self._script(bin_dir / "npx", 'echo "npx must not run in a rehearsal" >&2; exit 1')
        self._script(self.home / ".local/bin/t3", f'echo "$*" >> "{self.t3_log}"')
        _git("clone", "--quiet", "--no-local", str(fixtures.origin), str(self.root), env=self.env)
        self.git("config", "submodule.agent-suite.url", str(fixtures.suite))

    @staticmethod
    def _script(path: Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    # -- commands

    def git(self, *args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        return _git(*args, cwd=cwd or self.root, env=self.env, check=check)

    def make(self, *args: str, packages: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["make", "--no-print-directory", *args, f"PACKAGES={packages}"], cwd=self.root,
                              env=self.env, capture_output=True, text=True, timeout=TIMEOUT)

    def sh(self, script: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["sh", "-eu", "-c", script], cwd=cwd or self.root, env=self.env,
                              capture_output=True, text=True, timeout=TIMEOUT)

    def transition(self, ref: str = "current") -> None:
        """The documented transition pull: recursion off whatever the local default."""
        self.git("-c", "submodule.recurse=false", "pull", "--quiet", "--no-recurse-submodules", "--ff-only",
                 "origin", ref)

    def t3_calls(self) -> list[str]:
        return self.t3_log.read_text().splitlines() if self.t3_log.exists() else []

    # -- states

    def seed_personal(self) -> None:
        """Personal content a machine has before it ever ran make: the harnesses created their roots."""
        for rel, text in PERSONAL.items():
            path = self.home / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        (self.home / ".claude").mkdir(exist_ok=True)

    def seed_package_settings(self) -> bytes:
        """A synthetic personal settings.json in the claude package, as a legacy machine keeps it."""
        example = _git("show", f"{self.fx.gitlink}:platforms/claude/settings.json.example",
                       cwd=self.fx.suite).stdout
        data = json.loads(example)
        data[SETTINGS_MARKER] = "synthetic personal preference"
        payload = (json.dumps(data, indent=2) + "\n").encode()
        (self.root / "claude/.claude/settings.json").write_bytes(payload)
        return payload

    def legacy_install(self, packages: str = ALL_PACKAGES, settings: bool = True) -> bytes | None:
        """The legacy layout: personal content, then the legacy revision's own make install."""
        self.seed_personal()
        payload = self.seed_package_settings() if settings else None
        result = self.make("install", packages=packages)
        if result.returncode != 0:
            raise AssertionError(f"legacy make install failed:\n{result.stdout}\n{result.stderr}")
        return payload

    # -- observations

    def snapshot(self, skip_installer: bool = True) -> dict[str, tuple]:
        """Every path under ~ except the dotfiles clone and, by default, the installer's storage."""
        skipped = {"dotfiles"} | (set(INSTALLER_PATHS) if skip_installer else set())
        found: dict[str, tuple] = {}
        for path, dirs, files in os.walk(self.home):
            rel_dir = os.path.relpath(path, self.home)
            for name in list(dirs):
                rel = os.path.normpath(os.path.join(rel_dir, name))
                if rel in skipped:
                    dirs.remove(name)
                elif os.path.islink(os.path.join(path, name)):
                    found[rel] = ("link", os.readlink(os.path.join(path, name)))
                    dirs.remove(name)
                elif not any(p.startswith(rel + os.sep) for p in skipped):  # the installer creates these
                    found[rel] = ("dir",)
            for name in files:
                rel = os.path.normpath(os.path.join(rel_dir, name))
                full = os.path.join(path, name)
                if rel in skipped:
                    continue
                if os.path.islink(full):
                    found[rel] = ("link", os.readlink(full))
                else:
                    found[rel] = ("file", Path(full).read_bytes(), stat.S_IMODE(os.lstat(full).st_mode))
        return found

    def resolve(self, rel: str) -> str:
        return os.path.realpath(self.home / rel)


def _tree_names(fixtures: Fixtures, revision: str, path: str) -> list[str]:
    return _git("ls-tree", "--name-only", f"{revision}:{path}", cwd=fixtures.suite).stdout.split()


def expected_suite_entries(fixtures: Fixtures, harness: str) -> dict[str, str]:
    """Home entry -> path in the pinned suite tree, for every entry the installer owns."""
    if harness == "claude":
        entries = {".claude/CLAUDE.md": "platforms/claude/CLAUDE.md"}
        entries.update({f".claude/agents/{n}": f"platforms/claude/agents/{n}"
                        for n in _tree_names(fixtures, PIN, "platforms/claude/agents")})
        entries.update({f".claude/skills/{n}": f"skills/{n}" for n in _tree_names(fixtures, PIN, "skills")})
        return entries
    if harness == "codex":
        entries = {".codex/AGENTS.md": "platforms/codex/AGENTS.md"}
        entries.update({f".codex/skills/{n}": f"platforms/codex/skills/{n}"
                        for n in _tree_names(fixtures, PIN, "platforms/codex/skills")})
        return entries
    return {f".gemini/config/{n}": f"platforms/antigravity/{n}" for n in ("AGENTS.md", "skills", "hooks.json", "hooks")}


def expected_legacy_entries(machine: Machine, harness: str) -> dict[str, str]:
    """Home entry -> the absolute path in the submodule checkout its legacy link resolves to."""
    suite = machine.root / "agent-suite"
    entries = {rel: os.path.realpath(suite / src) for rel, src in LEGACY_FIXED[harness].items()}
    if harness == "codex":
        for name in _tree_names(machine.fx, machine.fx.gitlink, "platforms/codex/skills"):
            entries[f".codex/skills/{name}"] = os.path.realpath(suite / "platforms/codex/skills" / name)
    return entries


# ---------------------------------------------------------------- assertions


class RehearsalCase(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        assert FIXTURES is not None
        tmp = tempfile.TemporaryDirectory(prefix="machine-")
        self.addCleanup(_cleanup, tmp)
        self.m = Machine(Path(tmp.name).resolve(), FIXTURES)

    def assertExit(self, result: subprocess.CompletedProcess[str], code: int) -> None:
        self.assertEqual(result.returncode, code,
                         f"exit {result.returncode}, expected {code}\nstdout:\n{result.stdout}\n"
                         f"stderr:\n{result.stderr}")

    def assertFailed(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertNotEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")

    def assertSuiteInstalled(self, *harnesses: str) -> None:
        """Every selected entry resolves into the pinned version, and never into the dotfiles clone."""
        version = os.path.realpath(self.m.home / ".local/share/agent-suite/versions" / PIN)
        for harness in harnesses:
            for rel, src in expected_suite_entries(self.m.fx, harness).items():
                with self.subTest(harness=harness, entry=rel):
                    self.assertTrue(os.path.islink(self.m.home / rel), f"~/{rel} is not a link")
                    self.assertEqual(self.m.resolve(rel), os.path.realpath(os.path.join(version, src)))
                    self.assertTrue(self.m.resolve(rel).startswith(version + os.sep))
        for root in (".claude", ".claude/skills", ".claude/agents") if "claude" in harnesses else ():
            self.assertTrue((self.m.home / root).is_dir() and not (self.m.home / root).is_symlink(),
                            f"~/{root} is not a real directory")

    def assertLegacyLinks(self, *harnesses: str) -> None:
        for harness in harnesses:
            for rel, target in expected_legacy_entries(self.m, harness).items():
                with self.subTest(harness=harness, entry=rel):
                    self.assertTrue(os.path.islink(self.m.home / rel), f"~/{rel} is not a link")
                    self.assertEqual(self.m.resolve(rel), target)

    def assertPersonalPreserved(self) -> None:
        for rel, text in PERSONAL.items():
            with self.subTest(personal=rel):
                path = self.m.home / rel
                self.assertFalse(path.is_symlink())
                self.assertEqual(path.read_bytes(), text.encode())

    def assertStylesResolve(self, *extra: str) -> None:
        styles = self.m.root / "claude/.claude/output-styles"
        for name in ["eli5.md", *extra]:
            with self.subTest(style=name):
                live = self.m.home / ".claude/output-styles" / name
                self.assertEqual(os.path.realpath(live), os.path.realpath(styles / name))
                self.assertEqual(live.read_bytes(), (styles / name).read_bytes())
        self.assertFalse((self.m.home / ".claude").is_symlink(), "~/.claude folded into the repo")

    def assertSettingsMigrated(self, payload: bytes) -> None:
        live = self.m.home / ".claude/settings.json"
        self.assertFalse(live.is_symlink())
        self.assertEqual(live.read_bytes(), payload)
        self.assertEqual(stat.S_IMODE(live.stat().st_mode), 0o600)
        self.assertFalse((self.m.root / "claude/.claude/settings.json").exists(), "the package copy remains")
        backups = glob.glob(str(self.m.home / ".local/state/agent-suite/backups/*/settings.json"))
        self.assertEqual(len(backups), 1, backups)
        self.assertEqual(Path(backups[0]).read_bytes(), payload)
        self.assertEqual(stat.S_IMODE(os.stat(backups[0]).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(backups[0])).st_mode), 0o700)
        for storage in INSTALLER_PATHS:
            for path in glob.glob(str(self.m.home / storage / "**"), recursive=True):
                if os.path.isfile(path) and not os.path.islink(path) and "/backups/" not in path:
                    with self.subTest(storage_file=path):
                        self.assertNotIn(SETTINGS_MARKER.encode(), Path(path).read_bytes())

    def assertStoppedBeforeStowAndService(self, result: subprocess.CompletedProcess[str], before: dict) -> None:
        self.assertFailed(result)
        self.assertIn("Stow and the T3 Code service were skipped", result.stdout)
        self.assertNotIn("stowed", result.stdout)
        self.assertEqual(self.m.t3_calls(), [], "the T3 Code service step ran")
        self.assertHomeUnchanged(before)

    def assertHomeUnchanged(self, before: dict, skip_installer: bool = True) -> None:
        after = self.m.snapshot(skip_installer)
        changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        self.assertEqual(changed, [], "changed under ~: " + ", ".join(
            f"{k}: {before.get(k, ('absent',))[:2]} -> {after.get(k, ('absent',))[:2]}" for k in changed[:20]))


# ---------------------------------------------------------------- direct migration


class DirectMigrationTest(RehearsalCase):
    """Legacy make install, the transition pull with recursion off, then the current make install."""

    def test_complete_legacy_layout_migrates_every_harness_and_keeps_personal_content(self) -> None:
        payload = self.m.legacy_install()
        (self.m.root / "claude/.claude/output-styles/personal.md").write_text(PERSONAL_STYLE)
        self.m.t3_log.unlink(missing_ok=True)
        self.assertLegacyLinks(*HARNESSES)

        self.m.transition()
        result = self.m.make("install", packages=ALL_PACKAGES)

        self.assertExit(result, 0)
        self.assertIn("adopted", result.stderr + result.stdout)
        self.assertSuiteInstalled(*HARNESSES)
        self.assertPersonalPreserved()
        self.assertSettingsMigrated(payload)
        self.assertStylesResolve("personal.md")
        self.assertEqual(self.m.t3_calls(), ["service install"])
        for dotfile in (".zshrc", ".tmux.conf", ".config/starship.toml"):
            self.assertTrue(os.path.realpath(self.m.home / dotfile).startswith(str(self.m.root) + os.sep))
        self.assertExit(self.m.make("check", packages=ALL_PACKAGES), 0)
        self.assertEqual(self.m.git("status", "--porcelain", "--untracked-files=no").stdout, "")

    def test_repeat_migration_changes_nothing(self) -> None:
        self.m.legacy_install()
        self.m.transition()
        self.assertExit(self.m.make("install", packages=ALL_PACKAGES), 0)
        before = self.m.snapshot()
        versions = sorted(os.listdir(self.m.home / ".local/share/agent-suite/versions"))

        result = self.m.make("install", packages=ALL_PACKAGES)

        self.assertExit(result, 0)
        self.assertNotIn("adopt", result.stdout + result.stderr)
        self.assertHomeUnchanged(before)
        self.assertEqual(sorted(os.listdir(self.m.home / ".local/share/agent-suite/versions")), versions)
        self.assertSuiteInstalled(*HARNESSES)
        self.assertExit(self.m.make("check", packages=ALL_PACKAGES), 0)

    def test_partial_selection_migrates_only_the_selected_harness(self) -> None:
        payload = self.m.legacy_install()
        self.m.transition()

        result = self.m.make("install", packages="codex zsh")

        self.assertExit(result, 0)
        self.assertSuiteInstalled("codex")
        self.assertLegacyLinks("claude", "antigravity")
        self.assertEqual((self.m.home / ".claude/settings.json").read_bytes(), payload)
        self.assertTrue((self.m.home / ".claude/settings.json").is_symlink(), "unselected settings moved")
        self.assertPersonalPreserved()
        self.assertExit(self.m.make("check", packages="codex zsh"), 0)

    def test_no_selected_harness_skips_the_suite_and_keeps_the_legacy_links(self) -> None:
        self.m.legacy_install()
        self.m.transition()
        self.m.t3_log.unlink(missing_ok=True)

        result = self.m.make("install", packages="tmux zsh t3code")

        self.assertExit(result, 0)
        self.assertIn("no harness selected", result.stderr)
        for path in INSTALLER_PATHS:
            self.assertFalse((self.m.home / path).exists(), path)
        self.assertLegacyLinks(*HARNESSES)
        self.assertPersonalPreserved()
        self.assertEqual(self.m.t3_calls(), ["service install"])

    def test_one_missing_skill_is_installed(self) -> None:
        self.m.legacy_install()
        (self.m.home / ".codex/skills/spec").unlink()
        self.m.transition()

        self.assertExit(self.m.make("install", packages=ALL_PACKAGES), 0)

        self.assertSuiteInstalled(*HARNESSES)
        self.assertPersonalPreserved()

    def test_real_file_conflict_stops_before_stow_and_service(self) -> None:
        self.m.legacy_install()
        (self.m.home / ".codex/AGENTS.md").unlink()
        (self.m.home / ".codex/AGENTS.md").write_text("synthetic personal instructions\n")
        (self.m.home / ".tmux.conf").unlink()  # so a Stow run would show
        self.m.t3_log.unlink(missing_ok=True)
        self.m.transition()
        before = self.m.snapshot()

        result = self.m.make("install", packages=ALL_PACKAGES)

        self.assertStoppedBeforeStowAndService(result, before)
        self.assertIn(".codex/AGENTS.md", result.stdout + result.stderr)
        self.assertLegacyLinks("claude", "antigravity")

    def test_stow_failure_fails_make_after_the_suite_installs(self) -> None:
        self.m.legacy_install(packages="antigravity claude codex zsh")
        (self.m.home / ".tmux.conf").write_text("# synthetic machine-local tmux config\n")
        self.m.t3_log.unlink(missing_ok=True)
        self.m.transition()

        result = self.m.make("install", packages="antigravity claude codex tmux zsh t3code")

        self.assertFailed(result)
        self.assertIn("CONFLICT  tmux", result.stdout)
        self.assertIn("stowed    zsh", result.stdout)
        self.assertEqual((self.m.home / ".tmux.conf").read_text(), "# synthetic machine-local tmux config\n")
        self.assertSuiteInstalled(*HARNESSES)
        self.assertEqual(self.m.t3_calls(), [], "the T3 Code service ran after a Stow failure")

    def test_unmanaged_children_in_the_legacy_claude_skills_stop_before_stow_and_service(self) -> None:
        self.m.legacy_install()
        suite = self.m.root / "agent-suite"
        children = {"skills/synced/note.md": "synthetic synced skill\n",
                    "skills/my-own-skill/SKILL.md": "---\nname: my-own-skill\n---\nsynthetic\n",
                    "platforms/claude/agents/my-agent.md": "synthetic personal agent\n"}
        for rel, text in children.items():
            (suite / rel).parent.mkdir(parents=True, exist_ok=True)
            (suite / rel).write_text(text)
        self.m.t3_log.unlink(missing_ok=True)
        self.m.transition()
        before = self.m.snapshot()

        result = self.m.make("install", packages=ALL_PACKAGES)

        self.assertStoppedBeforeStowAndService(result, before)
        output = result.stdout + result.stderr
        for name in ("synced", "my-own-skill", "my-agent.md"):
            self.assertIn(name, output)
        for rel, text in children.items():
            self.assertEqual((suite / rel).read_text(), text)
        self.assertLegacyLinks(*HARNESSES)

    def test_skipped_transition_with_dangling_package_links_fails_closed(self) -> None:
        """The machine jumps past the transition: the package links are gone, the checkout remains."""
        self.m.legacy_install()
        self.m.t3_log.unlink(missing_ok=True)
        self.m.transition()
        for harness, package in PACKAGE_ROOT.items():
            for entry in (self.m.root / package).iterdir():
                if entry.is_symlink():
                    entry.unlink()
            skills = self.m.root / package / "skills"
            if harness == "codex":
                for entry in skills.iterdir():
                    if entry.is_symlink():
                        entry.unlink()
        before = self.m.snapshot()

        result = self.m.make("install", packages=ALL_PACKAGES)

        self.assertStoppedBeforeStowAndService(result, before)
        output = result.stdout + result.stderr
        self.assertIn("Relocate by hand", output)
        self.assertIn(str(self.m.root / "agent-suite/skills"), output)
        self.assertIn(str(self.m.root / "agent-suite/platforms/claude/agents"), output)

    def test_skipped_transition_without_the_submodule_checkout_fails_closed(self) -> None:
        self.m.legacy_install()
        self.m.t3_log.unlink(missing_ok=True)
        self.m.transition()
        suite = self.m.root / "agent-suite"
        for entry in suite.iterdir():
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        before = self.m.snapshot()

        result = self.m.make("install", packages=ALL_PACKAGES)

        self.assertStoppedBeforeStowAndService(result, before)
        output = result.stdout + result.stderr
        self.assertIn("Relocate by hand", output)
        for entry in ("skills", "agents"):
            self.assertIn(f"move only the link {self.m.home}/.claude/{entry} aside", output)

    def test_runtime_files_in_the_harness_packages_stay_ignored(self) -> None:
        self.m.transition()
        for rel in ("codex/.codex/auth.json", "antigravity/.gemini/auth.json",
                    "antigravity/.gemini/config/auth.json", "claude/.claude/settings.json"):
            with self.subTest(path=rel):
                (self.m.root / rel).parent.mkdir(parents=True, exist_ok=True)
                (self.m.root / rel).write_text('{"token": "synthetic-not-a-secret"}\n')
                self.assertExit(self.m.git("check-ignore", "--quiet", "--", rel, check=False), 0)
        self.assertEqual(self.m.git("status", "--porcelain", "--untracked-files=all").stdout, "")


# ---------------------------------------------------------------- real restows


class RestowTest(RehearsalCase):
    """Actual Stow install and restow of Claude's personal content."""

    def assertClaudeStowedOnlyPersonal(self) -> None:
        self.assertStylesResolve()
        for entry in ("skills", "agents", "CLAUDE.md", "settings.json"):
            with self.subTest(entry=entry):
                resolved = self.m.resolve(f".claude/{entry}")
                self.assertFalse(resolved.startswith(str(self.m.root) + os.sep), f"~/.claude/{entry} -> {resolved}")

    def test_install_and_restow_with_legacy_entries_present_then_removed(self) -> None:
        self.m.transition()  # a fresh machine on the current revision, legacy package links still tracked
        self.assertExit(self.m.make("install", packages="claude"), 0)
        self.assertClaudeStowedOnlyPersonal()
        # A package settings copy put back by hand is never stowed over the live file.
        live = (self.m.home / ".claude/settings.json").read_bytes()
        (self.m.root / "claude/.claude/settings.json").write_text('{"x-synthetic-package-copy": true}\n')
        self.assertExit(self.m.make("relink", packages="claude"), 0)
        self.assertClaudeStowedOnlyPersonal()
        self.assertEqual((self.m.home / ".claude/settings.json").read_bytes(), live)

        for entry in ("skills", "agents", "CLAUDE.md"):
            self.m.git("rm", "--quiet", "--", f"claude/.claude/{entry}")
        self.m.git("commit", "--quiet", "-m", "test: drop the legacy claude links")

        self.assertExit(self.m.make("relink", packages="claude"), 0)
        self.assertClaudeStowedOnlyPersonal()
        self.assertExit(self.m.make("install", packages="claude"), 0)
        self.assertClaudeStowedOnlyPersonal()
        self.assertSuiteInstalled("claude")
        self.assertExit(self.m.make("check", packages="claude"), 0)

    def test_migrated_styles_resolve_through_install_and_relink(self) -> None:
        self.m.legacy_install()
        (self.m.root / "claude/.claude/output-styles/personal.md").write_text(PERSONAL_STYLE)
        self.m.transition()

        self.assertExit(self.m.make("install", packages=ALL_PACKAGES), 0)
        self.assertStylesResolve("personal.md")
        self.assertExit(self.m.make("relink", packages=ALL_PACKAGES), 0)
        self.assertStylesResolve("personal.md")
        self.assertExit(self.m.make("install", packages=ALL_PACKAGES), 0)
        self.assertStylesResolve("personal.md")
        self.assertSuiteInstalled(*HARNESSES)

    def test_restow_keeps_claude_a_real_directory_when_it_holds_only_styles(self) -> None:
        self.m.transition()
        (self.m.home / ".claude").mkdir()
        self.assertExit(self.m.make("stow", packages="claude"), 0)
        restow = subprocess.run(["stow", "--restow", "--no-folding", "claude"], cwd=self.m.root, env=self.m.env,
                                capture_output=True, text=True, timeout=TIMEOUT)
        self.assertExit(restow, 0)
        self.assertStylesResolve()
        self.assertTrue((self.m.home / ".claude/output-styles").is_dir())
        self.assertFalse((self.m.home / ".claude/output-styles").is_symlink())


# ---------------------------------------------------------------- reversal


# The documented procedures are run exactly as README.md gives them, so the
# rehearsal and the instructions cannot drift apart.
def readme_block(first_line: str) -> str:
    """The shell block in README.md whose first line starts with `first_line`, dedented."""
    text = (REPO / "README.md").read_text()
    for match in re.finditer(r"^( *)```sh\n(.*?)^\1```", text, re.MULTILINE | re.DOTALL):
        indent = len(match.group(1))
        block = "".join(line[indent:] for line in match.group(2).splitlines(keepends=True))
        if block.startswith(first_line):
            return block
    raise AssertionError(f"README.md has no sh block starting with {first_line!r}")


SETTINGS_FROM_LIVE = "cp -p ~/.claude/settings.json claude/.claude/settings.json"
SETTINGS_FROM_BACKUP = 'backup=$(ls -t "${XDG_STATE_HOME:-$HOME/.local/state}"/agent-suite/backups/'
REVERSAL = "~/.local/bin/agent-suite uninstall"
PRESERVE = "backup=$(mktemp -d ~/agent-suite-backup."
FOLDED_ROOT = "pkg=codex/.codex root=~/.codex"
RELOCATE_CLAUDE = "backup=$(mktemp -d ~/claude-entries."


class RecoveryTest(RehearsalCase):
    """The README's recovery procedures for the layouts the installer refuses, run verbatim."""

    def test_folded_codex_root_recovers_through_the_readme_procedure(self) -> None:
        self.m.transition()
        package = self.m.root / "codex/.codex"
        tracked = self.m.git("ls-files", "--", "codex/.codex").stdout
        codex = self.m.home / ".codex"
        codex.symlink_to(os.path.relpath(package, self.m.home))
        runtime = {"auth.json": '{"token": "synthetic-not-a-secret"}\n', "config.toml": 'model = "synthetic"\n',
                   "sessions/synthetic.jsonl": '{"synthetic": true}\n',
                   "skills/my-codex-skill/SKILL.md": "---\nname: my-codex-skill\n---\nsynthetic\n"}
        for rel, text in runtime.items():  # Codex writes through the fold, into the package
            (codex / rel).parent.mkdir(parents=True, exist_ok=True)
            (codex / rel).write_text(text)
        before = self.m.snapshot()

        refused = self.m.make("install", packages="codex t3code")

        self.assertStoppedBeforeStowAndService(refused, before)
        self.assertIn(".codex", refused.stdout + refused.stderr)
        self.assertTrue(codex.is_symlink())

        recovery = self.m.sh(readme_block(FOLDED_ROOT))

        self.assertExit(recovery, 0)
        self.assertEqual(recovery.stdout, "", "ignored runtime files remain in the package")
        self.assertTrue(codex.is_dir() and not codex.is_symlink())
        self.assertFalse((package / "auth.json").exists())
        self.assertExit(self.m.make("install", packages=ALL_PACKAGES), 0)
        self.assertSuiteInstalled(*HARNESSES)
        for rel, text in runtime.items():
            with self.subTest(runtime=rel):
                self.assertFalse((codex / rel).is_symlink())
                self.assertEqual((codex / rel).read_text(), text)
        backups = list(self.m.home.glob("harness-backup.*"))
        self.assertEqual(len(backups), 1, backups)
        self.assertEqual((backups[0] / "auth.json").read_text(), runtime["auth.json"])
        self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o700)
        self.assertEqual(self.m.git("ls-files", "--", "codex/.codex").stdout, tracked)
        self.assertEqual(self.m.git("log", "--all", "--format=", "--name-only", "--", "*auth.json").stdout, "")
        self.assertExit(self.m.make("check", packages=ALL_PACKAGES), 0)

    def test_claude_data_in_the_legacy_links_relocates_through_the_readme_procedure(self) -> None:
        self.m.legacy_install()
        suite = self.m.root / "agent-suite"
        children = {"skills/synced/note.md": ("skills/synced/note.md", "synthetic synced skill\n"),
                    "skills/my-own-skill/SKILL.md": ("skills/my-own-skill/SKILL.md",
                                                     "---\nname: my-own-skill\n---\nsynthetic\n"),
                    "platforms/claude/agents/my-agent.md": ("agents/my-agent.md", "synthetic personal agent\n")}
        for rel, (_live, text) in children.items():
            (suite / rel).parent.mkdir(parents=True, exist_ok=True)
            (suite / rel).write_text(text)
        self.m.transition()
        self.assertFailed(self.m.make("install", packages=ALL_PACKAGES))

        relocation = self.m.sh(readme_block(RELOCATE_CLAUDE))

        self.assertExit(relocation, 0)
        for name in ("synced", "my-own-skill", "my-agent.md"):
            self.assertIn(name, relocation.stdout)
        result = self.m.make("install", packages=ALL_PACKAGES)
        self.assertExit(result, 0)
        self.assertSuiteInstalled(*HARNESSES)
        self.assertPersonalPreserved()
        for rel, (live, text) in children.items():
            with self.subTest(child=live):
                path = self.m.home / ".claude" / live
                self.assertFalse(path.is_symlink())
                self.assertEqual(path.read_text(), text)
                self.assertEqual((suite / rel).read_text(), text, "the checkout copy is left alone")
        self.assertExit(self.m.make("check", packages=ALL_PACKAGES), 0)

    def test_a_redirected_legacy_package_link_is_never_adopted(self) -> None:
        self.m.legacy_install()
        self.m.transition()
        elsewhere = self.m.home / "elsewhere/CLAUDE.md"
        elsewhere.parent.mkdir()
        elsewhere.write_text("synthetic instructions outside the suite\n")
        package_link = self.m.root / "claude/.claude/CLAUDE.md"
        package_link.unlink()
        package_link.symlink_to(elsewhere)
        self.m.t3_log.unlink(missing_ok=True)
        before = self.m.snapshot()

        result = self.m.make("install", packages=ALL_PACKAGES)

        self.assertStoppedBeforeStowAndService(result, before)
        self.assertIn(".claude/CLAUDE.md", result.stdout + result.stderr)
        self.assertEqual(elsewhere.read_text(), "synthetic instructions outside the suite\n")
        self.assertEqual(os.path.realpath(self.m.home / ".claude/CLAUDE.md"), str(elsewhere))
        self.assertNotIn("adopted", result.stdout + result.stderr)


class ReversalTest(RehearsalCase):
    """The documented return to legacy Stow, after a completed migration."""

    def migrate(self) -> bytes:
        payload = self.m.legacy_install()
        self.m.transition()
        self.assertExit(self.m.make("install", packages=ALL_PACKAGES), 0)
        return payload

    def reverse(self, settings_step: str) -> subprocess.CompletedProcess[str]:
        """The README steps in order, stopping at the first failure; make reads PACKAGES from the environment."""
        script = readme_block(settings_step) + readme_block(REVERSAL)
        self.assertIn(f"checkout --quiet --detach {LEGACY}", script)
        self.m.env["PACKAGES"] = ALL_PACKAGES
        try:
            return self.m.sh(script)
        finally:
            self.m.env.pop("PACKAGES")

    def assertLegacyRestored(self, settings: bytes) -> None:
        self.assertLegacyLinks(*HARNESSES)
        live = self.m.home / ".claude/settings.json"
        self.assertEqual(os.path.realpath(live), str(self.m.root / "claude/.claude/settings.json"))
        self.assertEqual(live.read_bytes(), settings)
        self.assertPersonalPreserved()
        self.assertStylesResolve()

    def test_return_to_legacy_stow_keeps_newer_live_settings_edits(self) -> None:
        payload = self.migrate()
        live = self.m.home / ".claude/settings.json"
        data = json.loads(payload)
        data["x-synthetic-newer-edit"] = "made after migration"
        newer = (json.dumps(data, indent=2) + "\n").encode()
        live.write_bytes(newer)

        result = self.reverse(SETTINGS_FROM_LIVE)

        self.assertExit(result, 0)
        self.assertLegacyRestored(newer)

        # And forward again: the current revision migrates the restored layout.
        self.m.git("-c", "submodule.recurse=false", "checkout", "--quiet", "main")
        self.assertExit(self.m.make("install", packages=ALL_PACKAGES), 0)
        self.assertSuiteInstalled(*HARNESSES)
        self.assertFalse(live.is_symlink())
        self.assertEqual(live.read_bytes(), newer)
        self.assertPersonalPreserved()
        self.assertExit(self.m.make("check", packages=ALL_PACKAGES), 0)

    def test_return_to_legacy_stow_restores_settings_from_the_backup(self) -> None:
        payload = self.migrate()
        (self.m.home / ".claude/settings.json").unlink()

        result = self.reverse(SETTINGS_FROM_BACKUP)

        self.assertExit(result, 0)
        self.assertLegacyRestored(payload)

    def test_return_to_legacy_stow_stops_without_a_settings_source(self) -> None:
        self.migrate()
        (self.m.home / ".claude/settings.json").unlink()
        before = self.m.snapshot(skip_installer=False)

        result = self.reverse(SETTINGS_FROM_LIVE)

        self.assertFailed(result)
        self.assertHomeUnchanged(before, skip_installer=False)
        self.assertEqual(self.m.git("rev-parse", "HEAD").stdout.strip(), self.m.fx.current)


# ---------------------------------------------------------------- checkout relocation


class RelocationTest(RehearsalCase):
    """Preserving local work in the submodule checkout, then the transition and retirement pulls."""

    def setUp(self) -> None:
        super().setUp()
        self.m.git("submodule", "update", "--init", "--quiet")
        self.suite = self.m.root / "agent-suite"

    def add_local_work(self) -> None:
        s = self.suite
        self.m.git("switch", "--quiet", "-c", "my-branch", cwd=s)
        (s / "skills/my-own-skill").mkdir()
        (s / "skills/my-own-skill/SKILL.md").write_text("---\nname: my-own-skill\n---\nsynthetic\n")
        self.m.git("add", "skills/my-own-skill", cwd=s)
        self.m.git("commit", "--quiet", "-m", "synthetic unpushed work", cwd=s)
        self.m.git("switch", "--quiet", "--detach", cwd=s)
        (s / "detached.txt").write_text("synthetic detached commit\n")
        self.m.git("add", "detached.txt", cwd=s)
        self.m.git("commit", "--quiet", "-m", "synthetic detached commit", cwd=s)
        (s / "README.md").write_text("synthetic stashed edit\n")
        self.m.git("stash", "--quiet", cwd=s)
        (s / "AGENTS.md").write_text("synthetic uncommitted edit\n")
        (s / "staged-only.md").write_text("synthetic staged new file\n")
        (s / "README.md").write_text("synthetic staged edit\n")
        self.m.git("add", "staged-only.md", "README.md", cwd=s)
        (s / "scratch-notes.md").write_text("synthetic untracked work\n")
        (s / ".venv/lib").mkdir(parents=True)
        (s / ".venv/lib/runtime.txt").write_text("synthetic ignored runtime file\n")
        (s / "skills/synced").mkdir()
        (s / "skills/synced/synced.md").write_text("synthetic synced skill\n")

    def checkout_state(self) -> dict[str, object]:
        s = self.suite
        return {
            "git-dir": self.m.git("rev-parse", "--absolute-git-dir", cwd=s).stdout,
            "head": self.m.git("rev-parse", "HEAD", cwd=s).stdout,
            "refs": self.m.git("for-each-ref", "--format=%(refname) %(objectname)", cwd=s).stdout,
            "stash": self.m.git("stash", "list", "--format=%H", cwd=s).stdout,
            "status": self.m.git("status", "--porcelain", "--ignored", "--untracked-files=all", cwd=s).stdout,
            "files": {str(p.relative_to(s)): p.read_bytes() for p in sorted(s.rglob("*"))
                      if p.is_file() and not p.is_symlink() and ".git" not in p.relative_to(s).parts},
        }

    def preserve(self) -> Path:
        """README.md "Before the pull that retires the submodule", step 2, inside the checkout."""
        result = self.m.sh(readme_block(PRESERVE), cwd=self.suite)
        self.assertExit(result, 0)
        self.assertEqual(result.stdout, "", "the copy is incomplete")
        backups = sorted(self.m.home.glob("agent-suite-backup.*"))
        self.assertEqual(len(backups), 1, backups)
        self.assertIn(str(backups[0]), result.stderr)
        self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o700)
        return backups[0]

    def pull_through_retirement(self, recurse: str) -> dict[str, object]:
        self.m.git("config", "submodule.recurse", recurse)
        before = self.checkout_state()
        self.m.transition("current")
        self.assertEqual(self.checkout_state(), before)
        self.m.transition("retire")
        self.assertEqual(self.m.git("rev-parse", "HEAD").stdout.strip(), self.m.fx.retire)
        self.assertEqual(self.checkout_state(), before)
        self.assertTrue((self.m.root / ".git/modules/agent-suite").is_dir())
        self.assertEqual(self.m.git("status", "--porcelain").stdout, "", "the residual checkout is not ignored")
        self.assertEqual(self.m.git("ls-files", "--", "agent-suite", ".gitmodules").stdout, "")
        return before

    def assertBackupHoldsTheWork(self, backup: Path) -> None:
        self.assertFalse((backup / ".git/objects/info/alternates").exists(), "the backup shares objects")
        self.assertEqual(self.m.git("rev-parse", "preserved-head", cwd=backup).stdout,
                         self.m.git("rev-parse", "HEAD", cwd=self.suite).stdout)
        self.assertEqual(self.m.git("rev-parse", "my-branch", cwd=backup).stdout,
                         self.m.git("rev-parse", "my-branch", cwd=self.suite).stdout)
        self.assertEqual(self.m.git("rev-parse", "preserved-stash-0", cwd=backup).stdout,
                         self.m.git("rev-parse", "stash@{0}", cwd=self.suite).stdout)
        for rel in ("scratch-notes.md", "AGENTS.md", ".venv/lib/runtime.txt", "skills/synced/synced.md",
                    "detached.txt", "skills/my-own-skill/SKILL.md", "staged-only.md", "README.md"):
            self.assertEqual((backup / rel).read_bytes(), (self.suite / rel).read_bytes(), rel)
        staged = (backup / ".git/preserved-staged.patch").read_text()
        self.assertIn("synthetic staged new file", staged)
        self.assertIn("synthetic staged edit", staged)

    def test_local_work_survives_with_recursion_on(self) -> None:
        self.add_local_work()
        backup = self.preserve()
        self.assertBackupHoldsTheWork(backup)
        self.pull_through_retirement("true")
        self.assertBackupHoldsTheWork(backup)

    def test_local_work_survives_with_recursion_off(self) -> None:
        self.add_local_work()
        backup = self.preserve()
        self.pull_through_retirement("false")
        self.assertBackupHoldsTheWork(backup)

    def test_clean_checkout_survives_the_retirement_pull(self) -> None:
        self.assertEqual(self.m.git("status", "--porcelain", cwd=self.suite).stdout, "")
        self.preserve()
        self.pull_through_retirement("true")
        self.assertTrue((self.suite / "skills").is_dir())


if __name__ == "__main__":
    unittest.main()
