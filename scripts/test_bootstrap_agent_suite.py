#!/usr/bin/env python3
"""Tests for scripts/bootstrap-agent-suite.py: pin validation, pinned retrieval and dispatch.

Everything runs against disposable homes and Git repositories. A local bare
repository stands in for the approved upstream: retrieval tests hand its URL to
`install_pinned` directly, the seam the CLI never exposes, and every test of the
command line itself runs where Git cannot reach anything. No network.

    python3 scripts/test_bootstrap_agent_suite.py
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "bootstrap-agent-suite.py"
APPROVED = "https://github.com/crallen/agent-suite.git"
VALID_SHA = "0123456789abcdef0123456789abcdef01234567"

_spec = importlib.util.spec_from_file_location("bootstrap_agent_suite", SCRIPT)
bootstrap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bootstrap)

# The installer a fixture revision carries: it records how it was run into $HOME.
FAKE_INSTALLER = """\
import json, os, sys, time
if os.environ.get("FAKE_HANG"):
    open(os.environ["FAKE_HANG"], "w").close()
    time.sleep(60)
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(root, ".git", "HEAD")) as handle:
    head = handle.read().strip()
with open(os.path.join(os.environ["HOME"], "installed.json"), "w") as handle:
    json.dump({"argv": sys.argv[1:], "head": head, "script": os.path.abspath(__file__),
               "handoff": os.environ.get("AGENT_SUITE_BOOTSTRAP_REVISION")}, handle)
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""

