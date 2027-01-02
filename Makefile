# dotfiles — GNU Stow packages plus the agent-suite submodule.
#
# The packages hold no suite content: every agent, skill, command, and index
# document is a symlink into agent-suite/. `make check` is the target that earns
# its keep — a skill shared to codex upstream needs a matching link here, and the
# suite's own validator cannot see this repo.

# Every package in the repo. A machine that wants only some of them writes those
# names into packages.local (gitignored, one line or one per line); machines with
# no such file get everything. Override for a single run with `make PACKAGES=...`.
# t3code is not a stow package: selecting it installs T3 Code's own background
# service (see t3-service), so STOW_PKGS leaves it out.
ALL       := antigravity claude codex ghostty neovim starship t3code tmux zsh
PACKAGES  ?= $(shell cat packages.local 2>/dev/null || echo $(ALL))
STOW_PKGS := $(filter-out t3code,$(PACKAGES))
SUITE     := agent-suite

# The packages holding links into the suite. Adding a top-level entry to one of
# these (a commands/ directory, a codex skill) needs a restow before it reaches
# ~, because stow links per entry wherever a real directory already sits at the
# target. Restowing one already stowed is a no-op, so relink covers all three.
SUITE_PKGS := antigravity claude codex

# Claude's settings.json is gitignored — it records which plugins and marketplaces
# this machine enables, and a private marketplace path does not belong in a public
# repo. Stow says nothing when it is absent, so install seeds it from the suite's
# example rather than leaving ~/.claude/settings.json (and its secret-file deny
# list) quietly missing.
SETTINGS      := claude/.claude/settings.json
SETTINGS_SEED := $(SUITE)/platforms/claude/settings.json.example

# ~/.zsh_secrets holds credentials, so it lives only in ~ and never in the repo.
# Install seeds it from the commented example under umask 077, giving mode 600 —
# .zshrc refuses to source it any wider — and never touches one already there.
SECRETS      := $(HOME)/.zsh_secrets
SECRETS_SEED := zsh/.zsh_secrets.example

.DEFAULT_GOAL := help
.PHONY: help install check suite-check seed-settings seed-secrets t3-service hooks relink update status

help: ## Show this help
	@grep -hE '^[a-z0-9-]+:.*?## ' $(MAKEFILE_LIST) \
	  | awk -F':.*?## ' '{printf "  \033[36m%-8s\033[0m %s\n", $$1, $$2}'

install: ## Check out the submodule, seed settings and secrets, wire hooks, stow every package, and install the T3 Code service
	@git submodule update --init --recursive
	@$(MAKE) --no-print-directory seed-settings
	@$(MAKE) --no-print-directory seed-secrets
	@$(MAKE) --no-print-directory hooks
	@# Keep ~/.gemini/config a real directory so stow never folds ~/.gemini into the repo.
	@case " $(STOW_PKGS) " in *" antigravity "*) mkdir -p "$(HOME)/.gemini/config" ;; esac
	@failed=""; for p in $(STOW_PKGS); do \
	  if out=$$(stow "$$p" 2>&1); then echo "  stowed    $$p"; \
	  else echo "  CONFLICT  $$p"; echo "$$out" | sed 's/^/            /'; failed="$$failed $$p"; fi; \
	done; \
	if [ -n "$$failed" ]; then \
	  echo; echo "A real file sits at the target for:$$failed"; \
	  echo "Inspect with 'stow -n <package>', then move the file aside or skip the package."; \
	  exit 1; \
	fi
	@$(MAKE) --no-print-directory t3-service

check: ## Verify every suite link and settings.json, then run the suite's own validator
	@scripts/links.py --packages "$(PACKAGES)"
	@if [ "$$(git config core.hooksPath)" != ".githooks" ]; then \
	  echo "  warn  core.hooksPath is not .githooks — run 'make hooks'"; fi
	@echo
	@$(MAKE) --no-print-directory suite-check

seed-settings: ## Copy the suite's settings example into place when none exists
	@case " $(PACKAGES) " in *" claude "*) ;; *) exit 0 ;; esac; \
	if [ -f $(SETTINGS) ]; then exit 0; fi; \
	if [ ! -f $(SETTINGS_SEED) ]; then \
	  echo "  MISSING   $(SETTINGS_SEED) — is $(SUITE) checked out?"; exit 1; \
	fi; \
	cp $(SETTINGS_SEED) $(SETTINGS); \
	echo "  seeded    $(SETTINGS) from the suite example"

seed-secrets: ## Copy the zsh secrets example to ~/.zsh_secrets (mode 600) when none exists
	@case " $(PACKAGES) " in *" zsh "*) ;; *) exit 0 ;; esac; \
	if [ -e "$(SECRETS)" ]; then exit 0; fi; \
	umask 077; cp $(SECRETS_SEED) "$(SECRETS)" && \
	echo "  seeded    $(SECRETS) from $(SECRETS_SEED)"

