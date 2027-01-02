# dotfiles

Personal dotfiles managed with GNU Stow.

## Repo Layout

Each package directory mirrors its contents' path under `~`; `scripts/` holds the
suite bootstrap and the tests, and `docs/` the specs. The agents and skills are not
stowed or kept here: the agent-suite installer installs them at the revision
`agent-suite.lock` pins, and `scripts/bootstrap-agent-suite.py` is how Make reaches
it.

| Package | Configures |
|---|---|
| `antigravity` | No directory. Selecting it installs the suite for Antigravity (`~/.gemini/config/`) |
| `claude` | Claude Code. Selecting it installs the suite for Claude Code; Stow links only personal content such as `output-styles/` |
| `codex` | No directory. Selecting it installs the suite for Codex (`~/.codex/`) |
| `ghostty` | Ghostty terminal |
| `neovim` | Neovim, LazyVim-based |
| `starship` | Starship prompt |
| `tmux` | tmux |
| `zsh` | zsh environment and interactive shell; `.zsh_secrets.example` seeds `~/.zsh_secrets` and is not stowed |

Older revisions kept the suite as a git submodule at `agent-suite/`, with links into
it in the `antigravity`, `claude` and `codex` packages. This one tracks neither; the
installer still recognizes the links those revisions left in `~` and adopts them (see
[Moving a machine from the submodule](#moving-a-machine-from-the-submodule)).
`.gitignore` keeps a leftover `agent-suite/` checkout out of Git. The `Makefile`
drives every operation.

## Requirements

- GNU Stow, Make and Git
- Python 3.12 or newer as `python3`, for the agent-suite installer
- Antigravity (`agy`, for the `antigravity` package)
- Claude Code (for the `claude` package)
- Codex (for the `codex` package)
- Starship (for the `starship` package)
- Neovim (for the `neovim` package)
- Ghostty (for the `ghostty` package)
- For `t3code`: npx on PATH for the first install; a systemd user session (Linux)
  or launchd (macOS); the agent CLIs (`claude`, `codex`, `agy`) on the PATH of the shell
  that runs `make`
- tmux (for the `tmux` package)
- zsh (for the `zsh` package); optionally fzf, zsh-autosuggestions, and
  zsh-syntax-highlighting, which it loads when installed

## Install / Apply

```bash
git clone git@github.com:crallen/dotfiles.git
cd dotfiles && make install
```

No recursive clone is needed. `make install` seeds `~/.zsh_secrets` from its example
when absent, points Git at `.githooks`, and creates `~/.claude`, `~/.codex` and
`~/.gemini/config` as real directories for the selected harnesses. It then installs
the agent suite for those harnesses at the pinned revision, adopting what an older
Stow setup of this repo left behind, and only if that succeeds stows the remaining
packages and, when `t3code` is selected, installs T3 Code's background service. If
the suite step fails, nothing is stowed, the service is left alone, and `make`
exits non-zero. Selecting no harness skips the suite entirely.

To stow only some packages on a given machine, list them in `packages.local` (one
per line). It is gitignored — it describes the machine, not the repo — and a
machine without one gets every package. `make install PACKAGES="codex zsh starship"`
overrides it for one run. `antigravity`, `claude` and `codex` stay selectors even
though `antigravity` and `codex` have no package directory. Every name must be one of
the packages above; `make` stops on any other word.

Because `.stowrc` sets `--target=~`, this will symlink:

- `claude/.claude/output-styles/*` → `~/.claude/output-styles/*`
- `ghostty/.config/ghostty/*` → `~/.config/ghostty/*`
- `neovim/.config/nvim/*` → `~/.config/nvim/*`
- `starship/.config/starship.toml` → `~/.config/starship.toml`
- `tmux/.tmux.conf` → `~/.tmux.conf`
- `zsh/.zshenv`, `zsh/.zshrc` → `~/.zshenv`, `~/.zshrc`

### Make targets

| Target | What it does |
|---|---|
| `make install` | The sequence above. `DRY_RUN=1` previews the suite step and Stow, and leaves secrets, hooks, harness roots and the service alone |
| `make check` | Validates the pin and verifies every selected harness against it without repairing; fails on drift, including an installed stable version other than the pin |
| `make status` | Which packages are stowed, the T3 Code service, and each harness's mode, revision, health and development override |
| `make update` | Installs the suite's upstream default branch, rewrites `agent-suite.lock` once it verifies, and shows the diff to commit. `DRY_RUN=1` previews |
| `make rollback` | Returns to the previous stable version, or `REV=<sha>` for a retained one, and rewrites the pin the same way |
| `make repair` | Restores the selected harnesses' suite entries from their active source. `DRY_RUN=1` previews |
| `make relink` | `make repair`, then restows Claude's personal content. `DRY_RUN=1` previews both |
| `make hooks` | Points this repo at `.githooks` |
| `make help` | Lists these |

Every target except `install` needs the suite installed once; `check` and `status`
work offline. Neither `update` nor `rollback` stages or commits the pin. The
pre-commit hook checks a staged `agent-suite.lock` offline, its format and its
repository only, and warns without failing when it differs from the installed
version. The installer's own commands are described in the
[agent-suite README](https://github.com/crallen/agent-suite#installation); it
installs its launcher at `~/.local/bin/agent-suite`.

### Moving a machine from the submodule

A machine set up by an older revision of this repo has Stow links from `~/.claude`,
`~/.codex` and `~/.gemini/config` into the packages, and `~/.claude/settings.json`
as a link to a gitignored file in the `claude` package. Migrate it before it pulls
this revision, in the order
[Before the pull that retires the submodule](#before-the-pull-that-retires-the-submodule)
gives, while the package links still prove the links in `~`. After a plain pull
those package links are gone, so the links in `~` dangle.
`make install` adopts them anyway: the installer proves each one is a link this repo
created from its literal legacy path, replaces it with its own, and moves the
settings into a private local file, keeping a backup under
`~/.local/state/agent-suite/backups/`. The one exception is `~/.claude/skills` and
`~/.claude/agents`, below. To preview that without changing any harness,
run `python3 scripts/bootstrap-agent-suite.py install --harness claude -- --dry-run`,
with a `--harness` for each harness the machine uses. The preview still stores the
pinned version under `~/.local/share/agent-suite`. The installer refuses two
layouts, which need the steps below first.

**Folded harness roots.** If `~/.claude`, `~/.codex`, `~/.gemini` or
`~/.gemini/config` is itself a link into this repo, the harness has been writing its
runtime files, credentials included, into the package. The installer stops and names
the link. To recover:

1. Quit the harness.
2. From the dotfiles checkout, set `pkg` and `root` to the package directory and the
   link the installer named (`claude/.claude` and `~/.claude`, `antigravity/.gemini`
   and `~/.gemini`, or `antigravity/.gemini/config` and `~/.gemini/config`; Codex
   below), then run:

   ```sh
   pkg=codex/.codex root=~/.codex
   backup=$(mktemp -d ~/harness-backup.XXXXXX) &&
   cp -a "$pkg"/. "$backup"/ && chmod 700 "$backup" &&
   unlink "$root" && mkdir "$root" &&
   cp -a "$backup"/. "$root"/ &&
   git ls-files -- "$pkg" | while IFS= read -r tracked; do rm -f "$root/${tracked#"$pkg"/}"; done &&
   git clean -qfdX -- "$pkg" &&
   git clean --dry-run -dX -- "$pkg"
   ```

   This keeps a private copy of the package in `$backup`, replaces the root link with
   a real directory holding everything the harness wrote (runtime configuration,
   sessions, credentials, personal skills) minus the suite's tracked entries, which
   the installer creates, then removes the ignored files from the package so Stow
   can never link them again. It stops at the first step that fails. The last line
   prints nothing once none are left. `codex/.codex` and `antigravity/.gemini` are
   ignored whole, so that removes everything in them, personal content included;
   `$root` and `$backup` still hold it. In `claude/.claude`, where only runtime files
   are ignored, `git status -- "$pkg"` shows any personal content still there
   (`output-styles/`) to commit or move.
3. Run `make install` again, and delete `$backup` once the harness works.

**Claude skills and agents.** Before the installer, `~/.claude/skills` and
`~/.claude/agents` were links into the submodule, so anything Claude itself saved
there (`synced/`, `.trash/`, a skill you created) landed inside the `agent-suite/`
checkout. The installer counts as the suite's only what the checkout's committed
`HEAD` tracks, which it can check only while the links still resolve. Once they
dangle it cannot tell what they held, so `make install` stops, naming the residual
`agent-suite/skills` and `agent-suite/platforms/claude/agents` paths, and changes
nothing for any harness until both are moved. To relocate them:

1. Quit Claude Code.
2. From the dotfiles checkout, copy every entry the checkout does not track into a
   private directory, move the two links into it, and restore the copies into real
   directories in their place. The suite's own skills and agents stay behind; the
   installer links them.

   ```sh
   (
     set -e
     backup=$(mktemp -d ~/claude-entries.XXXXXX)
     echo "copying into $backup" >&2
     untracked=$(git -C agent-suite status --porcelain --ignored --untracked-files=normal -- skills platforms/claude/agents)
     printf '%s\n' "$untracked" | sed -n 's/^[?!][?!] //p' | while IFS= read -r path; do
       mkdir -p "$backup/$(dirname "$path")"
       cp -a "agent-suite/$path" "$backup/$path"
     done
     for entry in skills agents; do
       if [ "$entry" = skills ]; then from=skills; else from=platforms/claude/agents; fi
       mv ~/.claude/"$entry" "$backup/$entry.link"
       mkdir ~/.claude/"$entry"
       if [ -d "$backup/$from" ]; then cp -a "$backup/$from"/. ~/.claude/"$entry"/; fi
     done
     ls -A ~/.claude/skills ~/.claude/agents
   )
   ```

   The block runs in a subshell that stops at the first failing command, and prints
   the directory it copies into.
3. Check the restored files the last line lists, then run `make install` again, or
   the block that stopped, if you are migrating before the pull.

The block reads the untracked entries from the residual `agent-suite/` checkout. If
that checkout is gone, recover them from a backup instead, then move the two links
aside and create the directories by hand.

### Before the pull that retires the submodule

This revision stops tracking `agent-suite/`. On a machine still on an older one, the
pull that brings it must leave the checkout alone, any work kept only there
depends on this repo's `.git/modules`, and the migration is safest before the pull,
while the package links still prove the links in `~`. So, before pulling:

1. In `agent-suite/`, run `git status` and `git rev-parse --absolute-git-dir`, and
   look at local branches (`git branch -vv`), stashes (`git stash list`), other
   worktrees (`git worktree list`), untracked work and ignored runtime directories.
   A `.git` file pointing into `../.git/modules/agent-suite` means the checkout's
   history lives in this repo even when it looks clean.
2. Keep an independent private copy outside this repo, Stow packages and
   `~/.local/share/agent-suite`. From inside `agent-suite/`:

   ```sh
   (
     set -e
     backup=$(mktemp -d ~/agent-suite-backup.XXXXXX)
     echo "copying into $backup" >&2
     git clone --quiet --no-local . "$backup"
     git push --quiet "$backup" 'refs/heads/*:refs/heads/*' HEAD:refs/heads/preserved-head
     n=0; while git rev-parse --quiet --verify "stash@{$n}" >/dev/null; do
       git push --quiet "$backup" "stash@{$n}:refs/heads/preserved-stash-$n"; n=$((n + 1)); done
     git -C "$backup" checkout --quiet --detach preserved-head
     git diff --cached --binary > "$backup/.git/preserved-staged.patch"
     { git diff -z --name-only --diff-filter=d HEAD; git ls-files -z --others; } |
       tar --null -T - -cf - | tar -xf - -C "$backup"
     diff -rq --exclude=.git . "$backup"
     missing=0
     for ref in $(git for-each-ref --format='%(refname:short)' refs/heads); do
       [ "$(git rev-parse "$ref")" = "$(git -C "$backup" rev-parse "$ref")" ] || { echo "MISSING $ref"; missing=1; }; done
     [ "$missing" = 0 ]
   )
   ```

   The copy goes into a new private directory whose name the block prints. The
   clone shares no objects with this repo. It receives every local branch, the
   checked-out commit as `preserved-head` (a detached one included), each stash as
   `preserved-stash-<n>`, the staged changes as `.git/preserved-staged.patch`, and
   the untracked, ignored, staged and unstaged files, which stay out of its
   history. The block runs in a subshell that stops at the first failing command.
   `diff` and the last loop print nothing when the copy is complete; if the block
   fails or prints anything, or another worktree holds work, stop and preserve it by
   hand. Point any development override at the copy
   (`agent-suite dev enable <harness> --source <the printed directory>`).
3. From the dotfiles checkout, migrate, then pull with recursion off. Each block
   below stops at its first failing step, before it pulls; fix what it reports and
   run the same block again. The preferred order installs at the transitional
   revision, the last one that tracks both the submodule and `agent-suite.lock`,
   where the package links still prove every link in `~`, and only then pulls:

   ```sh
   git fetch --quiet --no-recurse-submodules origin main &&
   retired=$(git log -1 --format=%H FETCH_HEAD -- .gitmodules) &&
   git cat-file -e "$retired^:agent-suite.lock" &&
   git -c submodule.recurse=false checkout --quiet --detach "$retired^" &&
   make install &&
   git -c submodule.recurse=false checkout --quiet main &&
   git -c submodule.recurse=false pull --quiet --no-recurse-submodules --ff-only origin main &&
   make install
   ```

   `git cat-file` fails when `main` holds no such revision, for instance when both
   were squashed into one commit. Then run `main`'s installer from the legacy
   checkout instead, while its links still resolve, and pull only once it succeeds,
   with a `--harness` for each harness the machine uses:

   ```sh
   forward=$(mktemp -d) &&
   git fetch --quiet --no-recurse-submodules origin main &&
   git show FETCH_HEAD:scripts/bootstrap-agent-suite.py > "$forward/bootstrap-agent-suite.py" &&
   git show FETCH_HEAD:agent-suite.lock > "$forward/agent-suite.lock" &&
   test -s "$forward/bootstrap-agent-suite.py" && test -s "$forward/agent-suite.lock" &&
   python3 -I "$forward/bootstrap-agent-suite.py" install --harness claude --harness codex --harness antigravity \
     --dotfiles-root "$PWD" --lock-file "$forward/agent-suite.lock" &&
   git -c submodule.recurse=false checkout --quiet main &&
   git -c submodule.recurse=false pull --quiet --no-recurse-submodules --ff-only origin main &&
   rm -rf "$forward" &&
   make install
   ```

   If either block stops naming `~/.claude/skills` or `~/.claude/agents`, move
   them as [Claude skills and agents](#moving-a-machine-from-the-submodule)
   describes (its block works here too), then run the same block again.
4. Leave whatever remains in `agent-suite/` and `.git/modules/agent-suite` alone.
   `.gitignore` keeps the checkout out of Git. Check it against your copy and
   remove it yourself only when you are sure; `make install` no longer needs it
   once the Claude links above are moved.

For further work on the suite, clone it on its own
(`git clone https://github.com/crallen/agent-suite.git`) or use the copy, and follow
its README; `agent-suite dev enable` points a harness at that clone.

### Returning to the legacy Stow layout

To go back to the submodule and Stow links of revision `b171aa2` after `make
install` migrated a machine, first quit Claude Code, so it cannot rewrite its
settings while they move. Then restore the Claude settings into the package,
keeping any edits made since the migration. From the dotfiles checkout, copy the
live file:

```sh
cp -p ~/.claude/settings.json claude/.claude/settings.json &&
cmp ~/.claude/settings.json claude/.claude/settings.json
```

or, when the live file is gone, the newest backup the installer kept:

```sh
backup=$(ls -t "${XDG_STATE_HOME:-$HOME/.local/state}"/agent-suite/backups/*/settings.json | head -n 1) &&
test -n "$backup" &&
cp -p "$backup" claude/.claude/settings.json &&
cmp "$backup" claude/.claude/settings.json
```

If neither exists, or `cmp` reports a difference, stop: there is nothing verified
to restore. Otherwise remove the suite's links, with a `--harness` for each harness
the machine uses, link the settings back to the package and check it, then check
out the legacy revision with recursion off and let its Makefile restow:

```sh
~/.local/bin/agent-suite uninstall --harness claude --harness codex --harness antigravity &&
rm -f ~/.claude/settings.json &&
ln -s ../dotfiles/claude/.claude/settings.json ~/.claude/settings.json &&
cmp ~/.claude/settings.json claude/.claude/settings.json &&
git -c submodule.recurse=false checkout --quiet --detach b171aa2 &&
make install && make relink
```

The relative link assumes the checkout is `~/dotfiles`; adjust it otherwise, since
Stow ignores absolute links. Each block stops at its first failing step; run the
next only when the one before it succeeded. The installed launcher and versions
stay in `~/.local` unused; the installer's README describes removing them.

To migrate again, run the second block of step 3 in
[Before the pull that retires the submodule](#before-the-pull-that-retires-the-submodule):
`main`'s installer adopts the legacy links while the legacy revision still holds the
package links that prove them, and only then does the block switch back to `main`.

## What lives here

### `antigravity`

Selecting `antigravity` installs the suite into `~/.gemini/config/`: `AGENTS.md`,
`skills`, and the `hooks.json` and `hooks/` guards mirroring Claude's secret-file deny
list and Markdown file-tree check. There is no package directory. Runtime files
(`config.json`, `mcp_config.json`, `antigravity-cli/settings.json`) stay unmanaged, and
`.gitignore` keeps `antigravity/.gemini/` out of Git in case `~/.gemini` was ever
folded into it.

### `claude`

Selecting `claude` installs the suite into `~/.claude/`: `CLAUDE.md`, one link per
agent in `agents/` and per skill in `skills/`, and `settings.json` when none exists.
The installer seeds that file from the suite's example and reports required deny
rules or hooks missing from an existing one; it is machine-local and never tracked.

Stow links only personal content from the package:

- `output-styles/` — alternate response styles selectable with `/output-style`

`claude/.stow-local-ignore` keeps `settings.json`, `skills`, `agents` and `CLAUDE.md`
out of Stow's reach (it replaces Stow's default ignore list, so it repeats those
defaults too), and Make stows this package with `--no-folding` into a real
`~/.claude`, so Claude's runtime files never land in the repo.

### `codex`

Selecting `codex` installs the suite into `~/.codex/`: its own `AGENTS.md` and one
link per shared skill in `skills/`, beside Codex's bundled `.system` skills and any of
your own. `config.toml` and the rest of Codex's runtime state stay unmanaged. There
is no package directory, and `.gitignore` keeps `codex/.codex/` out of Git in case
`~/.codex` was ever folded into it.

### `ghostty`

- terminal font/theme/transparency settings

### `neovim`

- minimal LazyVim-based Neovim bootstrap/config

### `starship`

- minimal prompt config showing directory + git info
- cloud-profile modules disabled by default (`aws`, `gcloud`, `azure`)

### `t3code`

Not a stow package. Selecting `t3code` makes `make install` run `make t3-service`,
which installs the `t3` launcher in `~/.local/bin` (via `npx t3@latest install`, only
when missing) and then T3 Code's own background service with `t3 service install`:
a systemd user unit, `t3code.service`, on Linux; a launchd agent on macOS.

The service must come from t3 itself. Only a server started by t3's launcher reports
that it can update itself, so a remote client can update it without SSH. An earlier
version of this repo ran `npx t3@latest serve` from its own `t3-serve` unit, which
the client could only offer to update manually.

**PATH.** On Linux the unit sets no PATH. At startup the server runs
`$SHELL` as a login shell and takes PATH from it, so `.zshenv` supplies node and
`~/.local/bin` (the agent CLIs). `$SHELL` there is the systemd user manager's, which
it reads from the user record when it starts. After a `chsh`, the manager keeps the
old shell until it restarts (reboot, or log out with linger off), and the server
reads the wrong profile. Check and fix it without a reboot:

```bash
systemctl --user show-environment | grep ^SHELL
systemctl --user set-environment SHELL="$(getent passwd "$USER" | cut -d: -f7)"
t3 service restart
```

**Linger.** A user service stops at logout unless linger is on; `make t3-service`
warns when it is off:

```bash
sudo loginctl enable-linger "$USER"
```

**Migrating a machine from `t3-serve`.** Quit the T3 Code desktop app on every
machine that connects to this one over SSH first. An app that set this host up over
SSH treats its server as its own: when it sees no server, it starts its own copy at
its own version within seconds, which takes the T3 home before the service can and
leaves the service waiting. Then, after pulling this change, run `make t3-service`
over SSH, not from a T3 Code terminal (it stops the server that terminal runs
under). It stops `t3-serve.service`, removes its stowed links and
`default.target.wants` entry, reloads systemd, and installs the new service. Reopen
the app once `t3 status` shows the service installed; the app then attaches to the
service's server instead of starting one.

**Operations.**

```bash
t3 status                  # service and remote access
t3 update                  # download the newest release and switch the service to it
t3 service restart
t3 service status          # unit and log file paths
```

A client connected to this machine can also update it from the app.

**Remote access.** The T3 Code app on a laptop connects over SSH. A phone or browser
needs one of these; `t3 up` walks through them:

- Tailscale: `t3 pair --tailscale` publishes the server over Tailscale Serve on the
  tailnet and pairs the device against that origin
- T3 Connect: `t3 connect login --headless` authorizes the host against your
  account, then `t3 connect link` exposes it through the T3 relay.
  `t3 connect publish` turns on push notifications, which `connect link` alone
  does not

### `tmux`

- terminal multiplexer config (`~/.tmux.conf`)

### `zsh`

The zsh config, split by which shells read it:

- `.zshenv` — read by every zsh process, scripts included, so it holds only cheap
  environment: `LANG`, `EDITOR`/`VISUAL` (nvim), `BUN_INSTALL`, and a deduplicated
  PATH that prepends `~/.local/bin` and `~/.bun/bin` when they
  exist, plus the bin directory of the newest node installed under `~/.nvm`
- `.zshrc` — interactive shells only: options, a 100k-entry shared history in
  `~/.zsh_history`, completion, emacs key bindings, `ls`/`ll`/`grep` aliases, the
  plugins, secrets, and the starship prompt (a plain `%~ %#` prompt without it)
- `.zsh_secrets.example` — the commented template `make install` copies to
  `~/.zsh_secrets`; `.stow-local-ignore` keeps it out of `~`

Plugins come from distro or Homebrew packages, not a plugin manager. zsh-autosuggestions,
zsh-syntax-highlighting, and fzf key bindings each load when their files exist and are
skipped silently when not. fzf 0.48 or newer uses `fzf --zsh`; older versions, such as
the ones some distros package, fall back to the packaged `key-bindings.zsh`.

Machine-specific config goes in `~/.zshenv.local` and `~/.zshrc.local`, sourced last by
the matching file when present. Things like `NODE_OPTIONS` or flyctl's PATH belong
there, not in the baseline. The newest nvm node is on PATH from the baseline already,
so only loading `nvm.sh`, which interactive `nvm use` needs, belongs in
`~/.zshrc.local`. Both are gitignored so they never land in the package.

**Secrets.** `make install` seeds `~/.zsh_secrets` from the example with mode 600 when
the `zsh` package is selected and the file does not exist yet. `.zshrc` sources it only
when it is a regular file you own with no group or other permission bits; otherwise it
prints a warning asking for `chmod 600` and skips it. Only interactive shells load it, so
shells with no interactive ancestor (cron, systemd, `ssh host cmd`) never see these
values. Every value it exports still reaches every child process of an interactive
shell, scripts and agent-spawned shells included. Keep high-value,
project-scoped tokens in a gitignored `.envrc` or a password manager instead.

**Completions.** `compinit` reuses its dump at `~/.cache/zsh/zcompdump` (under
`$XDG_CACHE_HOME` when set) while it is under 24 hours old. After installing new
completions, run `rm ~/.cache/zsh/zcompdump` and open a new shell, or wait up to a day
for the rebuild.

**First stow.** A machine with its own `~/.zshrc` or `~/.zshenv` makes `make install`
report a conflict for `zsh`. Move them aside and carry the machine-specific parts into
the `.local` files:

```bash
[ -e ~/.zshrc ] && mv ~/.zshrc ~/.zshrc.pre-stow
[ -e ~/.zshenv ] && mv ~/.zshenv ~/.zshenv.pre-stow
make install
```

Suggested packages:

- Arch: `pacman -S zsh zsh-autosuggestions zsh-syntax-highlighting fzf starship`
- Debian/Ubuntu: `apt install zsh zsh-autosuggestions zsh-syntax-highlighting fzf`,
  plus starship from its install script at <https://starship.rs>
- macOS: `brew install zsh-autosuggestions zsh-syntax-highlighting fzf starship`

## Acknowledgments

The agent suite's attribution lives with the suite, in
[agent-suite](https://github.com/crallen/agent-suite).

## Notes

- This repo is optimized for my own workflow, so documentation is intentionally practical rather than exhaustive.
- Editing an already-symlinked file is live — reload the affected app, nothing else.
- Adding, deleting, or renaming a file in a package needs `stow --restow <package>`
  (`make relink` for `claude`).
- Suite changes belong in [agent-suite](https://github.com/crallen/agent-suite), made
  in its own clone; a machine picks them up with `make update` once they merge, and
  `agent-suite dev enable <harness> --source <clone>` runs one harness from that
  clone meanwhile.

## License

[MIT](LICENSE)