FAKE_LAUNCHER = """\
#!{python}
# agent-suite launcher
import json, os, sys
with open(os.path.join(os.environ["HOME"], "launcher.json"), "w") as handle:
    json.dump({{"argv": sys.argv[1:], "handoff": os.environ.get("AGENT_SUITE_BOOTSTRAP_REVISION")}}, handle)
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


def git(*args: str, cwd: Path | None = None) -> str:
    environ = {"PATH": os.environ["PATH"], "HOME": str(cwd or "/"), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
               "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com"}
    result = subprocess.run(["git", *args], cwd=cwd, env=environ, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def lock_text(**fields: object) -> str:
    data = {"version": 1, "repository": APPROVED, "revision": VALID_SHA}
    data.update(fields)
    return json.dumps(data, indent=2) + "\n"


class Upstream:
    """A bare repository with a default branch, a fork-only commit and an annotated tag."""

    def __init__(self, root: Path, name: str = "upstream") -> None:
        work = root / f"{name}-work"
        work.mkdir()
        git("init", "--quiet", "--initial-branch=main", cwd=work)
        (work / "scripts").mkdir()
        (work / "scripts" / "install.py").write_text(FAKE_INSTALLER)
        git("add", "-A", cwd=work)
        git("commit", "--quiet", "-m", "installer", cwd=work)
        self.first = git("rev-parse", "HEAD", cwd=work)
        git("tag", "-a", "-m", "release", "v1", cwd=work)
        self.tag_object = git("rev-parse", "v1", cwd=work)
        (work / "README").write_text("tip\n")
        git("add", "-A", cwd=work)
        git("commit", "--quiet", "-m", "tip", cwd=work)
        self.tip = git("rev-parse", "HEAD", cwd=work)
        git("switch", "--quiet", "-c", "fork", self.first, cwd=work)
        (work / "FORK").write_text("fork only\n")
        git("add", "-A", cwd=work)
        git("commit", "--quiet", "-m", "fork", cwd=work)
        self.fork = git("rev-parse", "HEAD", cwd=work)
        self.bare = root / f"{name}.git"
        git("init", "--quiet", "--bare", "--initial-branch=main", str(self.bare), cwd=root)
        # A host serves fork-only commits through the parent URL; so does this fixture.
        git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=self.bare)
        git("push", "--quiet", str(self.bare), "main:refs/heads/main", "refs/tags/v1:refs/tags/v1",
            "fork:refs/pull/1/head", cwd=work)
        self.url = self.bare.as_uri()


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="test-bootstrap-")).resolve()
        self.addCleanup(bootstrap._remove, str(self.root))
        self.home = self.root / "home"
        self.home.mkdir()
        self.dotfiles = self.root / "dotfiles"
        self.dotfiles.mkdir()
        self.lock = self.dotfiles / "agent-suite.lock"
        self.temp = self.root / "tmp"  # the bootstrap's temporary storage
        self.temp.mkdir()
        patcher = mock.patch.object(tempfile, "tempdir", str(self.temp))
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_lock(self, revision: str = VALID_SHA) -> None:
        self.lock.write_text(lock_text(revision=revision))

    def recorded(self, name: str) -> dict | None:
        path = self.home / name
        return json.loads(path.read_text()) if path.exists() else None


class PinValidationTest(unittest.TestCase):
    def rejects(self, text: str | bytes, fragment: str) -> None:
        payload = text.encode() if isinstance(text, str) else text
        with self.assertRaises(bootstrap.BootstrapError) as caught:
            bootstrap.parse_pin(payload, "agent-suite.lock")
        self.assertEqual(caught.exception.exit_code, 1)
        self.assertIn(fragment, str(caught.exception))

    def test_accepts_a_valid_pin(self) -> None:
        self.assertEqual(bootstrap.parse_pin(lock_text().encode(), "lock"), VALID_SHA)

    def test_the_committed_lock_pins_a_full_commit_of_the_approved_repository(self) -> None:
        revision = bootstrap.read_pin(str(REPO / "agent-suite.lock"))
        self.assertRegex(revision, r"^[0-9a-f]{40}$")
        text = (REPO / "agent-suite.lock").read_text()
        self.assertEqual(text, json.dumps(json.loads(text), indent=2) + "\n")

    def test_rejects_a_bad_version(self) -> None:
        for version in (2, 0, "1", 1.0, True, None):
            with self.subTest(version=version):
                self.rejects(lock_text(version=version), "version must be the integer 1")

    def test_rejects_missing_or_extra_fields(self) -> None:
        data = json.loads(lock_text())
        for field in ("version", "repository", "revision"):
            with self.subTest(missing=field):
                partial = {k: v for k, v in data.items() if k != field}
                self.rejects(json.dumps(partial), f"missing {field}")
        self.rejects(json.dumps({**data, "branch": "main"}), "unknown branch")
        self.rejects('{"version": 1, "version": 1, "repository": "%s", "revision": "%s"}' % (APPROVED, VALID_SHA),
                     "repeats the field version")
        self.rejects("[]", "must be a JSON object")
        self.rejects("{", "not valid JSON")
        self.rejects(b"\xff", "not UTF-8")

    def test_rejects_any_other_repository(self) -> None:
        for repository in ("git@github.com:crallen/agent-suite.git", "https://github.com/fork/agent-suite.git",
                           "https://github.com/crallen/agent-suite", "/home/user/agent-suite", "file:///tmp/suite"):
            with self.subTest(repository=repository):
                self.rejects(lock_text(repository=repository), "repository must be")

    def test_rejects_short_non_hex_and_named_revisions(self) -> None:
        for revision in ("eb1472d", VALID_SHA.upper(), "g" * 40, "main", "refs/heads/main", "v1.0",
                         VALID_SHA + "0", 1234, None):
            with self.subTest(revision=revision):
                self.rejects(lock_text(revision=revision), "full 40-character")
        self.rejects(lock_text(revision="0" * 40), "placeholder")

    def test_rejects_a_lock_that_is_a_link(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            real = Path(directory) / "real.lock"
            real.write_text(lock_text())
            link = Path(directory) / "agent-suite.lock"
            link.symlink_to(real)
            with self.assertRaises(bootstrap.BootstrapError) as caught:
                bootstrap.read_pin(str(link))
            self.assertIn("not a regular file", str(caught.exception))


class CommandLineTest(Sandbox):
    """The script as Make runs it, where Git is not on PATH, so any fetch attempt would fail."""

    def run_script(self, *args: str, exit_code: int = 0) -> subprocess.CompletedProcess:
        empty = self.root / "empty-path"
        empty.mkdir(exist_ok=True)
        environ = {"HOME": str(self.home), "PATH": str(empty), "TMPDIR": str(self.temp),
                   "FAKE_EXIT": str(exit_code), "AGENT_SUITE_BOOTSTRAP_REVISION": "f" * 40}
        return subprocess.run([sys.executable, str(SCRIPT), "--dotfiles-root", str(self.dotfiles), *args],
                              env=environ, capture_output=True, text=True, check=False)

    def place_launcher(self) -> Path:
        launcher = self.home / ".local" / "bin" / "agent-suite"
        launcher.parent.mkdir(parents=True)
        launcher.write_text(FAKE_LAUNCHER.format(python=sys.executable))
        launcher.chmod(0o755)
        return launcher

    def test_no_harness_selected_fetches_and_runs_nothing(self) -> None:
        self.write_lock()
        self.place_launcher()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no harness selected", result.stderr)
        self.assertIsNone(self.recorded("launcher.json"))
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_validates_the_lock_before_skipping_or_dispatching(self) -> None:
        self.lock.write_text(lock_text(repository="https://github.com/fork/agent-suite.git"))
        self.place_launcher()
        for args in ((), ("--harness", "codex")):
            with self.subTest(args=args):
                result = self.run_script(*args)
                self.assertEqual(result.returncode, 1)
                self.assertIn("repository must be", result.stderr)
        self.assertIsNone(self.recorded("launcher.json"))

    def test_a_missing_lock_is_a_configuration_error(self) -> None:
        result = self.run_script("--harness", "codex")
        self.assertEqual(result.returncode, 2)
        self.assertIn("cannot be read", result.stderr)

    def test_delegates_install_to_the_installed_launcher(self) -> None:
        self.write_lock()
        self.place_launcher()
        before = self.lock.read_bytes()
        result = self.run_script("--harness", "codex", "--harness", "claude", "--harness", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.recorded("launcher.json"), {
            "argv": ["install", "--harness", "codex", "--harness", "claude", "--lock-file", str(self.lock),
                     "--dotfiles-root", str(self.dotfiles)],
            "handoff": None})
        self.assertEqual(self.lock.read_bytes(), before)
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_delegates_other_commands_with_their_own_arguments(self) -> None:
        self.write_lock()
        self.place_launcher()
        cases = {
            ("check", "--harness", "claude"): ["check", "--harness", "claude", "--lock-file", str(self.lock),
                                               "--dotfiles-root", str(self.dotfiles)],
            ("update", "--harness", "claude", "--", "--dry-run"): ["update", "--lock-file", str(self.lock),
                                                                   "--dry-run"],
            ("rollback", "--harness", "codex"): ["rollback", "--lock-file", str(self.lock)],
        }
        for args, expected in cases.items():
            with self.subTest(args=args):
                result = self.run_script(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.recorded("launcher.json")["argv"], expected)

    def test_propagates_the_launchers_exit_code(self) -> None:
        self.write_lock()
        self.place_launcher()
        for code in (1, 3, 4):
            with self.subTest(code=code):
                self.assertEqual(self.run_script("--harness", "codex", exit_code=code).returncode, code)

    def test_other_commands_need_an_installation(self) -> None:
        self.write_lock()
        result = self.run_script("check", "--harness", "codex")
        self.assertEqual(result.returncode, 2)
        self.assertIn("not installed", result.stderr)

    def test_refuses_a_foreign_executable_at_the_launcher_path(self) -> None:
        """A pipx console script or anything else without the launcher's marker is never run."""
        self.write_lock()
        launcher = self.home / ".local" / "bin" / "agent-suite"
        launcher.parent.mkdir(parents=True)
        launcher.write_text(f"#!{sys.executable}\n# -*- coding: utf-8 -*-\nimport json, os\n"
                            "open(os.path.join(os.environ['HOME'], 'launcher.json'), 'w').write('{}')\n")
        launcher.chmod(0o755)
        for command in ("install", "check"):
            with self.subTest(command=command):
                result = self.run_script(command, "--harness", "codex")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("is not the agent-suite launcher", result.stderr)
                self.assertIsNone(self.recorded("launcher.json"))
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_refuses_a_link_at_the_launcher_path_even_to_a_real_launcher(self) -> None:
        self.write_lock()
        real = self.place_launcher()
        moved = self.root / "elsewhere-agent-suite"
        real.rename(moved)
        real.symlink_to(moved)
        result = self.run_script("--harness", "codex")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("is not the agent-suite launcher", result.stderr)
        self.assertIsNone(self.recorded("launcher.json"))

    def test_rejects_unknown_harnesses_and_commands(self) -> None:
        self.write_lock()
        self.assertEqual(self.run_script("--harness", "zsh").returncode, 2)
        self.assertEqual(self.run_script("uninstall", "--harness", "codex").returncode, 2)


