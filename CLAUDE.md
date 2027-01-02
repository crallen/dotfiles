# dotfiles

Personal dotfiles managed with **GNU Stow**. Read this before changing files here.

## How this repo is structured

Each top-level directory is a **Stow package**. Its internal layout mirrors the path
relative to the home directory, because `.stowrc` sets `--target=~`. Applying a package
symlinks its contents into `~`.

| Package | Symlinks to |
|---|---|
| `antigravity/.gemini/config/*` | `~/.gemini/config/*` |
| `claude/.claude/*` | `~/.claude/*` |
| `codex/.codex/AGENTS.md` | `~/.codex/AGENTS.md` |
| `codex/.codex/skills/*` | `~/.codex/skills/*` |
| `ghostty/.config/ghostty/*` | `~/.config/ghostty/*` |
| `neovim/.config/nvim/*` | `~/.config/nvim/*` |
| `starship/.config/starship.toml` | `~/.config/starship.toml` |
| `tmux/.tmux.conf` | `~/.tmux.conf` |
| `zsh/.zshenv` | `~/.zshenv` |
| `zsh/.zshrc` | `~/.zshrc` |

So a file at `<package>/<path>` is what lives at `~/<path>` once stowed. To add a new
config file, place it inside the matching package at the path it should occupy under `~`.

`agent-suite/` is **not** a Stow package. It is a git submodule, described below.

`t3code` is a name in `ALL`/`packages.local` with no directory: selecting it makes
`make install` run `make t3-service`, which installs T3 Code's own background service
(`t3 service install`). Do not add a unit or start script for it here; a server not
started by t3's launcher cannot update itself from a remote client.

## Working here

- **Editing an already-symlinked file is live** — the change takes effect immediately,
  no restow needed (just reload the affected app).
- **Adding, deleting, or renaming files** in a package requires `stow --restow <package>`
  to update the symlinks — *except* below a package entry that is itself a symlink (every
  path in the table under "The agent suite is a submodule"). Stow links to those entries
  as single files and never descends, so anything added inside them is live immediately.
- Files are edited **in this repo**, never through the `~` symlink targets.

## The agent suite is a submodule

