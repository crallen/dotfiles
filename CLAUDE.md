# dotfiles

Personal dotfiles managed with **GNU Stow**, plus the pin that selects which revision of
the agent suite this machine installs. Read this before changing files here.

## How this repo is structured

Each package directory is a **Stow package**: its internal layout mirrors the path
relative to the home directory, because `.stowrc` sets `--target=~`, and applying it
symlinks its contents into `~`. The other top-level directories are not packages:
`scripts/` holds the suite bootstrap and the tests, `docs/` the specs, and `.github/`
and `.githooks/` the CI workflow and Git hooks.

| Package | Symlinks to |
|---|---|
| `claude/.claude/output-styles/*` | `~/.claude/output-styles/*` |
| `ghostty/.config/ghostty/*` | `~/.config/ghostty/*` |
| `neovim/.config/nvim/*` | `~/.config/nvim/*` |
| `starship/.config/starship.toml` | `~/.config/starship.toml` |
| `tmux/.tmux.conf` | `~/.tmux.conf` |
| `zsh/.zshenv` | `~/.zshenv` |
| `zsh/.zshrc` | `~/.zshrc` |

So a file at `<package>/<path>` is what lives at `~/<path>` once stowed. To add a new
config file, place it inside the matching package at the path it should occupy under `~`.

`antigravity`, `claude` and `codex` are also **harness selectors**. Selecting one makes
Make install the agent suite for that harness through its own installer, not Stow.
`antigravity` and `codex` are names only, with no package directory, and Make never
stows them; do not add one. `claude/.stow-local-ignore` keeps Stow
to Claude's personal content; the entries the installer owns (`settings.json`,
`skills`, `agents`, `CLAUDE.md`) are excluded there, and that file replaces Stow's
default ignore list, so it carries those defaults too. Make stows `claude` with
`--no-folding` into a real `~/.claude`.

`t3code` is a name in `ALL`/`packages.local` with no directory: selecting it makes
`make install` run `make t3-service`, which installs T3 Code's own background service
(`t3 service install`). Do not add a unit or start script for it here; a server not
started by t3's launcher cannot update itself from a remote client.

## Working here

- **Editing an already-symlinked file is live** — the change takes effect immediately,
  no restow needed (just reload the affected app).
- **Adding, deleting, or renaming files** in a package requires `stow --restow <package>`
  to update the symlinks (`make relink` for `claude`, which passes the right flags).
- Files are edited **in this repo**, never through the `~` symlink targets.

## The agent suite is pinned, not stowed

