# dotfiles

Personal dotfiles managed with **GNU Stow**, plus the pin that selects which revision of
the agent suite this machine installs. Read this before changing files here.

## How this repo is structured

Each top-level directory is a **Stow package**. Its internal layout mirrors the path
relative to the home directory, because `.stowrc` sets `--target=~`. Applying a package
symlinks its contents into `~`.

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
Make never stows `antigravity` or `codex`, and `claude/.stow-local-ignore` keeps Stow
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

`agent-suite/` is still a git submodule at this revision, and the `antigravity`,
`claude` and `codex` packages still track their old links into it, along with the
legacy `scripts/links.py` and its tests. Nothing in Make uses them; they remain so a
machine that has not yet run the new `make install` keeps working, and the installer
uses them as evidence when it adopts that machine's old links. A later change retires
them, and waits until `scripts/test_agent_suite.py` passes. `README.md` holds the
procedures users need before that: moving a machine from the submodule, recovering
folded harness roots or Claude data written into the old links, preserving local work
in the submodule checkout before the retirement pull, and returning a migrated machine
to the legacy Stow layout. Keep those in sync with the installer's behavior; the
rehearsals run the preservation and return procedures straight from `README.md`.

## Claude settings

`~/.claude/settings.json` is machine-local: which plugins and marketplaces a machine
enables describes the box, not the repo. The installer seeds it from the suite's
`platforms/claude/settings.json.example` when absent, and on a machine that used the
old layout moves the gitignored `claude/.claude/settings.json` into a private local
file. `make check` fails when required deny rules or hooks are missing from it.
`.gitignore` keeps `claude/.claude/settings.json`, and the runtime state a folded
`~/.claude`, `~/.codex` or `~/.gemini` once wrote into those packages, out of Git;
in the `claude` package it tracks only `output-styles/` and the legacy links. Its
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

Tests run in disposable homes and repositories: `scripts/test_make.py` covers Make and
the hook with a fake launcher, `scripts/test_bootstrap_agent_suite.py` the bootstrap,
and `scripts/test_links.py` the legacy `links.py`. `scripts/test_agent_suite.py`
rehearses the migration end to end with real Stow, Make, Git and the pinned installer:
from the legacy revision's own `make install` through the transition pull to the
current one, restows, the README's recovery of folded roots and of Claude data written
into the old links, a redirected legacy link, the return to legacy Stow, and the
submodule checkout through the transition and retirement pulls. It needs the network,
fails rather than skips without it, and commits this checkout's uncommitted and
untracked changes into its disposable origin, so it tests the working tree. An
interrupted settings replacement and its recovery are covered by the installer's own
tests (`scripts/test_install_adoption.py` in agent-suite), not repeated here.

## Conventions

- Commits use Conventional Commits, scoped by package name (e.g. `docs(readme): ...`,
  `feat(claude): ...`, `chore(tmux): ...`). Repo-root files like this one and `README.md`
  use a descriptive scope such as `readme`, not a package scope.
- A pin or submodule pointer change uses the scope `agent-suite`.
- Never read or commit secret-bearing files (`.env`, keys, credentials, `~/.zsh_secrets`).
  `zsh/.zsh_secrets.example` holds placeholders only.
- Keep `README.md` in sync when adding, removing, or renaming a package.