The agents and skills live in
[agent-suite](https://github.com/crallen/agent-suite), checked out at `agent-suite/`.
The harness packages hold symlinks into it rather than real files:

| Package path | Submodule target |
|---|---|
| `antigravity/.gemini/config/AGENTS.md` | `agent-suite/platforms/antigravity/AGENTS.md` |
| `antigravity/.gemini/config/skills` | `agent-suite/platforms/antigravity/skills` |
| `antigravity/.gemini/config/hooks.json` | `agent-suite/platforms/antigravity/hooks.json` |
| `antigravity/.gemini/config/hooks` | `agent-suite/platforms/antigravity/hooks` |
| `claude/.claude/agents` | `agent-suite/platforms/claude/agents` |
| `claude/.claude/skills` | `agent-suite/skills` |
| `claude/.claude/CLAUDE.md` | `agent-suite/platforms/claude/CLAUDE.md` |
| `codex/.codex/AGENTS.md` | `agent-suite/platforms/codex/AGENTS.md` |
| `codex/.codex/skills/<name>` | `agent-suite/platforms/codex/skills/<name>` |

Stowing yields a chain — `~/.claude/skills` → `claude/.claude/skills` →
`agent-suite/skills` — which every harness resolves transparently.

The `codex` package links **per skill** rather than linking the `skills` directory
whole, because `~/.codex/skills` is Codex's own directory: it holds the bundled
`.system` skills. Stow descends into it and adds the suite's skills alongside them.
That also means a newly shared skill needs `make relink` before Codex sees it —
restow alone is not enough, because the package has no link to that skill yet.
The claude and antigravity packages need nothing, their whole directory being one link.

Adding a new top-level entry to one of those packages is the other case: `~/.claude`
and `~/.gemini/config` are real directories the harness owns, so stow links each
entry separately and a brand-new one does not exist
under `~` until a restow creates it. `make relink` restows all three for that reason.

**Changes to an agent or skill belong in the submodule**, not here. Follow
`agent-suite/README.md` for its sync and validation rules; its own CI enforces them.
Editing a suite file is live immediately, same as any other symlinked file. Persisting
it takes a pull request in the suite, then a pointer bump here once it merges:

```sh
cd agent-suite && git switch -c <type>/<topic>   # the submodule often sits on a detached HEAD
git commit ... && git push -u origin HEAD && gh pr create
cd .. && git add agent-suite && git commit       # after the merge: bump the pointer
```

A PR touching the suite's `skills/` or `platforms/` must carry an eval report or an
`evals: n/a` line, or its CI fails; "Evals" in `agent-suite/AGENTS.md` covers both.
Open suite PRs with `gh` from inside `agent-suite/`: a PR tool bound to this checkout
targets the dotfiles branch, not the submodule's.

The pointer bump can be batched — dotfiles simply lags the suite until you make one.
On a fresh machine, clone with `--recurse-submodules` (or run `git submodule update
--init`) before stowing, or the symlinks dangle.

## The `claude/` package is the live Claude Code config

`claude/.claude/` is symlinked to `~/.claude/`, so editing files here edits the active
Claude Code configuration. Beyond the submodule symlinks above, it holds `settings.json`
and the other harness-local files.

`settings.json` is **gitignored** — which plugins and marketplaces a machine enables
describes the box, not the repo, and a private marketplace path should not land in a
public one. It is still a real file in the package, so stow links it like any other.
`make install` seeds it from the suite's example when absent, before it stows:

```sh
cp agent-suite/platforms/claude/settings.json.example claude/.claude/settings.json
```

That step exists because Stow says nothing when the file is missing —
`~/.claude/settings.json` simply never appears, and the deny list guarding `.env`
files and private keys goes with it. Run the copy by hand only outside `make install`.

## Managing it

`make help` lists the targets. The two worth knowing:

```sh
make check    # every suite link resolves, then the suite's own validator
make relink   # repair the links, restow antigravity, claude, codex, then verify ~
```

`make check` covers something neither repo's own tooling can. The suite's
`validate-config.py` runs inside the submodule and cannot see this repo, so a skill
shared to codex upstream can pass every check there while never reaching Codex,
because the `codex` package has no matching link. `scripts/links.py` owns that
manifest — the fixed whole-directory and index links plus one per codex skill — and `--relink`
repairs anything missing, wrong, or stale. It changes nothing unless every suite source
exists and every package directory is a real directory in this repo, and it replaces or
removes only links that point into `agent-suite/`; a link aimed anywhere else is left alone.

It then checks every live entry of the selected harnesses under `~` — each whole-directory
link and every codex skill — and fails unless each resolves to exactly its suite source.
The selection comes from `--packages`, else `packages.local`, else all three. `--relink`
touches only the package, so a live entry missing before the restow cannot stop the
restow that repairs it; `--live` runs the home check alone, after restowing.
`make relink` restows every selected suite package and verifies ~ even after a
Stow conflict, printing Stow's own diagnostic, then fails if any step did; `make
update` still shows the pointer diff before passing that failure on.

`make check` also verifies `claude/.claude/settings.json` exists and carries every
deny rule and hook from the suite's example, and warns when `core.hooksPath` is unset.
`make hooks` points both repos at their tracked `.githooks/`; `make install` does it
for you. The dotfiles hook runs `make check` on commits touching a suite package or
the submodule pointer; the suite's own hook runs its validator. Both need `uv`, the
validator's one prerequisite.

`make status` shows which packages are stowed; `make install` checks out the
submodule, seeds settings, wires hooks, and stows them; `make update` pulls the
latest suite revision.

**Not every package belongs on every machine.** `make` stows all of them unless a
`packages.local` file names the subset this machine wants — one name per line,
gitignored, since it describes the box rather than the repo. A machine with no such
file gets everything, which is the right default for a fresh Linux box. Prefer that
file over detecting the OS: what makes a package inapplicable is usually a real
config already sitting at its target, not the platform.

## Conventions

- Commits use Conventional Commits, scoped by package name (e.g. `docs(readme): ...`,
  `feat(claude): ...`, `chore(tmux): ...`). Repo-root files like this one and `README.md`
  use a descriptive scope such as `readme`, not a package scope.
- A submodule pointer bump uses the scope `agent-suite`.
- Never read or commit secret-bearing files (`.env`, keys, credentials, `~/.zsh_secrets`).
  `zsh/.zsh_secrets.example` holds placeholders only.
- Keep `README.md` in sync when adding, removing, or renaming a package.