class VerifyLockTest(Sandbox):
    """`verify-lock`: the pre-commit hook's offline check of a staged pin."""

    def verify(self, payload: str | None = None, *, environ: dict | None = None,
               lock: str = "-") -> subprocess.CompletedProcess:
        empty = self.root / "empty-path"
        empty.mkdir(exist_ok=True)
        base = {"HOME": str(self.home), "PATH": str(empty), "TMPDIR": str(self.temp)}
        base.update(environ or {})
        return subprocess.run([sys.executable, str(SCRIPT), "verify-lock", "--lock-file", lock],
                              input=payload, env=base, capture_output=True, text=True, check=False)

    def install_stable(self, sha: str, data_home: Path | None = None) -> None:
        """What an installation leaves behind: `current` resolving into versions/<sha>."""
        store = (data_home or self.home / ".local" / "share") / "agent-suite"
        (store / "versions" / sha).mkdir(parents=True)
        (store / "current").symlink_to(Path("versions") / sha)

    def test_accepts_a_valid_pin_from_stdin_with_no_installation(self) -> None:
        result = self.verify(lock_text())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_rejects_an_invalid_pin(self) -> None:
        for payload, fragment in ((lock_text(repository="https://github.com/fork/agent-suite.git"),
                                   "repository must be"),
                                  (lock_text(revision="main"), "revision must be"),
                                  ("{", "not valid JSON")):
            with self.subTest(fragment=fragment):
                result = self.verify(payload)
                self.assertEqual(result.returncode, 1)
                self.assertIn(fragment, result.stderr)

    def test_reads_a_lock_file_path(self) -> None:
        self.write_lock()
        self.assertEqual(self.verify(lock=str(self.lock)).returncode, 0)

    def test_pin_drift_from_the_installed_stable_version_is_only_a_warning(self) -> None:
        self.install_stable("a" * 39 + "b")
        result = self.verify(lock_text())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("warning", result.stderr)
        self.assertIn(VALID_SHA, result.stderr)
        self.assertIn("a" * 39 + "b", result.stderr)

    def test_matching_installation_is_silent(self) -> None:
        self.install_stable(VALID_SHA)
        result = self.verify(lock_text())
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_honors_an_absolute_xdg_data_home(self) -> None:
        data = self.root / "data"
        self.install_stable("a" * 39 + "b", data_home=data)
        result = self.verify(lock_text(), environ={"XDG_DATA_HOME": str(data)})
        self.assertIn("warning", result.stderr)

    def test_a_dangling_current_link_is_not_an_error(self) -> None:
        store = self.home / ".local" / "share" / "agent-suite"
        store.mkdir(parents=True)
        (store / "current").symlink_to("versions/" + "c" * 40)
        self.assertEqual(self.verify(lock_text()).returncode, 0)