# T3 Code runs under its own service (`t3 service install`), not a unit from this
# repo: only a server started by t3's launcher can update itself when a client
# asks. This repo used to stow a t3-serve unit and start script; when that unit
# is still loaded, this target stops it and unlinks the leftovers. Quit any
# T3 Code desktop app connected over SSH first, or it starts its own server in
# the gap, and run this over SSH, not from a T3 Code terminal, which dies with
# t3-serve. The server takes PATH from a login run of the user manager's $SHELL
# (see README). The launcher is installed only when missing; `t3 update` moves
# launcher and service to a new release.
T3        := $(HOME)/.local/bin/t3
T3_LEGACY := $(HOME)/.config/systemd/user/t3-serve.service $(HOME)/.local/bin/t3-serve
T3_WANTS  := $(HOME)/.config/systemd/user/default.target.wants/t3-serve.service
t3-service: ## Install the t3 launcher and T3 Code's background service, retiring the old t3-serve unit
	@case " $(PACKAGES) " in *" t3code "*) ;; *) exit 0 ;; esac; \
	if [ -L "$(T3_WANTS)" ] || systemctl --user is-active --quiet t3-serve.service; then \
	  systemctl --user stop t3-serve.service || exit 1; \
	  for f in $(T3_WANTS) $(T3_LEGACY); do \
	    if [ -L "$$f" ]; then unlink "$$f"; \
	    elif [ -e "$$f" ]; then echo "  warn  $$f is a real file, left in place"; fi; \
	  done; \
	  systemctl --user daemon-reload; \
	  echo "  retired   t3-serve.service"; \
	fi; \
	if [ ! -x "$(T3)" ]; then npx --yes t3@latest install || exit 1; fi; \
	"$(T3)" service install || exit 1; \
	if command -v loginctl >/dev/null 2>&1 && \
	   [ "$$(loginctl show-user "$$(id -un)" -p Linger --value 2>/dev/null)" != "yes" ]; then \
	  echo "  warn  linger is off, so the T3 Code service stops at logout — run 'sudo loginctl enable-linger \"\$$USER\"'"; fi

hooks: ## Point both repos at their tracked .githooks directories
	@git config core.hooksPath .githooks && echo "  hooks     dotfiles -> .githooks"
	@git -C $(SUITE) config core.hooksPath .githooks && echo "  hooks     $(SUITE) -> .githooks"

suite-check:
	@if ! command -v uv >/dev/null 2>&1; then \
	  echo "uv is required to run the suite validator: https://docs.astral.sh/uv/"; exit 1; \
	fi
	@# A commit hook exports GIT_INDEX_FILE and friends for this repo; inside the
	@# submodule they name the wrong index, so drop them before the suite runs git.
	@if [ -x $(SUITE)/scripts/validate-config.py ]; then \
	  unset $$(git rev-parse --local-env-vars); \
	  cd $(SUITE) && scripts/validate-config.py -q; \
	else \
	  echo "$(SUITE) is not checked out — run 'make install'"; exit 1; \
	fi

# Every selected package is restowed and ~ is verified even after a conflict, so
# one run reports everything wrong; any stow failure still fails the target.
relink: ## Repair the suite links, restow so they reach ~, then verify ~
	@scripts/links.py --relink
	@failed=""; for p in $(SUITE_PKGS); do \
	  case " $(PACKAGES) " in *" $$p "*) ;; *) continue ;; esac; \
	  if out=$$(stow --restow "$$p" 2>&1); then echo "  restowed  $$p"; \
	  else echo "  CONFLICT  $$p — inspect with 'stow -n --restow $$p'"; \
	    echo "$$out" | sed 's/^/            /'; failed="$$failed $$p"; fi; \
	done; \
	echo; scripts/links.py --live --packages "$(PACKAGES)" || failed="$$failed live"; \
	[ -z "$$failed" ]

update: ## Pull the latest agent-suite, relink, and show the pointer to commit
	@git submodule update --remote --merge $(SUITE)
	@$(MAKE) --no-print-directory relink; status=$$?; \
	echo; \
	if git diff --quiet -- $(SUITE); then \
	  echo "agent-suite pointer unchanged."; \
	else \
	  git diff --submodule=short -- $(SUITE); \
	  echo "Commit it with: git add $(SUITE) && git commit -m 'chore($(SUITE)): bump'"; \
	fi; \
	exit $$status

status: ## Show which packages are stowed, and which this machine skips
	@for p in $(ALL); do \
	  case " $(PACKAGES) " in *" $$p "*) ;; *) printf "  %-12s %s\n" "$$p" "skipped here"; continue ;; esac; \
	  if [ "$$p" = t3code ]; then \
	    s=$$("$(T3)" service status 2>/dev/null | sed -n 's/^ *Status: //p'); \
	    printf "  %-12s service %s\n" "$$p" "$${s:-unknown (no t3 launcher)}"; continue; \
	  fi; \
	  out=$$(stow -n -v "$$p" 2>&1); \
	  if echo "$$out" | grep -q 'WARNING! stowing'; then s="conflict"; \
	  elif echo "$$out" | grep -q '^LINK:'; then s="not stowed"; \
	  else s="stowed"; fi; \
	  printf "  %-12s %s\n" "$$p" "$$s"; \
	done