The agents and skills live in [agent-suite](https://github.com/crallen/agent-suite).
`agent-suite.lock` pins the exact commit this repo installs: JSON with `version` 1, the
approved `repository` URL and a full 40-character `revision`. The installer keeps
immutable versions under `~/.local/share/agent-suite`, links each harness's entries to
the active one, and puts its launcher at `~/.local/bin/agent-suite`.

`scripts/bootstrap-agent-suite.py` is the only way Make reaches it. It validates the
lock before fetching or running anything, does nothing when no harness is selected,
runs the installed launcher by absolute path when there is one (refusing anything at
that path that is not the suite's own launcher, such as a link or a pipx script of
the same name), and otherwise, for
`install` only, retrieves the pinned commit into temporary storage, verifies it is on
the suite's default branch, and runs its installer. It never writes the lock.

**Changes to an agent or skill belong in agent-suite**, in its own clone; follow its
README and `AGENTS.md`. To try them here, point a harness at the clone with
`agent-suite dev enable <harness> --source <clone>` (and `agent-suite repair --harness
<harness>` after adding or removing a skill); `agent-suite dev disable <harness>`
returns it to the pin. After the change merges upstream, `make update` installs the
new default branch and rewrites the lock; commit that with the scope `agent-suite`.

This repo holds no copy of the suite: no submodule, no links into one, no skill list.
Older revisions kept it as a submodule at `agent-suite/` with links into it in the
harness packages; a machine that pulled this revision from one may still have that
checkout, which `.gitignore` keeps out of Git and which nothing here uses. The
installer recognizes the links those revisions left in `~` by their literal legacy
paths and adopts them. `README.md` holds the procedures users need for that: moving
a machine from the submodule, recovering folded harness roots or Claude data written
into the old links, preserving local work in the submodule checkout before the
retirement pull, and returning a migrated machine to the legacy Stow layout and
forward again. Keep those in sync with the installer's behavior; the rehearsals run
them straight from `README.md`.

## Claude settings

`~/.claude/settings.json` is machine-local: which plugins and marketplaces a machine
enables describes the box, not the repo. The installer seeds it from the suite's
`platforms/claude/settings.json.example` when absent, and on a machine that used the
old layout moves the gitignored `claude/.claude/settings.json` into a private local
file. `make check` fails when required deny rules or hooks are missing from it.
`.gitignore` keeps `claude/.claude/settings.json`, and the runtime state a folded
`~/.claude`, `~/.codex` or `~/.gemini` once wrote into those packages, out of Git;
in the `claude` package it tracks only `output-styles/`. Its
`.stow-local-ignore` is an allowlist the same way, so Stow links only
`output-styles/`.

## Managing it

`make help` lists the targets and variables.

```sh
make install   # secrets and hooks, harness roots, the suite at the pin, then Stow and the T3 service
make check     # the pin and every selected harness against it; fails on drift
make status    # stowed packages, the T3 service, suite health and overrides
make update    # move to the suite's default branch and rewrite the lock (DRY_RUN=1 previews)
make rollback  # back to the previous stable version, or REV=<sha>, rewriting the lock
make repair    # restore the selected harnesses' suite entries
make relink    # repair, then restow claude
```

`make install` fails, skipping Stow and the service, when the suite step fails; Claude
is never stowed after a skipped or failed harness setup. Stow conflicts are reported
with Stow's own diagnostic and fail the target. Every delegated failure fails the
target, with the installer's own message and exit code printed; Make itself exits 2.
`update` and `rollback` print the lock diff but never stage or commit it. `DRY_RUN=1`
previews `install`, `update`, `rollback`, `repair` and `relink`: the suite gets
`--dry-run`, Stow gets `-n`, and nothing else runs. Package names from `PACKAGES` or
`packages.local` must each be one of the packages, and `REV` a full commit ID; both
reach recipes only after that check, and `PYTHON` and `REV` only through the
environment.

`make hooks` points this repo at `.githooks`; `make install` does it for you. The
pre-commit hook runs any clone-local `.git/hooks/pre-commit` first, then, when the
commit changes `agent-suite.lock`, validates the staged lock's format and repository
offline, on any Python 3. It needs no installation and only warns when the staged pin
differs from the installed version. `make check` warns when `core.hooksPath` is unset.

**Not every package belongs on every machine.** `make` acts on all of them unless a
`packages.local` file names the subset this machine wants — one name per line,
gitignored, since it describes the box rather than the repo. `PACKAGES="..."` overrides
it for one run. A machine with no such file gets everything, which is the right default
for a fresh Linux box. Prefer that file over detecting the OS: what makes a package
inapplicable is usually a real config already sitting at its target, not the platform.

Tests run in disposable homes and repositories: `scripts/test_make.py` covers Make, the
hook and the ignore rules with a fake launcher, and checks that nothing of the suite is
tracked here; `scripts/test_bootstrap_agent_suite.py` covers the bootstrap.
`scripts/test_agent_suite.py` rehearses with real Stow, Make, Git and the pinned
installer, across three revisions: the legacy one, the transitional one (the last that
tracked the submodule), and this checkout. It covers migration from the legacy
revision's own `make install` through the transition and on to this revision, a
machine skipping the transition, restows, the README's recovery procedures, the
return to legacy Stow and forward again, the submodule checkout through the
transition and retirement pulls, `make update` and offline `make rollback` rewriting
the pin, a failed update, and a development override. It needs the network and full
history, fails rather than skips without them, and commits this checkout's
uncommitted and untracked changes into its disposable origin, so it tests the working
tree. An interrupted settings replacement and its recovery are covered by the
installer's own tests (`scripts/test_install_adoption.py` in agent-suite), not
repeated here.

## Conventions

- Commits use Conventional Commits, scoped by package name (e.g. `docs(readme): ...`,
  `feat(claude): ...`, `chore(tmux): ...`). Repo-root files like this one and `README.md`
  use a descriptive scope such as `readme`, not a package scope.
- A pin change uses the scope `agent-suite`.
- Never read or commit secret-bearing files (`.env`, keys, credentials, `~/.zsh_secrets`).
  `zsh/.zsh_secrets.example` holds placeholders only.
- Keep `README.md` in sync when adding, removing, or renaming a package.
