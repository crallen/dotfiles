#!/usr/bin/env python3
"""Migration rehearsals: this repo's move from the agent-suite submodule to the pinned installer.

Every scenario runs real GNU Stow, Make, Git and the pinned agent-suite
installer in a disposable HOME against a disposable clone of this repository.
Three revisions take part:

- "legacy" (LEGACY below), the last revision that stowed the suite from the
  submodule through per-package links;
- "transition", the last revision that still tracked the submodule and those
  package links while Make already delegated to the installer, with its own
  agent-suite.lock;
- "current", this checkout's HEAD plus its uncommitted and untracked changes,
  committed into the disposable origin: the submodule retired.

Assertions made at the transition expect the transition's own pin; those made
after retirement expect the current one, and an upgrade between them where the
two differ. A second origin whose current pin differs from the transition's
reruns the scenarios that span both (the Drifted* classes), and
DOTFILES_REHEARSAL_PIN=<revision> rewrites the current pin for a whole run.

The rehearsals cover:

- migration from the legacy layout, set up by the legacy revision's own `make
  install`, through the transition across the Section 4 matrix, then on to the
  current revision;
- the README's safe order for a legacy machine: install at the transition
  before the pull, or run main's installer from the legacy checkout;
- a machine skipping the transition, pulling the current revision straight
  from the legacy layout;
- real Stow install and restow of Claude's personal content, with the legacy
  package entries present and then removed;
- the README's recovery procedures, the return to legacy Stow and the way
  forward again;
- the documented preservation of local work in the submodule checkout, and the
  transition and retirement pulls under both `submodule.recurse` settings;
- pin updates, offline rollback, a failed update and a development override.

The suite itself comes from a bare clone of the public repository, so these
tests need the network, and fail loudly rather than skip without it, or without
Stow, Make, Git or Python 3.12.

    python3 scripts/test_agent_suite.py
"""

from __future__ import annotations

import copy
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
# The legacy arrangement: the submodule, its tracked package links and the old repair script.
LEGACY = "b171aa2"
# The transitional revision. Until it is on main, find_transitional() finds it by its shape. Once it has
# landed on main, pin its SHA here, the way LEGACY is, so the rehearsals stop depending on how the
# retirement was merged. DOTFILES_REHEARSAL_TRANSITIONAL overrides it for one run.
TRANSITIONAL: str | None = os.environ.get("DOTFILES_REHEARSAL_TRANSITIONAL") or None
# A suite revision to pin in the current revision instead of its own lock, for one run.
CURRENT_PIN: str | None = os.environ.get("DOTFILES_REHEARSAL_PIN") or None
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
DRIFTED: "Fixtures | None" = None  # the same, with a current pin other than the transition's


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


def _lock_revision(text: str) -> str:
    return json.loads(text)["revision"]


def _tracks_the_transition(repo: Path, sha: str) -> bool:
    """Whether `sha` tracks both the submodule gitlink and agent-suite.lock."""
    entries = _git("ls-tree", sha, "--", "agent-suite", "agent-suite.lock", cwd=repo).stdout
    modes = {line.split("\t")[1]: line.split()[0] for line in entries.splitlines()}
    return modes.get("agent-suite") == "160000" and "agent-suite.lock" in modes


