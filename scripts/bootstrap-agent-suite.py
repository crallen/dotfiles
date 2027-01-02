#!/usr/bin/env python3
"""Install or operate the agent suite at the revision `agent-suite.lock` pins.

    python3 scripts/bootstrap-agent-suite.py [COMMAND] [--harness NAME]... [--dotfiles-root PATH]
                                             [--lock-file PATH] [-- INSTALLER-ARGS...]

COMMAND is `install` (the default), `check`, `status`, `repair`, `update`
or `rollback`. Arguments after `--`, such as `--dry-run`, go to the
installer unchanged.

`verify-lock [--lock-file PATH]` is the pre-commit hook's offline check: it
validates the pin only, reading it from standard input when PATH is `-`,
and warns without failing when the installed stable version differs. It
fetches and runs nothing and needs no installation.

1. Validate the lock: exactly `version` 1, the approved `repository` and a
   full 40-character `revision`. Nothing is fetched or run before this.
2. With no harness selected, do nothing and exit 0.
3. With the launcher installed at `~/.local/bin/agent-suite`, run it by
   absolute path with the command, the selected harnesses, `--lock-file` and
   `--dotfiles-root`. The installed CLI decides which installer performs the
   operation and never moves the pin. Anything at that path that is not the
   suite's launcher (a regular file, not a link, whose second line is the
   installer's `# agent-suite launcher` marker) is refused with exit 2 and
   never run.
4. Otherwise, for `install` only, retrieve the pinned revision into a
   temporary directory: fetch the approved repository's default branch with
   full history, fetch the pinned commit if it is not on it, require that the
   commit is exactly the pin and an ancestor of that freshly fetched branch,
   check it out and run its `scripts/install.py install`. The temporary
   directory is removed afterwards. Other commands need an installation.

The exit code is the installer's own; this script adds 1 for an invalid pin
or a rejected or unreachable revision and 2 for invalid arguments or a
missing prerequisite. The lock file is read, never written.

This file stays parseable by any Python 3 so an older interpreter gets
setup instructions and exit 2 instead of a syntax error; `verify-lock`,
which is standard library only, runs on any Python 3.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile

REQUIRED = (3, 12)
PIN_VERSION = 1
APPROVED_REPOSITORY = "https://github.com/crallen/agent-suite.git"
FIELDS = ("version", "repository", "revision")
HARNESSES = ("claude", "codex", "antigravity")
# Commands taking harness selection and the dotfiles root, and those taking only the pin.
SCOPED_COMMANDS = ("install", "check", "status", "repair")
PIN_COMMANDS = ("update", "rollback")
VERIFY_COMMAND = "verify-lock"
LOCK_NAME = "agent-suite.lock"
ENTRY_SCRIPT = os.path.join("scripts", "install.py")
HANDOFF = "AGENT_SUITE_BOOTSTRAP_REVISION"  # the installer's own handoff; never passed on from here
# The second line of the launcher the installer places (agent-suite scripts/install_bootstrap.py).
LAUNCHER_MARKER = b"# agent-suite launcher\n"

EXIT_OK, EXIT_REJECTED, EXIT_USAGE = 0, 1, 2

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_UPSTREAM_REF = "refs/agent-suite/upstream"

# The installer's Git policy (agent-suite scripts/install_git.py): no system or
# global configuration, so `url.*.insteadOf` cannot redirect the approved
# repository; no replace refs, grafts or commit graph, so ancestry comes from
# the commit objects themselves; no hooks, no personal attributes file
# (~/.config/git/attributes applies without any configuration) and no `ext`
# transport.
_GIT_SETTINGS = [
    "-c", "core.useReplaceRefs=false",
    "-c", "core.commitGraph=false",
    "-c", "core.fsmonitor=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.attributesFile=/dev/null",
    "-c", "core.untrackedCache=false",
    "-c", "protocol.ext.allow=never",
    "-c", "submodule.recurse=false",
    "-c", "init.defaultBranch=bootstrap",
    "-c", "advice.detachedHead=false",
]
_GIT_INHERITED = ("PATH", "HOME", "TMPDIR", "LANG")


class BootstrapError(Exception):
    def __init__(self, message, exit_code=EXIT_USAGE):
        Exception.__init__(self, message)
        self.exit_code = exit_code


# ---------------------------------------------------------------- the pin


def parse_pin(payload, source):
    """The pinned revision from lock content `payload` (bytes), or BootstrapError naming `source`."""
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        raise BootstrapError("%s: is not UTF-8 text" % source, EXIT_REJECTED)
    try:
        data = json.loads(text, object_pairs_hook=_unique_keys)
    except ValueError as error:
        raise BootstrapError("%s: is not valid JSON: %s" % (source, error), EXIT_REJECTED)
    if not isinstance(data, dict):
        raise BootstrapError("%s: must be a JSON object" % source, EXIT_REJECTED)
    missing = [f for f in FIELDS if f not in data]
    extra = sorted(set(data) - set(FIELDS))
    if missing or extra:
        problems = []
        if missing:
            problems.append("missing " + ", ".join(missing))
        if extra:
            problems.append("unknown " + ", ".join(extra))
        raise BootstrapError("%s: must have exactly version, repository and revision (%s)"
                             % (source, "; ".join(problems)), EXIT_REJECTED)
    version = data["version"]
    if type(version) is not int or version != PIN_VERSION:  # true and 1.0 are not the integer 1
        raise BootstrapError("%s: version must be the integer %d, got %r" % (source, PIN_VERSION, version),
                             EXIT_REJECTED)
    if data["repository"] != APPROVED_REPOSITORY:
        raise BootstrapError("%s: repository must be %s, got %r" % (source, APPROVED_REPOSITORY, data["repository"]),
                             EXIT_REJECTED)
    revision = data["revision"]
    if not isinstance(revision, str) or not _SHA.match(revision):
        raise BootstrapError("%s: revision must be a full 40-character lowercase hexadecimal commit ID, "
                             "not a branch, tag or path; got %r" % (source, revision), EXIT_REJECTED)
    if len(set(revision)) == 1:
        raise BootstrapError("%s: revision %s is a placeholder, not a real commit" % (source, revision),
                             EXIT_REJECTED)
    return revision


def read_pin(path):
    """The pinned revision in the lock file at `path`, which must be a regular file, not a link."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise BootstrapError("%s: is not a regular file" % path, EXIT_REJECTED)
        with open(path, "rb") as handle:
            payload = handle.read()
    except OSError as error:
        raise BootstrapError("%s: cannot be read: %s" % (path, error.strerror), EXIT_USAGE)
    return parse_pin(payload, path)