class PinnedRetrievalTest(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.upstream = Upstream(self.root)
        self.environ = {"HOME": str(self.home), "PATH": os.environ["PATH"],
                        "AGENT_SUITE_BOOTSTRAP_REVISION": "f" * 40}

    def install(self, revision: str, url: str | None = None, exit_code: int = 0) -> int:
        arguments = bootstrap.installer_arguments("install", ["codex"], str(self.lock), str(self.dotfiles), [])
        environ = {**self.environ, "FAKE_EXIT": str(exit_code)}
        return bootstrap.install_pinned(url or self.upstream.url, revision, arguments, environ)

    def rejected(self, revision: str, fragment: str, url: str | None = None) -> None:
        with self.assertRaises(bootstrap.BootstrapError) as caught:
            self.install(revision, url)
        self.assertEqual(caught.exception.exit_code, 1)
        self.assertIn(fragment, str(caught.exception))
        self.assertIsNone(self.recorded("installed.json"), "the installer must not run")
        self.assertEqual(list(self.temp.iterdir()), [], "temporary storage must be removed")

    def test_fresh_install_runs_the_pinned_installer_then_cleans_up(self) -> None:
        self.assertEqual(self.install(self.upstream.first), 0)
        record = self.recorded("installed.json")
        self.assertEqual(record["argv"], ["install", "--harness", "codex", "--lock-file", str(self.lock),
                                          "--dotfiles-root", str(self.dotfiles)])
        self.assertEqual(record["head"], self.upstream.first)
        self.assertIsNone(record["handoff"])
        self.assertTrue(record["script"].startswith(str(self.temp)))
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_fetches_with_history(self) -> None:
        checkout = bootstrap.retrieve(self.upstream.url, self.upstream.first, str(self.temp))
        shallow = bootstrap._git(["rev-parse", "--is-shallow-repository"], cwd=checkout).stdout.strip()
        self.assertEqual(shallow, b"false")

    def test_propagates_the_installers_exit_code(self) -> None:
        for code in (1, 2, 3, 4):
            with self.subTest(code=code):
                self.assertEqual(self.install(self.upstream.tip, exit_code=code), code)
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_rejects_a_fork_only_commit(self) -> None:
        self.rejected(self.upstream.fork, "not on the default branch")

    def test_rejects_an_unreachable_commit(self) -> None:
        self.rejected("1234567890abcdef1234567890abcdef12345678", "cannot fetch commit")

    def test_rejects_a_sha_naming_something_other_than_that_commit(self) -> None:
        self.rejected(self.upstream.tag_object, "not the pinned commit itself")

    def test_an_unreachable_repository_fails_cleanly(self) -> None:
        self.rejected(self.upstream.first, "cannot fetch the default branch", url=(self.root / "absent.git").as_uri())

    def test_inherited_git_configuration_cannot_redirect_the_repository(self) -> None:
        # A repository whose default branch holds the fork commit: were the redirect honored, it would pass.
        other = Upstream(self.root, "other")
        git("push", "--quiet", str(other.bare), f"{self.upstream.fork}:refs/heads/main", "--force",
            cwd=self.upstream.bare)
        redirect = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{other.url}.insteadOf",
                    "GIT_CONFIG_VALUE_0": self.upstream.url, "GIT_DIR": str(other.bare)}
        with mock.patch.dict(os.environ, redirect):
            self.rejected(self.upstream.fork, "not on the default branch")