def find_transitional(repo: Path, ref: str) -> str:
    """The newest ancestor of `ref` that tracks both the submodule and agent-suite.lock.

    Every ancestor counts, not just the first-parent line: merged into main as one merge commit, the
    retirement leaves the transition on a second parent. Topological order lists a commit before its
    ancestors, so the first match has no matching descendant.
    """
    for sha in _git("rev-list", "--topo-order", ref, cwd=repo).stdout.split():
        if _tracks_the_transition(repo, sha):
            return sha
    raise RuntimeError(f"no transitional revision (submodule plus agent-suite.lock) among the ancestors of {ref}; "
                       "if the transition and the retirement were squashed into one commit, pin a surviving "
                       "transitional SHA in TRANSITIONAL")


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
    """Shared, read-only after setup: the suite upstream and the dotfiles origin.

    `suite` reuses an existing bare clone of the suite; `current_pin` rewrites the current revision's lock.
    """

    def __init__(self, tmp: Path, suite: Path | None = None, current_pin: str | None = None) -> None:
        self.tmp = tmp
        tmp.mkdir(exist_ok=True)
        self.suite = suite or tmp / "suite.git"
        self.origin = tmp / "origin.git"
        if suite is None:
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
        self.transitional = self._transitional()
        _git("update-ref", "refs/heads/transition", self.transitional, cwd=self.origin)
        # The transition installs its own pin, which a routine `make update` on this checkout moves away from.
        self.transition_pin = _lock_revision(
            _git("show", f"{self.transitional}:agent-suite.lock", cwd=self.origin).stdout)
        if current_pin is not None:
            current_pin = _git("rev-parse", "--verify", f"{current_pin}^{{commit}}", cwd=self.suite).stdout.strip()
        self.current = self._commit_worktree(current_pin)
        self.pin = _lock_revision(_git("show", f"{self.current}:agent-suite.lock", cwd=self.origin).stdout)
        for sha in (self.pin, self.transition_pin, self.gitlink):
            _git("cat-file", "-e", f"{sha}^{{commit}}", cwd=self.suite)
        # The upstream default branch, and a revision before it that `make update` moves away from: the pin's
        # predecessor, or the pin itself when that predates the installer and the pin is not upstream main.
        self.upstream = _git("rev-parse", "refs/heads/main", cwd=self.suite).stdout.strip()
        self.previous: str | None = None
        for candidate in (f"{self.pin}^1", self.pin):
            sha = _git("rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}", cwd=self.suite,
                       check=False).stdout.strip()
            if (sha and sha != self.upstream and _git("cat-file", "-e", f"{sha}:scripts/install_lock.py",
                                                      cwd=self.suite, check=False).returncode == 0):
                self.previous = sha
                break
        tracked = _git("ls-tree", self.current, "--", "agent-suite", ".gitmodules", cwd=self.origin).stdout
        if tracked:
            raise RuntimeError(f"the revision under test still tracks the submodule:\n{tracked}")
        for older in (self.legacy, self.transitional):
            _git("merge-base", "--is-ancestor", older, self.current, cwd=self.origin)
        _git("update-ref", "refs/heads/main", self.legacy, cwd=self.origin)
        _git("symbolic-ref", "HEAD", "refs/heads/main", cwd=self.origin)

    def _transitional(self) -> str:
        if TRANSITIONAL is None:
            return find_transitional(self.origin, "refs/heads/under-test")
        found = _git("rev-parse", "--verify", "--quiet", f"{TRANSITIONAL}^{{commit}}", cwd=self.origin, check=False)
        sha = found.stdout.strip()
        if found.returncode != 0 or not _tracks_the_transition(self.origin, sha):
            raise RuntimeError(f"TRANSITIONAL {TRANSITIONAL} is not in this history or does not track both the "
                               "submodule and agent-suite.lock")
        return sha

    def upstream_successor(self, revision: str) -> bool:
        """Whether `revision` is the upstream main read at setup or a later commit on upstream main.

        `make update` installs upstream main as it is when it runs, which may have moved since setup; this
        fetches it again, adding its objects to the suite clone and moving no ref.
        """
        if revision == self.upstream:
            return True
        _git("fetch", "--quiet", "--no-tags", SUITE_URL, "main", cwd=self.suite)
        live = _git("rev-parse", "FETCH_HEAD", cwd=self.suite).stdout.strip()
        return all(_git("merge-base", "--is-ancestor", older, newer, cwd=self.suite, check=False).returncode == 0
                   for older, newer in ((self.upstream, revision), (revision, live)))

    def _commit_worktree(self, pin: str | None) -> str:
        """Commit this checkout's working tree onto its HEAD in the origin, as refs/heads/current."""
        scratch = self.tmp / "scratch"
        head = _git("rev-parse", "HEAD", cwd=REPO).stdout.strip()
        _git("clone", "--quiet", "--no-checkout", "--branch", "under-test", str(self.origin), str(scratch))
        _git("-c", "advice.detachedHead=false", "checkout", "--quiet", "--detach", head, cwd=scratch)
        changed = _git("diff", "--name-only", "-z", "HEAD", cwd=REPO).stdout.split("\0")
        untracked = _git("ls-files", "--others", "--exclude-standard", "-z", cwd=REPO).stdout.split("\0")
        for name in filter(None, changed + untracked):
            if name == "agent-suite" or name.startswith("agent-suite/"):
                continue  # the gitlink, handled below
            source, target = REPO / name, scratch / name
            if target.is_symlink() or target.is_file():
                target.unlink()
            if source.is_symlink() or source.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target, follow_symlinks=False)
        if not _git("ls-files", "--", "agent-suite", cwd=REPO).stdout:  # retired in the index, not yet committed
            _git("rm", "--cached", "--quiet", "--ignore-unmatch", "--", "agent-suite", cwd=scratch)
        if pin is not None:
            lock = scratch / "agent-suite.lock"
            data = json.loads(lock.read_text())
            data["revision"] = pin
            lock.write_text(json.dumps(data, indent=2) + "\n")
        _git("add", "--all", "--", ".", cwd=scratch)
        _git("commit", "--quiet", "--allow-empty", "-m", "test: the working tree under test", cwd=scratch)
        _git("push", "--quiet", "origin", "HEAD:refs/heads/current", cwd=scratch)
        return _git("rev-parse", "HEAD", cwd=scratch).stdout.strip()


