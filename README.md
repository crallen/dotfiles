# dotfiles

Personal dotfiles managed with GNU Stow.

## Repo Layout

Each top-level directory except `agent-suite/` is a Stow package whose contents
mirror their path under `~`.

| Package | Configures |
|---|---|
| `antigravity` | Antigravity (`~/.gemini/config/`); its `AGENTS.md` and skills link into `agent-suite/` |
| `claude` | Claude Code; its agents, skills, and commands link into `agent-suite/` |
| `codex` | Codex's `AGENTS.md` and skills, all linked into `agent-suite/` |
| `ghostty` | Ghostty terminal |
| `neovim` | Neovim, LazyVim-based |
| `opencode` | OpenCode; its agents, skills, and commands link into `agent-suite/` |
| `starship` | Starship prompt |
| `tmux` | tmux |
| `zsh` | zsh environment and interactive shell; `.zsh_secrets.example` seeds `~/.zsh_secrets` and is not stowed |

`agent-suite/` is a git submodule holding the agents, skills, and commands. The
`Makefile` drives install, check, relink, update, and status, and
`scripts/links.py` owns the manifest of links into the submodule.

## Requirements

- GNU Stow
- Antigravity (`agy`, for the `antigravity` package)
- Claude Code (for the `claude` package)
- Codex (for the `codex` package)
- Starship (for the `starship` package)
- OpenCode (for the `opencode` package)
- Neovim (for the `neovim` package)
- Ghostty (for the `ghostty` package)
- For `t3code`: npx on PATH for the first install; a systemd user session (Linux)
  or launchd (macOS); the agent CLIs (`claude`, `codex`, `agy`) on the PATH of the shell
  that runs `make`
- tmux (for the `tmux` package)
- zsh (for the `zsh` package); optionally fzf, zsh-autosuggestions, and
  zsh-syntax-highlighting, which it loads when installed

## Install / Apply

Clone with the submodule, then stow from the repo root:

```bash
git clone --recurse-submodules git@github.com:crallen/dotfiles.git
cd dotfiles && make install
```

`make install` checks out the submodule, seeds `claude/.claude/settings.json` and
`~/.zsh_secrets` from their examples when absent, and stows the packages this machine
wants, reporting any whose target already holds a real file. When `t3code` is among
them, it then installs T3 Code's background service (`make t3-service`). `make help` lists the rest;
`make check` verifies the suite symlinks and runs the suite's validator.

To stow only some packages on a given machine, list them in `packages.local` (one
per line). It is gitignored — it describes the machine, not the repo — and a
machine without one gets every package.

`agent-suite/` is a submodule, not a Stow package — it is never stowed directly. The
`antigravity`, `claude`, `codex`, and `opencode` packages symlink into it, so the suite must be checked out
before stowing or those links dangle.

Because `.stowrc` sets `--target=~`, this will symlink:

- `antigravity/.gemini/config/*` → `~/.gemini/config/*`
- `claude/.claude/*` → `~/.claude/*`
- `codex/.codex/*` → `~/.codex/*`
- `ghostty/.config/ghostty/*` → `~/.config/ghostty/*`
- `neovim/.config/nvim/*` → `~/.config/nvim/*`
- `opencode/.config/opencode/*` → `~/.config/opencode/*`
- `starship/.config/starship.toml` → `~/.config/starship.toml`
- `tmux/.tmux.conf` → `~/.tmux.conf`
- `zsh/.zshenv`, `zsh/.zshrc` → `~/.zshenv`, `~/.zshrc`

## What lives here

### `antigravity`

The Antigravity global config (`~/.gemini/config/`):

- `AGENTS.md` — Antigravity's index of the suite; the harness injects skill descriptions
  from frontmatter automatically, so the index carries how it works, workflows, and
  guidelines without duplicating the skill table
- `skills/` — symlink into [agent-suite](https://github.com/crallen/agent-suite); edit
  skills there
- `hooks.json` and `hooks/` — global `PreToolUse` guards mirroring Claude's secret-file
  deny list and Markdown file-tree check across Antigravity CLI, ACP, and App

`make install` creates `~/.gemini/config` before stowing so GNU Stow links per entry
rather than folding `~/.gemini` into the repo. Runtime files (`config.json`,
`mcp_config.json`, `antigravity-cli/settings.json`) stay unmanaged.

### `claude`

The Claude Code config (`~/.claude/`):

- `agents/`, `skills/`, `commands/`, `CLAUDE.md` — symlinks into
  [agent-suite](https://github.com/crallen/agent-suite); edit them there
- `output-styles/` — alternate response styles selectable with `/output-style`
- `settings.json` — Claude Code runtime settings. **Gitignored and machine-local**;
  `make install` seeds it from `agent-suite/platforms/claude/settings.json.example`
  when absent, so a fresh machine never stows without the secret-file deny list

### `codex`

The Codex config (`~/.codex/`):

- `AGENTS.md` — Codex's own index of the suite; it has no named agent roster and
  invokes skills as `$name`, so it gets a document shaped for that rather than a
  copy of the Claude one
- `skills/` — one symlink per shared skill, into
  [agent-suite](https://github.com/crallen/agent-suite); edit them there

Skills are linked individually rather than as a whole directory, because Codex owns
`~/.codex/skills` and keeps its bundled `.system` set there. `config.toml` is
deliberately not stowed — Codex rewrites it at runtime.

### `ghostty`

- terminal font/theme/transparency settings

### `neovim`

- minimal LazyVim-based Neovim bootstrap/config

### `opencode`

The OpenCode config (`~/.config/opencode/`):

- `agent/`, `commands/`, `skills/`, `AGENTS.md` — symlinks into
  [agent-suite](https://github.com/crallen/agent-suite); edit them there
- `themes/` — custom UI themes
- `opencode.json` — runtime config and permissions
- `tui.json` — UI preferences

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
  PATH that prepends `~/.local/bin`, `~/.bun/bin`, and `~/.opencode/bin` when they
  exist, plus the bin directory of the newest node installed under `~/.nvm`
- `.zshrc` — interactive shells only: options, a 100k-entry shared history in
  `~/.zsh_history`, completion, emacs key bindings, `ls`/`ll`/`grep` aliases, the
  plugins, secrets, and the starship prompt (a plain `%~ %#` prompt without it)
- `.zsh_secrets.example` — the commented template `make install` copies to
  `~/.zsh_secrets`; `.stow-local-ignore` keeps it out of `~`

Plugins come from distro packages, not a plugin manager. zsh-autosuggestions,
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

## Acknowledgments

The agent suite's attribution lives with the suite, in
[agent-suite](https://github.com/crallen/agent-suite).

## Notes

- This repo is optimized for my own workflow, so documentation is intentionally practical rather than exhaustive.
- Editing an already-symlinked file is live — reload the affected app, nothing else.
- Adding, deleting, or renaming a file in a package needs `stow --restow <package>`.
- Suite content is the exception: skills and commands reach `antigravity`, `claude`, and `opencode`
  through a single whole-directory link, so anything added upstream is already live.
  `codex` links each skill individually, so a newly shared one needs `make relink`.

## License

[MIT](LICENSE)