class _DuplicateKey(ValueError):
    pass


def _unique_keys(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise _DuplicateKey("repeats the field %s" % key)
        seen[key] = value
    return seen


# ---------------------------------------------------------------- retrieval


def install_pinned(repository, revision, installer_args, environ):
    """Retrieve `revision` of `repository` into temporary storage, verify it and run its installer.

    The CLI passes only the approved repository; tests pass a local fixture.
    Returns the installer's exit code. The temporary storage is removed
    whatever happens.
    """
    if shutil.which("git") is None:
        raise BootstrapError("git is required to retrieve the pinned suite; install Git and rerun")
    workdir = tempfile.mkdtemp(prefix="agent-suite-bootstrap-")
    try:
        checkout = retrieve(repository, revision, workdir)
        return _run([sys.executable, "-E", "-s", "-B", os.path.join(checkout, ENTRY_SCRIPT)] + installer_args,
                    environ)
    finally:
        _remove(workdir)


def retrieve(repository, revision, workdir):
    """Check out the exact commit `revision` of `repository` under `workdir`; its path.

    The default branch is fetched with full history first. The commit is
    accepted only when it is exactly `revision` and an ancestor of that
    branch, so a fork-only commit the host serves through the parent URL is
    rejected.
    """
    checkout = os.path.join(workdir, "agent-suite")
    _git(["init", "--quiet", checkout], what="create a repository in %s" % workdir)
    _fetch(checkout, repository, "+HEAD:" + _UPSTREAM_REF, "the default branch")
    if not _has_commit(checkout, revision):
        _fetch(checkout, repository, revision, "commit %s" % revision)
    found = _git(["rev-parse", "--verify", "--quiet", "--end-of-options", revision + "^{commit}"],
                 cwd=checkout, check=False)
    sha = found.stdout.decode().strip()
    if found.returncode != 0:
        raise BootstrapError("%s has no commit %s" % (repository, revision), EXIT_REJECTED)
    if sha != revision:
        raise BootstrapError("%s names an object whose commit is %s, not the pinned commit itself"
                             % (revision, sha), EXIT_REJECTED)
    ancestry = _git(["merge-base", "--is-ancestor", revision, _UPSTREAM_REF], cwd=checkout, check=False)
    if ancestry.returncode == 1:
        raise BootstrapError("commit %s is not on the default branch of %s; a fork-only or unreachable "
                             "commit is never installed" % (revision, repository), EXIT_REJECTED)
    if ancestry.returncode != 0:
        raise BootstrapError("cannot check the ancestry of %s: %s" % (revision, _detail(ancestry)), EXIT_REJECTED)
    _git(["checkout", "--quiet", "--detach", revision], cwd=checkout, what="check out %s" % revision)
    head = _git(["rev-parse", "HEAD"], cwd=checkout, what="read the checked-out commit").stdout.decode().strip()
    if head != revision:
        raise BootstrapError("checked out %s instead of the pinned %s" % (head, revision), EXIT_REJECTED)
    return checkout


def _fetch(checkout, repository, refspec, what):
    result = _git(["-c", "fetch.fsckObjects=true", "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                   "--end-of-options", repository, refspec], cwd=checkout, network=True, check=False)
    if result.returncode != 0:
        raise BootstrapError("cannot fetch %s from %s: %s" % (what, repository, _detail(result)), EXIT_REJECTED)


def _has_commit(checkout, sha):
    result = _git(["cat-file", "-t", sha], cwd=checkout, check=False)
    return result.returncode == 0 and result.stdout.strip() == b"commit"


def _git(args, cwd=None, network=False, check=True, what=None):
    """Run Git under the installer's policy: an allowlisted environment and no outside configuration."""
    environ = dict((k, v) for k, v in os.environ.items() if k in _GIT_INHERITED or k.startswith("LC_"))
    environ.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_GRAFT_FILE": os.devnull,
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "",
        "SSH_ASKPASS": "",
    })
    command = ["git"] + _GIT_SETTINGS
    if not network:
        command += ["-c", "protocol.allow=never"]
        environ["GIT_NO_LAZY_FETCH"] = "1"
    command.append("--no-optional-locks")
    if cwd is not None:
        command += ["-C", cwd]
    result = subprocess.run(command + args, capture_output=True, env=environ, check=False)
    if check and result.returncode != 0:
        raise BootstrapError("cannot %s: %s" % (what or "run git " + args[0], _detail(result)), EXIT_REJECTED)
    return result


def _detail(result):
    return result.stderr.decode(errors="replace").strip() or "exit %d" % result.returncode


def _remove(path):
    def writable(function, target, _error):
        os.chmod(os.path.dirname(target), stat.S_IRWXU)
        function(target)
    shutil.rmtree(path, onexc=writable)


# ---------------------------------------------------------------- dispatch


def _run(command, environ):
    """Run `command` with `environ` minus the installer's handoff; its exit code, 128+N for signal N."""
    child = dict((k, v) for k, v in environ.items() if k != HANDOFF)
    child["PYTHONDONTWRITEBYTECODE"] = "1"
    code = subprocess.run(command, env=child, check=False).returncode
    return 128 - code if code < 0 else code


def launcher_path(environ):
    home = environ.get("HOME", "")
    if not home or not os.path.isabs(home):
        raise BootstrapError("HOME must be an absolute path")
    return os.path.join(home, ".local", "bin", "agent-suite")


def launcher_state(path):
    """None when nothing is at `path`, else whether the suite's launcher there is executable.

    Raises BootstrapError (exit 2) when something else is there: a link, a
    non-regular file or a file without the launcher's marker, such as a pipx
    console script of the same name.
    """
    foreign = BootstrapError("%s exists and is not the agent-suite launcher; it was not run. Move it aside "
                             "and rerun `make install` to install the suite's own launcher" % path)
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise foreign
        # O_NOFOLLOW and the second check close the gap if the path changes meanwhile.
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    except OSError as error:
        raise BootstrapError("%s cannot be read: %s" % (path, error.strerror))
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise foreign
        handle.readline()
        if handle.readline() != LAUNCHER_MARKER:
            raise foreign
    return os.access(path, os.X_OK)


def installer_arguments(command, harnesses, lock_file, dotfiles_root, extra):
    if command in SCOPED_COMMANDS:
        scoped = []
        for harness in harnesses:
            scoped += ["--harness", harness]
        return [command] + scoped + ["--lock-file", lock_file, "--dotfiles-root", dotfiles_root] + extra
    return [command, "--lock-file", lock_file] + extra


def parse_arguments(argv, default_root):
    """(command, harnesses, lock file, dotfiles root, installer extras) from `argv`."""
    import argparse

    extra = []
    if "--" in argv:
        split = argv.index("--")
        argv, extra = argv[:split], argv[split + 1:]
    parser = argparse.ArgumentParser(prog="bootstrap-agent-suite.py",
                                     description="Install or operate the agent suite at the pinned revision.")
    parser.add_argument("command", nargs="?", default="install",
                        choices=SCOPED_COMMANDS + PIN_COMMANDS + (VERIFY_COMMAND,))
    parser.add_argument("--harness", action="append", default=[], choices=HARNESSES,
                        help="a selected harness; repeat for each, none skips the suite entirely")
    parser.add_argument("--dotfiles-root", default=default_root, metavar="PATH",
                        help="the dotfiles checkout (default: this script's repository)")
    parser.add_argument("--lock-file", metavar="PATH",
                        help="the pin (default: agent-suite.lock in the dotfiles root); "
                             "`-` reads it from standard input for verify-lock")
    args = parser.parse_args(argv)
    root = os.path.abspath(args.dotfiles_root)
    if args.lock_file == "-" and args.command != VERIFY_COMMAND:
        parser.error("--lock-file - is accepted only by verify-lock")
    lock = "-" if args.lock_file == "-" else os.path.abspath(args.lock_file or os.path.join(root, LOCK_NAME))
    harnesses = [h for i, h in enumerate(args.harness) if h not in args.harness[:i]]
    return args.command, harnesses, lock, root, extra


def run(argv, environ, version_info=None):
    """The bootstrap; returns its exit code."""
    version_info = tuple(version_info or sys.version_info)[:2]
    # verify-lock is stdlib-only and offline, so the pre-commit hook guards the pin on any Python 3.
    if version_info < REQUIRED and list(argv)[:1] != [VERIFY_COMMAND]:
        sys.stderr.write(
            "agent-suite: error: Python %d.%d or newer is required, but %s is %d.%d.\n"
            "Install Python %d.%d+ (for example from your package manager, Homebrew or python.org)\n"
            "and rerun with that interpreter, such as: python3.12 scripts/bootstrap-agent-suite.py\n"
            % (REQUIRED + (sys.executable or "python3",) + version_info + REQUIRED))
        return EXIT_USAGE
    default_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        command, harnesses, lock, root, extra = parse_arguments(list(argv), default_root)
    except SystemExit as stop:  # argparse has printed usage or help
        return stop.code if isinstance(stop.code, int) else EXIT_USAGE
    try:
        if command == VERIFY_COMMAND:
            return verify_lock(lock, environ)
        revision = read_pin(lock)
        if not harnesses:
            _note("no harness selected; skipping the agent suite")
            return EXIT_OK
        arguments = installer_arguments(command, harnesses, lock, root, extra)
        launcher = launcher_path(environ)
        if launcher_state(launcher):
            return _run([launcher] + arguments, environ)
        if command != "install":
            raise BootstrapError("agent-suite is not installed at %s; run `make install` first" % launcher)
        _note("retrieving pinned revision %s from %s" % (revision, APPROVED_REPOSITORY))
        return install_pinned(APPROVED_REPOSITORY, revision, arguments, environ)
    except BootstrapError as error:
        sys.stderr.write("agent-suite: error: %s\n" % error)
        return error.exit_code


def verify_lock(lock, environ):
    """Validate the pin at `lock` (`-` for standard input) offline; warn on drift from the installation."""
    if lock == "-":
        revision = parse_pin(sys.stdin.buffer.read(), "the staged agent-suite.lock")
    else:
        revision = read_pin(lock)
    installed = installed_stable(environ)
    if installed is not None and installed != revision:
        _note("warning: the pin names %s, but this machine's stable version is %s; "
              "`make install` installs the pin, `make check` reports the difference" % (revision, installed))
    return EXIT_OK


def installed_stable(environ):
    """The SHA the installation's `current` link selects, or None without one. Reads links only."""
    home = environ.get("HOME", "")
    if not home or not os.path.isabs(home):
        return None
    data = environ.get("XDG_DATA_HOME", "")
    if not data or not os.path.isabs(data):
        data = os.path.join(home, ".local", "share")
    store = os.path.join(data, "agent-suite")
    current = os.path.join(store, "current")
    if not os.path.islink(current):
        return None
    resolved = os.path.realpath(current)
    versions = os.path.realpath(os.path.join(store, "versions"))
    if os.path.dirname(resolved) != versions:
        return None
    name = os.path.basename(resolved)
    return name if _SHA.match(name) else None


def exit_on_termination():
    """Turn SIGTERM and SIGHUP into SystemExit(128+N), so cleanup such as the temporary checkout's still runs."""
    import signal

    def stop(signum, _frame):
        raise SystemExit(128 + signum)
    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)


def _note(message):
    sys.stderr.write("agent-suite: %s\n" % message)


if __name__ == "__main__":
    exit_on_termination()
    sys.exit(run(sys.argv[1:], os.environ))