def setUpModule() -> None:
    global FIXTURES, DRIFTED
    _require_tools()
    tmp = tempfile.TemporaryDirectory(prefix="test-agent-suite-")
    unittest.addModuleCleanup(_cleanup, tmp)
    root = Path(tmp.name).resolve()
    FIXTURES = Fixtures(root / "main", current_pin=CURRENT_PIN)
    # A pin bump after the transition: the current lock one suite commit behind the transition's.
    DRIFTED = Fixtures(root / "drifted", suite=FIXTURES.suite, current_pin=f"{FIXTURES.transition_pin}^1")
    if DRIFTED.pin == DRIFTED.transition_pin:
        raise RuntimeError("the drifted origin pins the same revision as the transition")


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
            TMPDIR=str(tmp / "tmpdir"),  # what a README block's mktemp creates stays in the machine
        )
        (tmp / "tmpdir").mkdir()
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

    def make(self, *args: str, packages: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["make", "--no-print-directory", *args, f"PACKAGES={packages}"], cwd=self.root,
                              env=env or self.env, capture_output=True, text=True, timeout=TIMEOUT)

    def sh(self, script: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        """Run a script the way a user pastes it into an interactive shell: without errexit or nounset."""
        return subprocess.run(["sh", "-c", script], cwd=cwd or self.root, env=self.env,
                              capture_output=True, text=True, timeout=TIMEOUT)

    def pull(self, ref: str) -> None:
        """The documented pull: recursion off whatever the local default."""
        self.git("-c", "submodule.recurse=false", "pull", "--quiet", "--no-recurse-submodules", "--ff-only",
                 "origin", ref)

    def transition(self) -> None:
        """Pull the transitional revision: Make delegates to the installer, the package links still tracked."""
        self.pull("transition")

    def retire(self) -> None:
        """Pull the revision under test, which no longer tracks the submodule or the package links."""
        self.pull("current")

    def publish_retirement(self) -> None:
        """Move this machine's origin main on to the revision under test, as merging the retirement does.

        The shared origin keeps main at the legacy revision, so the machine gets an origin of its own.
        """
        origin = self.tmp / "origin.git"
        _git("clone", "--quiet", "--bare", "--shared", str(self.fx.origin), str(origin))
        _git("update-ref", "refs/heads/main", self.fx.current, cwd=origin)
        self.git("remote", "set-url", "origin", str(origin))

    def head(self) -> str:
        return self.git("rev-parse", "HEAD").stdout.strip()

    def lock_revision(self) -> str:
        return json.loads((self.root / "agent-suite.lock").read_text())["revision"]

    def set_lock(self, revision: str) -> None:
        """Commit a pin the way the owner would, so `make update` and `make rollback` show a real diff."""
        lock = self.root / "agent-suite.lock"
        data = json.loads(lock.read_text())
        data["revision"] = revision
        lock.write_text(json.dumps(data, indent=2) + "\n")
        if self.git("diff", "--quiet", "--", "agent-suite.lock", check=False).returncode != 0:
            self.git("commit", "--quiet", "-m", "test: pin", "--", "agent-suite.lock")

    def offline(self) -> dict[str, str]:
        """This machine's environment with every remote Git transport refused.

        The installer runs Git with an allowlisted environment, so proxy variables never reach it; a `git`
        first on PATH that forbids the remote protocols does.
        """
        shim = self.tmp / "offline-bin/git"
        if not shim.exists():
            real = shutil.which("git", path=self.env["PATH"])
            self._script(shim, f'exec "{real}" -c protocol.https.allow=never -c protocol.http.allow=never '
                               f'-c protocol.ssh.allow=never -c protocol.git.allow=never "$@"')
        return {**self.env, "PATH": f"{shim.parent}:{self.env['PATH']}"}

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


def expected_suite_entries(fixtures: Fixtures, harness: str, revision: str | None = None) -> dict[str, str]:
    """Home entry -> path in the suite tree at `revision` (the current pin), for every entry the installer owns."""
    revision = revision or fixtures.pin
    if harness == "claude":
        entries = {".claude/CLAUDE.md": "platforms/claude/CLAUDE.md"}
        entries.update({f".claude/agents/{n}": f"platforms/claude/agents/{n}"
                        for n in _tree_names(fixtures, revision, "platforms/claude/agents")})
        entries.update({f".claude/skills/{n}": f"skills/{n}" for n in _tree_names(fixtures, revision, "skills")})
        return entries
    if harness == "codex":
        entries = {".codex/AGENTS.md": "platforms/codex/AGENTS.md"}
        entries.update({f".codex/skills/{n}": f"platforms/codex/skills/{n}"
                        for n in _tree_names(fixtures, revision, "platforms/codex/skills")})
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
    drifted = False  # run against DRIFTED, whose current pin differs from the transition's

    def setUp(self) -> None:
        fixtures = DRIFTED if self.drifted else FIXTURES
        assert fixtures is not None
        tmp = tempfile.TemporaryDirectory(prefix="machine-")
        self.addCleanup(_cleanup, tmp)
        self.m = Machine(Path(tmp.name).resolve(), fixtures)

    def readme(self, *markers: str) -> subprocess.CompletedProcess[str]:
        """README blocks one at a time, as a user runs them, stopping at the first that fails.

        Each runs without errexit, so each must stop at its own first failure; make reads PACKAGES from the
        environment.
        """
        self.m.env["PACKAGES"] = ALL_PACKAGES
        try:
            for marker in markers:
                result = self.m.sh(readme_block(marker))
                if result.returncode != 0:
                    break
            return result
        finally:
            self.m.env.pop("PACKAGES")

    def assertExit(self, result: subprocess.CompletedProcess[str], code: int) -> None:
        self.assertEqual(result.returncode, code,
                         f"exit {result.returncode}, expected {code}\nstdout:\n{result.stdout}\n"
                         f"stderr:\n{result.stderr}")

    def assertFailed(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertNotEqual(result.returncode, 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")

    def assertSuiteInstalled(self, *harnesses: str, revision: str | None = None) -> None:
        """Every selected entry resolves into the version at `revision` (the current pin), never into the clone."""
        revision = revision or self.m.fx.pin
        version = os.path.realpath(self.m.home / ".local/share/agent-suite/versions" / revision)
        for harness in harnesses:
            for rel, src in expected_suite_entries(self.m.fx, harness, revision).items():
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

    def assertInstalledAtTheTransition(self, *harnesses: str) -> None:
        self.assertSuiteInstalled(*harnesses, revision=self.m.fx.transition_pin)

    def assertOnlyTheSuiteMoved(self, before: dict, *harnesses: str) -> None:
        """Nothing changed under ~ but the suite entries, and those only when the current pin is another."""
        fx = self.m.fx
        moved: set[str] = set()
        if fx.pin != fx.transition_pin:
            for harness in harnesses:
                for revision in (fx.transition_pin, fx.pin):
                    moved.update(expected_suite_entries(fx, harness, revision))
        self.assertHomeUnchanged(before, ignore=moved)

    def assertHomeUnchanged(self, before: dict, skip_installer: bool = True, ignore: set[str] = frozenset()) -> None:
        after = self.m.snapshot(skip_installer)
        changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k) and k not in ignore)
        self.assertEqual(changed, [], "changed under ~: " + ", ".join(
            f"{k}: {before.get(k, ('absent',))[:2]} -> {after.get(k, ('absent',))[:2]}" for k in changed[:20]))


# ---------------------------------------------------------------- direct migration


class DirectMigrationTest(RehearsalCase):
    """Legacy make install, the transition pull with recursion off, then make install at the transition.

    The package links still exist at the transition, so this is where the installer proves the whole legacy
    chain; the current revision takes over from there.
    """

    def test_complete_legacy_layout_migrates_every_harness_and_keeps_personal_content(self) -> None:
        payload = self.m.legacy_install()
        (self.m.root / "claude/.claude/output-styles/personal.md").write_text(PERSONAL_STYLE)
        self.m.t3_log.unlink(missing_ok=True)
        self.assertLegacyLinks(*HARNESSES)

        self.m.transition()
        result = self.m.make("install", packages=ALL_PACKAGES)

        self.assertExit(result, 0)
        self.assertIn("adopted", result.stderr + result.stdout)
        self.assertInstalledAtTheTransition(*HARNESSES)
        self.assertPersonalPreserved()
        self.assertSettingsMigrated(payload)
        self.assertStylesResolve("personal.md")
        self.assertEqual(self.m.t3_calls(), ["service install"])
        for dotfile in (".zshrc", ".tmux.conf", ".config/starship.toml"):
            self.assertTrue(os.path.realpath(self.m.home / dotfile).startswith(str(self.m.root) + os.sep))
        self.assertExit(self.m.make("check", packages=ALL_PACKAGES), 0)
        self.assertEqual(self.m.git("status", "--porcelain", "--untracked-files=no").stdout, "")

        # Then the retirement pull, and the current revision's make install finds nothing to migrate.
        self.m.retire()
        before = self.m.snapshot()
        result = self.m.make("install", packages=ALL_PACKAGES)

        self.assertExit(result, 0)
        self.assertNotIn("adopt", result.stdout + result.stderr)
        self.assertOnlyTheSuiteMoved(before, *HARNESSES)
        self.assertSuiteInstalled(*HARNESSES)
        self.assertStylesResolve("personal.md")
        self.assertExit(self.m.make("check", packages=ALL_PACKAGES), 0)
        self.assertTrue((self.m.root / "agent-suite/skills").is_dir(), "the residual checkout was removed")
        self.assertEqual(self.m.git("status", "--porcelain").stdout, "?? claude/.claude/output-styles/personal.md\n")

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
        self.assertInstalledAtTheTransition(*HARNESSES)
        self.assertExit(self.m.make("check", packages=ALL_PACKAGES), 0)

    def test_partial_selection_migrates_only_the_selected_harness(self) -> None:
        payload = self.m.legacy_install()
        self.m.transition()

        result = self.m.make("install", packages="codex zsh")

        self.assertExit(result, 0)
        self.assertInstalledAtTheTransition("codex")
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

        self.assertInstalledAtTheTransition(*HARNESSES)
        self.assertPersonalPreserved()

    def test_one_missing_installed_skill_after_migration_fails_check(self) -> None:
        packages = "claude codex zsh"
        self.m.legacy_install(packages=packages)
        self.m.transition()
        self.assertExit(self.m.make("install", packages=packages), 0)
        self.m.retire()
        self.assertExit(self.m.make("install", packages=packages), 0)
        self.assertExit(self.m.make("check", packages=packages), 0)
        (self.m.home / ".claude/skills/spec").unlink()

        check = self.m.make("check", packages=packages)

        self.assertFailed(check)
        self.assertIn(".claude/skills/spec", check.stdout + check.stderr)
        self.assertFalse(os.path.lexists(self.m.home / ".claude/skills/spec"), "check repaired the entry")
        self.assertExit(self.m.make("repair", packages=packages), 0)
        self.assertExit(self.m.make("check", packages=packages), 0)
        self.assertSuiteInstalled("claude", "codex")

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
        self.assertInstalledAtTheTransition(*HARNESSES)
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


class SkippedTransitionTest(RehearsalCase):
    """A legacy machine pulls the current revision directly: the package links are gone, so its links dangle."""

    def test_claude_links_fail_closed_naming_the_residual_checkout(self) -> None:
        self.m.legacy_install()
        self.m.t3_log.unlink(missing_ok=True)
        self.m.retire()
        self.assertFalse((self.m.root / "claude/.claude/skills").is_symlink())
        before = self.m.snapshot()

        result = self.m.make("install", packages=ALL_PACKAGES)

        self.assertStoppedBeforeStowAndService(result, before)
        output = result.stdout + result.stderr
        self.assertIn("Relocate by hand", output)
        self.assertIn(str(self.m.root / "agent-suite/skills"), output)
        self.assertIn(str(self.m.root / "agent-suite/platforms/claude/agents"), output)

    def test_without_the_checkout_claude_links_fail_closed(self) -> None:
        self.m.legacy_install()
        self.m.t3_log.unlink(missing_ok=True)
        self.m.retire()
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

    def test_the_other_harnesses_adopt_their_dangling_links(self) -> None:
        """The literal legacy chain proves Codex and Antigravity links even with the package links gone."""
        self.m.legacy_install()
        self.m.retire()

        result = self.m.make("install", packages="codex antigravity zsh")

        self.assertExit(result, 0)
        self.assertIn("adopted", result.stdout + result.stderr)
        self.assertSuiteInstalled("codex", "antigravity")
        self.assertPersonalPreserved()
        for entry in ("skills", "agents", "CLAUDE.md"):  # unselected: left dangling, never adopted
            self.assertTrue((self.m.home / ".claude" / entry).is_symlink())
        self.assertExit(self.m.make("check", packages="codex antigravity zsh"), 0)

    def test_claude_recovers_through_the_readme_relocation(self) -> None:
        payload = self.m.legacy_install()
        suite = self.m.root / "agent-suite"
        children = {"skills/synced/note.md": ("skills/synced/note.md", "synthetic synced skill\n"),
                    "platforms/claude/agents/my-agent.md": ("agents/my-agent.md", "synthetic personal agent\n")}
        for rel, (_live, text) in children.items():
            (suite / rel).parent.mkdir(parents=True, exist_ok=True)
            (suite / rel).write_text(text)
        self.m.retire()
        self.assertFailed(self.m.make("install", packages=ALL_PACKAGES))

        relocation = self.m.sh(readme_block(RELOCATE_CLAUDE))

        self.assertExit(relocation, 0)
        result = self.m.make("install", packages=ALL_PACKAGES)
        self.assertExit(result, 0)
        self.assertSuiteInstalled(*HARNESSES)
        self.assertPersonalPreserved()
        self.assertSettingsMigrated(payload)
        for rel, (live, text) in children.items():
            with self.subTest(child=live):
                self.assertEqual((self.m.home / ".claude" / live).read_text(), text)
                self.assertEqual((suite / rel).read_text(), text, "the checkout copy is left alone")
        self.assertExit(self.m.make("check", packages=ALL_PACKAGES), 0)

    def test_runtime_files_in_the_harness_packages_stay_ignored(self) -> None:
        self.m.retire()
        for rel in ("codex/.codex/auth.json", "antigravity/.gemini/auth.json",
                    "antigravity/.gemini/config/auth.json", "claude/.claude/settings.json",
                    "claude/.claude/.credentials.json", "agent-suite/scratch.md"):
            with self.subTest(path=rel):
                (self.m.root / rel).parent.mkdir(parents=True, exist_ok=True)
                (self.m.root / rel).write_text('{"token": "synthetic-not-a-secret"}\n')
                self.assertExit(self.m.git("check-ignore", "--quiet", "--", rel, check=False), 0)
        self.assertEqual(self.m.git("status", "--porcelain", "--untracked-files=all").stdout, "")
        self.m.git("add", "--all")
        self.assertEqual(self.m.git("diff", "--cached", "--name-only").stdout, "")

    def test_symlinked_package_roots_stay_ignored(self) -> None:
        """A root folded the other way, or a residual checkout moved aside and linked back, is a link here."""
        self.m.retire()
        elsewhere = self.m.home / "elsewhere"
        elsewhere.mkdir()
        for rel in ("codex/.codex", "antigravity/.gemini", "agent-suite"):
            with self.subTest(path=rel):
                path = self.m.root / rel
                if path.is_dir() and not path.is_symlink():
                    path.rmdir()  # the empty directory an uninitialized submodule leaves
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(elsewhere)
                self.assertExit(self.m.git("check-ignore", "--quiet", "--", rel, check=False), 0)
        self.assertEqual(self.m.git("status", "--porcelain", "--untracked-files=all").stdout, "")
        self.m.git("add", "--all")
        self.assertEqual(self.m.git("diff", "--cached", "--name-only").stdout, "")


class LegacyOrderTest(RehearsalCase):
    """A machine still on the legacy revision follows the README's order: migrate first, then pull."""

    CHILDREN = {"skills/synced/note.md": ("skills/synced/note.md", "synthetic synced skill\n"),
                "platforms/claude/agents/my-agent.md": ("agents/my-agent.md", "synthetic personal agent\n")}

    def setUp(self) -> None:
        super().setUp()
        self.payload = self.m.legacy_install()
        self.m.t3_log.unlink(missing_ok=True)
        self.m.publish_retirement()

    def assertMigratedOnCurrent(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertExit(result, 0)
        self.assertEqual(self.m.head(), self.m.fx.current)
        self.assertSuiteInstalled(*HARNESSES)
        self.assertSettingsMigrated(self.payload)
        self.assertPersonalPreserved()
        self.assertStylesResolve()
        self.assertIn("service install", self.m.t3_calls())
        self.assertEqual(set(self.m.t3_calls()), {"service install"})
        self.assertExit(self.m.make("check", packages=ALL_PACKAGES), 0)
        self.assertTrue((self.m.root / "agent-suite/skills").is_dir(), "the residual checkout was removed")

    def add_children(self) -> None:
        for rel, (_live, text) in self.CHILDREN.items():
            path = self.m.root / "agent-suite" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def assertChildrenRestored(self) -> None:
        for rel, (live, text) in self.CHILDREN.items():
            with self.subTest(child=live):
                self.assertFalse((self.m.home / ".claude" / live).is_symlink())
                self.assertEqual((self.m.home / ".claude" / live).read_text(), text)
                self.assertEqual((self.m.root / "agent-suite" / rel).read_text(), text)

    def test_preferred_installs_at_the_transition_before_the_pull(self) -> None:
        self.assertMigratedOnCurrent(self.readme(PREFERRED))

    def test_fallback_runs_mains_installer_from_a_clean_legacy_checkout(self) -> None:
        self.assertEqual(self.m.git("status", "--porcelain", cwd=self.m.root / "agent-suite").stdout, "")

        result = self.readme(FORWARD)

        self.assertMigratedOnCurrent(result)
        self.assertIn("adopted", result.stdout + result.stderr)
        self.assertEqual(os.listdir(self.m.tmp / "tmpdir"), [], "the block left its temporary directory")

    def test_fallback_refusal_keeps_the_legacy_revision_then_relocation_completes_it(self) -> None:
        self.add_children()
        before = self.m.snapshot()

        refused = self.readme(FORWARD)  # pasted: no errexit, so the block itself must stop

        self.assertFailed(refused)
        for name in ("synced", "my-agent.md"):
            self.assertIn(name, refused.stdout + refused.stderr)
        self.assertEqual(self.m.head(), self.m.fx.legacy)
        self.assertLegacyLinks(*HARNESSES)
        self.assertHomeUnchanged(before)
        self.assertEqual(self.m.t3_calls(), [])

        self.assertExit(self.readme(RELOCATE_CLAUDE), 0)
        self.assertMigratedOnCurrent(self.readme(FORWARD))
        self.assertChildrenRestored()

    def test_preferred_refusal_at_the_transition_then_relocation_completes_it(self) -> None:
        self.add_children()

        refused = self.readme(PREFERRED)

        self.assertFailed(refused)
        self.assertEqual(self.m.head(), self.m.fx.transitional)
        self.assertLegacyLinks(*HARNESSES)
        self.assertEqual(self.m.t3_calls(), [])

        self.assertExit(self.readme(RELOCATE_CLAUDE), 0)
        self.assertMigratedOnCurrent(self.readme(PREFERRED))
        self.assertChildrenRestored()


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
        self.m.transition()  # a fresh machine on the transition, legacy package links still tracked
        self.assertExit(self.m.make("install", packages="claude"), 0)
        self.assertClaudeStowedOnlyPersonal()
        # A package settings copy put back by hand is never stowed over the live file.
        live = (self.m.home / ".claude/settings.json").read_bytes()
        (self.m.root / "claude/.claude/settings.json").write_text('{"x-synthetic-package-copy": true}\n')
        self.assertExit(self.m.make("relink", packages="claude"), 0)
        self.assertClaudeStowedOnlyPersonal()
        self.assertEqual((self.m.home / ".claude/settings.json").read_bytes(), live)

        self.m.retire()
        for entry in ("skills", "agents", "CLAUDE.md"):
            self.assertFalse(os.path.lexists(self.m.root / "claude/.claude" / entry), entry)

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
        self.m.retire()
        self.assertExit(self.m.make("install", packages=ALL_PACKAGES), 0)
        self.assertStylesResolve("personal.md")
        self.assertExit(self.m.make("relink", packages=ALL_PACKAGES), 0)
        self.assertStylesResolve("personal.md")
        self.assertSuiteInstalled(*HARNESSES)

    def test_restow_keeps_claude_a_real_directory_when_it_holds_only_styles(self) -> None:
        self.m.retire()
        (self.m.home / ".claude").mkdir()
        self.assertExit(self.m.make("stow", packages="claude"), 0)
        restow = subprocess.run(["stow", "--restow", "--no-folding", "claude"], cwd=self.m.root, env=self.m.env,
                                capture_output=True, text=True, timeout=TIMEOUT)
        self.assertExit(restow, 0)
        self.assertStylesResolve()
        self.assertTrue((self.m.home / ".claude/output-styles").is_dir())
        self.assertFalse((self.m.home / ".claude/output-styles").is_symlink())


# ---------------------------------------------------------------- README procedures


# The documented procedures are run exactly as README.md gives them, so the
# rehearsal and the instructions cannot drift apart.
def readme_block(marker: str) -> str:
    """The one sh block in README.md containing `marker`, dedented."""
    text = (REPO / "README.md").read_text()
    found = []
    for match in re.finditer(r"^( *)```sh\n(.*?)^\1```", text, re.MULTILINE | re.DOTALL):
        indent = len(match.group(1))
        block = "".join(line[indent:] for line in match.group(2).splitlines(keepends=True))
        if marker in block:
            found.append(block)
    if len(found) != 1:
        raise AssertionError(f"README.md has {len(found)} sh blocks containing {marker!r}, not one")
    return found[0]


SETTINGS_FROM_LIVE = "cp -p ~/.claude/settings.json claude/.claude/settings.json"
SETTINGS_FROM_BACKUP = 'backup=$(ls -t "${XDG_STATE_HOME:-$HOME/.local/state}"/agent-suite/backups/'
REVERSAL = "~/.local/bin/agent-suite uninstall"
PRESERVE = "mktemp -d ~/agent-suite-backup."
FOLDED_ROOT = "pkg=codex/.codex root=~/.codex"
RELOCATE_CLAUDE = "mktemp -d ~/claude-entries."
PREFERRED = 'git cat-file -e "$retired^:agent-suite.lock"'
FORWARD = 'git show FETCH_HEAD:scripts/bootstrap-agent-suite.py'


class ReadmeBlockTest(unittest.TestCase):
    """Every rehearsed block stops at its first failure without errexit, as pasted."""

    def test_each_block_stops_at_its_first_failure(self) -> None:
        for marker in (SETTINGS_FROM_LIVE, SETTINGS_FROM_BACKUP, REVERSAL, PRESERVE, FOLDED_ROOT,
                       RELOCATE_CLAUDE, PREFERRED, FORWARD):
            with self.subTest(block=marker):
                block = readme_block(marker).rstrip("\n")
                if block.startswith("(\n  set -e\n"):
                    self.assertTrue(block.endswith("\n)"), "the errexit subshell is not the whole block")
                    continue
                commands = re.sub(r"\\\n", " ", block).splitlines()
                for line in commands[:-1]:
                    if line.endswith(("&&", "|", "do", "then", "else", "{")) or re.fullmatch(r"\w+=\S+( \w+=\S+)*", line):
                        continue
                    self.fail(f"a failure on this line would not stop the block: {line!r}")


class RecoveryTest(RehearsalCase):
    """The README's recovery procedures for the layouts the installer refuses, run verbatim."""

    def test_folded_codex_root_recovers_through_the_readme_procedure(self) -> None:
        self.m.retire()
        package = self.m.root / "codex/.codex"
        package.mkdir(parents=True)  # what a folded root left behind: nothing in it is tracked any more
        tracked = self.m.git("ls-files", "--", "codex/.codex").stdout
        self.assertEqual(tracked, "")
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
        self.assertInstalledAtTheTransition(*HARNESSES)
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
        """Migrated through the transition, then on the current revision."""
        payload = self.m.legacy_install()
        self.m.transition()
        self.assertExit(self.m.make("install", packages=ALL_PACKAGES), 0)
        self.m.retire()
        self.assertExit(self.m.make("install", packages=ALL_PACKAGES), 0)
        return payload

    def reverse(self, settings_step: str) -> subprocess.CompletedProcess[str]:
        self.assertIn(f"checkout --quiet --detach {LEGACY}", readme_block(REVERSAL))
        return self.readme(settings_step, REVERSAL)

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

        # And forward again, through the README: main no longer holds the package links that prove the legacy
        # ones, so its installer adopts them from the legacy checkout before main is checked out.
        self.m.publish_retirement()
        forward = self.readme(FORWARD)
        self.assertExit(forward, 0)
        self.assertEqual(self.m.head(), self.m.fx.current)
        self.assertEqual(os.listdir(self.m.tmp / "tmpdir"), [], "the forward block left its temporary directory")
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


# ---------------------------------------------------------------- versions and development


class VersionsTest(RehearsalCase):
    """The pin moves only through make update and make rollback; a development override leaves it alone."""

    PACKAGES = "claude codex zsh"

    def setUp(self) -> None:
        super().setUp()
        if self.m.fx.previous is None:
            raise RuntimeError(f"neither the pin {self.m.fx.pin} nor its parent is an installer revision other "
                               "than upstream main, for make update to move away from")
        self.m.retire()

    def test_update_then_offline_rollback_rewrite_the_pin(self) -> None:
        fx = self.m.fx
        self.m.set_lock(fx.previous)
        self.assertExit(self.m.make("install", packages=self.PACKAGES), 0)
        self.assertSuiteInstalled("claude", "codex", revision=fx.previous)

        update = self.m.make("update", packages=self.PACKAGES)

        self.assertExit(update, 0)
        updated = self.m.lock_revision()  # upstream main may have moved on since setup read it
        self.assertTrue(fx.upstream_successor(updated), f"{updated} is not upstream main at or after {fx.upstream}")
        self.assertIn(f'+  "revision": "{updated}"', update.stdout)
        self.assertIn("git add agent-suite.lock", update.stdout)
        self.assertSuiteInstalled("claude", "codex", revision=updated)
        self.assertEqual(self.m.git("diff", "--cached", "--name-only").stdout, "", "update staged the pin")
        self.assertExit(self.m.make("check", packages=self.PACKAGES), 0)

        rollback = self.m.make("rollback", packages=self.PACKAGES, env=self.m.offline())

        self.assertExit(rollback, 0)
        self.assertEqual(self.m.lock_revision(), fx.previous)
        self.assertEqual(self.m.git("status", "--porcelain", "--untracked-files=no").stdout, "",
                         "rollback did not restore the committed pin")
        self.assertSuiteInstalled("claude", "codex", revision=fx.previous)
        self.assertExit(self.m.make("check", packages=self.PACKAGES, env=self.m.offline()), 0)

        # Forward again to an explicit retained revision, still offline.
        rollback = self.m.make("rollback", f"REV={updated}", packages=self.PACKAGES, env=self.m.offline())
        self.assertExit(rollback, 0)
        self.assertEqual(self.m.lock_revision(), updated)
        self.assertSuiteInstalled("claude", "codex", revision=updated)

    def test_a_failed_update_keeps_the_pin_and_a_working_installation(self) -> None:
        self.assertExit(self.m.make("install", packages=self.PACKAGES), 0)
        before = self.m.snapshot()

        update = self.m.make("update", packages=self.PACKAGES, env=self.m.offline())

        self.assertFailed(update)
        self.assertIn("agent-suite.lock unchanged.", update.stdout)
        self.assertEqual(self.m.lock_revision(), self.m.fx.pin)
        self.assertHomeUnchanged(before)
        self.assertSuiteInstalled("claude", "codex")
        self.assertExit(self.m.make("check", packages=self.PACKAGES, env=self.m.offline()), 0)

    def test_a_development_override_changes_one_harness_and_never_the_pin(self) -> None:
        self.assertExit(self.m.make("install", packages=self.PACKAGES), 0)
        checkout = self.m.home / "projects/agent-suite"
        self.m.git("clone", "--quiet", str(self.m.fx.suite), str(checkout), cwd=self.m.home)
        self.m.git("switch", "--quiet", "-c", "my-change", self.m.fx.pin, cwd=checkout)
        launcher = str(self.m.home / ".local/bin/agent-suite")
        agent_suite = lambda *args: subprocess.run([launcher, *args], cwd=checkout, env=self.m.env,  # noqa: E731
                                                   capture_output=True, text=True, timeout=TIMEOUT)

        self.assertExit(agent_suite("dev", "enable", "codex", "--source", str(checkout)), 0)
        self.assertExit(self.m.make("repair", packages=self.PACKAGES), 0)

        skill = self.m.home / ".codex/skills/spec/SKILL.md"
        self.assertTrue(os.path.realpath(skill).startswith(str(checkout) + os.sep), os.path.realpath(skill))
        (checkout / "skills/spec/SKILL.md").write_text((checkout / "skills/spec/SKILL.md").read_text() +
                                                       "\nsynthetic development edit\n")
        self.assertIn("synthetic development edit", skill.read_text())
        self.assertSuiteInstalled("claude")
        self.assertEqual(self.m.lock_revision(), self.m.fx.pin)
        self.assertEqual(self.m.git("status", "--porcelain").stdout, "")
        self.assertExit(self.m.make("check", packages=self.PACKAGES), 0)
        status = self.m.make("status", packages=self.PACKAGES)
        self.assertExit(status, 0)
        self.assertRegex(status.stdout, r"codex: development")
        self.assertRegex(status.stdout, rf"claude: stable {self.m.fx.pin}")

        self.assertExit(agent_suite("dev", "disable", "codex"), 0)

        self.assertSuiteInstalled("claude", "codex")
        self.assertNotIn("synthetic development edit", skill.read_text())
        self.assertIn("synthetic development edit", (checkout / "skills/spec/SKILL.md").read_text())
        self.assertEqual(self.m.git("rev-parse", "HEAD", cwd=checkout).stdout.strip(), self.m.fx.pin)
        self.assertEqual(self.m.lock_revision(), self.m.fx.pin)
        self.assertExit(self.m.make("check", packages=self.PACKAGES), 0)


class UpstreamSuccessorTest(unittest.TestCase):
    """What the update rehearsal accepts when upstream main moves between setup and `make update`."""

    def test_a_later_upstream_main_counts_and_an_earlier_revision_does_not(self) -> None:
        assert FIXTURES is not None
        read_at_setup = copy.copy(FIXTURES)
        read_at_setup.upstream = _git("rev-parse", f"{FIXTURES.upstream}^1", cwd=FIXTURES.suite).stdout.strip()

        self.assertTrue(read_at_setup.upstream_successor(FIXTURES.upstream))
        self.assertTrue(FIXTURES.upstream_successor(FIXTURES.upstream))
        self.assertFalse(FIXTURES.upstream_successor(read_at_setup.upstream))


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
        """The transition pull, then the real retirement: the revision under test."""
        self.m.git("config", "submodule.recurse", recurse)
        before = self.checkout_state()
        modules = self.m.git("for-each-ref", "--format=%(refname) %(objectname)",
                             cwd=self.m.root / ".git/modules/agent-suite").stdout
        self.m.transition()
        self.assertEqual(self.checkout_state(), before)
        self.m.retire()
        self.assertEqual(self.m.git("rev-parse", "HEAD").stdout.strip(), self.m.fx.current)
        self.assertEqual(self.checkout_state(), before)
        self.assertEqual(self.m.git("for-each-ref", "--format=%(refname) %(objectname)",
                                    cwd=self.m.root / ".git/modules/agent-suite").stdout, modules)
        self.assertEqual(self.m.git("status", "--porcelain").stdout, "", "the residual checkout is not ignored")
        self.assertExit(self.m.git("check-ignore", "--quiet", "agent-suite/", check=False), 0)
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


# ---------------------------------------------------------------- the transitional revision


class FindTransitionalTest(unittest.TestCase):
    """find_transitional() against synthetic histories for each way the two PRs can land on main."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="history-")
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        _git("init", "--quiet", "--bare", str(self.repo))
        self.gitlink = "1" * 40

    def commit(self, *parents: str, gitlink: bool, lock: bool) -> str:
        env = {**_base_env(), "GIT_INDEX_FILE": str(self.repo / "synthetic-index")}
        Path(env["GIT_INDEX_FILE"]).unlink(missing_ok=True)
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.repo, env=env, input="{}\n",
                              capture_output=True, text=True, check=True).stdout.strip()
        _git("update-index", "--add", "--cacheinfo", f"100644,{blob},README.md", cwd=self.repo, env=env)
        if gitlink:
            _git("update-index", "--add", "--cacheinfo", f"160000,{self.gitlink},agent-suite", cwd=self.repo, env=env)
        if lock:
            _git("update-index", "--add", "--cacheinfo", f"100644,{blob},agent-suite.lock", cwd=self.repo, env=env)
        tree = _git("write-tree", cwd=self.repo, env=env).stdout.strip()
        args = [arg for parent in parents for arg in ("-p", parent)]
        self.serial = getattr(self, "serial", 0) + 1
        return _git("commit-tree", tree, *args, "-m", f"synthetic {self.serial}", cwd=self.repo, env=env).stdout.strip()

    def test_a_retirement_merged_into_the_base_then_into_main_as_one_merge(self) -> None:
        legacy = self.commit(gitlink=True, lock=False)
        early = self.commit(legacy, gitlink=True, lock=True)
        base_tip = self.commit(early, gitlink=True, lock=True)
        retired = self.commit(early, gitlink=False, lock=True)
        merged = self.commit(base_tip, retired, gitlink=False, lock=True)
        main = self.commit(legacy, merged, gitlink=False, lock=True)  # first parent: the legacy main

        self.assertEqual(find_transitional(self.repo, main), base_tip)

    def test_a_linear_history(self) -> None:
        legacy = self.commit(gitlink=True, lock=False)
        transition = self.commit(legacy, gitlink=True, lock=True)
        main = self.commit(transition, gitlink=False, lock=True)

        self.assertEqual(find_transitional(self.repo, main), transition)

    def test_both_squashed_into_one_commit_fails_loudly(self) -> None:
        legacy = self.commit(gitlink=True, lock=False)
        main = self.commit(legacy, gitlink=False, lock=True)

        with self.assertRaisesRegex(RuntimeError, "squashed"):
            find_transitional(self.repo, main)


# ---------------------------------------------------------------- a current pin other than the transition's


def _on_a_drifted_pin(case: type[RehearsalCase], *tests: str) -> type[RehearsalCase]:
    """`case` restricted to `tests`, run against DRIFTED: the scenarios that span the transition and after."""
    names = unittest.defaultTestLoader.getTestCaseNames(case)
    missing = set(tests) - set(names)
    if missing:
        raise AssertionError(f"{case.__name__} has no {', '.join(sorted(missing))}")
    body: dict[str, object] = {name: None for name in names if name not in tests}
    body.update(drifted=True, __doc__=f"{case.__name__}, with the current pin behind the transition's.")
    return type(f"Drifted{case.__name__}", (case,), body)


DriftedDirectMigrationTest = _on_a_drifted_pin(
    DirectMigrationTest, "test_complete_legacy_layout_migrates_every_harness_and_keeps_personal_content",
    "test_repeat_migration_changes_nothing")
DriftedLegacyOrderTest = _on_a_drifted_pin(
    LegacyOrderTest, "test_preferred_installs_at_the_transition_before_the_pull",
    "test_fallback_runs_mains_installer_from_a_clean_legacy_checkout")
DriftedRestowTest = _on_a_drifted_pin(RestowTest, "test_install_and_restow_with_legacy_entries_present_then_removed")
DriftedRecoveryTest = _on_a_drifted_pin(
    RecoveryTest, "test_claude_data_in_the_legacy_links_relocates_through_the_readme_procedure")
DriftedReversalTest = _on_a_drifted_pin(ReversalTest, "test_return_to_legacy_stow_keeps_newer_live_settings_edits")


if __name__ == "__main__":
    unittest.main()