class HardeningTest(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.upstream = Upstream(self.root)

    def test_a_personal_git_attributes_file_cannot_rewrite_the_checkout(self) -> None:
        attributes = self.home / ".config" / "git" / "attributes"
        attributes.parent.mkdir(parents=True)
        attributes.write_text("* text eol=crlf\n")
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
            checkout = bootstrap.retrieve(self.upstream.url, self.upstream.first, str(self.temp))
        self.assertNotIn(b"\r", (Path(checkout) / "scripts" / "install.py").read_bytes())

    def test_sigterm_still_removes_the_temporary_storage(self) -> None:
        started = self.root / "started"
        driver = (
            "import importlib.util, signal, sys, tempfile\n"
            "spec = importlib.util.spec_from_file_location('b', sys.argv[1])\n"
            "b = importlib.util.module_from_spec(spec); spec.loader.exec_module(b)\n"
            "tempfile.tempdir = sys.argv[2]\n"
            "b.exit_on_termination()\n"
            "b.install_pinned(sys.argv[3], sys.argv[4], ['install'], {'HOME': sys.argv[5], 'FAKE_HANG': sys.argv[6],"
            " 'PATH': '/usr/bin:/bin'})\n")
        process = subprocess.Popen([sys.executable, "-c", driver, str(SCRIPT), str(self.temp), self.upstream.url,
                                    self.upstream.first, str(self.home), str(started)])
        self.addCleanup(process.kill)
        for _ in range(300):
            if started.exists():
                break
            time.sleep(0.05)
        self.assertTrue(started.exists(), "the pinned installer never started")
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=20), 128 + signal.SIGTERM)
        self.assertEqual(list(self.temp.iterdir()), [])


class PythonVersionTest(unittest.TestCase):
    def test_older_python_exits_2_with_setup_instructions(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = bootstrap.run(["--harness", "codex"], {"HOME": "/nonexistent"}, version_info=(3, 11))
        self.assertEqual(code, 2)
        self.assertIn("Python 3.12 or newer is required", stderr.getvalue())
        self.assertIn("python3.12 scripts/bootstrap-agent-suite.py", stderr.getvalue())

    def test_the_gate_runs_before_anything_else(self) -> None:
        # With an unreadable lock and an unknown harness, only the version check may speak.
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = bootstrap.run(["--harness", "zsh", "--lock-file", "/nonexistent"], {}, version_info=(3, 6, 0))
        self.assertEqual(code, 2)
        self.assertNotIn("usage", stderr.getvalue())

    def test_verify_lock_runs_on_any_python_3(self) -> None:
        """The pre-commit check is stdlib-only, so an older interpreter still guards the pin."""
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "agent-suite.lock"
            lock.write_text(lock_text())
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                ok = bootstrap.run(["verify-lock", "--lock-file", str(lock)], {"HOME": tmp}, version_info=(3, 8))
                lock.write_text(lock_text(revision="main"))
                bad = bootstrap.run(["verify-lock", "--lock-file", str(lock)], {"HOME": tmp}, version_info=(3, 8))
        self.assertEqual((ok, bad), (0, 1))
        self.assertNotIn("is required", stderr.getvalue())
        self.assertIn("revision must be", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
