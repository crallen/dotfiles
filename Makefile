# dotfiles — GNU Stow packages plus the agent suite, installed at the revision
# agent-suite.lock pins.
#
# The suite is not stowed. Every harness operation delegates to
# scripts/bootstrap-agent-suite.py, which validates the pin and runs the
# installed launcher (~/.local/bin/agent-suite), or on a fresh machine the
# pinned installer itself. Make selects harnesses and stows everything else.

# The checkout this Makefile belongs to, wherever make runs from.
ROOT      := $(patsubst %/,%,$(dir $(realpath $(lastword $(MAKEFILE_LIST)))))
SUBMAKE   := $(MAKE) --no-print-directory -C "$(ROOT)"

# Every package in the repo. A machine that wants only some of them writes those
# names into packages.local (gitignored, one line or one per line); machines with
# no such file get everything. Override for a single run with `make PACKAGES=...`.
ALL       := antigravity claude codex ghostty neovim starship t3code tmux zsh
PACKAGES  ?= $(shell cat "$(ROOT)/packages.local" 2>/dev/null || echo $(ALL))

# Recipes put package names into the shell, so every word must be one of ALL.
UNKNOWN_PACKAGES := $(filter-out $(ALL),$(PACKAGES))
ifneq ($(strip $(UNKNOWN_PACKAGES)),)
$(error unknown package name(s) in PACKAGES or packages.local: $(UNKNOWN_PACKAGES) (known: $(ALL)))
endif

# The three harness names stay selectors: the selected ones reach the suite
# installer as --harness arguments. codex and antigravity are names only, with
# no package directory. claude still stows personal content (output styles), and
# its .stow-local-ignore keeps the entries the installer owns out of Stow's hands.
# t3code is not a stow package either: selecting it installs T3 Code's own
# background service (see t3-service).
HARNESSES    := $(filter antigravity claude codex,$(PACKAGES))
HARNESS_ARGS := $(addprefix --harness ,$(HARNESSES))
STOW_PKGS    := $(filter-out antigravity codex t3code,$(PACKAGES))

# The directory each harness root must be before anything stows, relative to ~,
# so Stow never folds one into the repo.
ROOT_claude      := .claude
ROOT_codex       := .codex
ROOT_antigravity := .gemini/config

# Stow never folds claude: a restow that empties ~/.claude would otherwise
# remove the directory and replace it with a link into this repo, and Claude
# writes its runtime files wherever ~/.claude leads.
STOW_FLAGS_claude := --no-folding

# PYTHON and REV reach recipes through the environment, quoted, never as
# shell text. -I: the bootstrap needs nothing from PYTHON* variables, the user
# site directory or its own directory on sys.path.
PYTHON    ?= python3
export PYTHON REV
LOCK      := agent-suite.lock
SUITE      = "$$PYTHON" -I "$(ROOT)/scripts/bootstrap-agent-suite.py" --dotfiles-root "$(ROOT)" --lock-file "$(ROOT)/$(LOCK)"
# DRY_RUN=1 previews install, update, rollback, repair and relink; REV=<sha>
# names the retained version rollback returns to. DRY_RUN only selects a fixed
# flag; its value never reaches the shell.
DRY_ARG   := $(if $(DRY_RUN),--dry-run)
STOW_N    := $(if $(DRY_RUN),-n)

# ~/.zsh_secrets holds credentials, so it lives only in ~ and never in the repo.
# Install seeds it from the commented example under umask 077, giving mode 600 —
# .zshrc refuses to source it any wider — and never touches one already there.
SECRETS      := $(HOME)/.zsh_secrets
SECRETS_SEED := $(ROOT)/zsh/.zsh_secrets.example

.DEFAULT_GOAL := help
.PHONY: help install check status update rollback repair relink seed-secrets harness-roots stow t3-service hooks lock-diff

help: ## Show this help
	@grep -hE '^[a-z0-9-]+:.*?## ' $(MAKEFILE_LIST) \
	  | awk -F':.*?## ' '{printf "  \033[36m%-13s\033[0m %s\n", $$1, $$2}'
	@echo
	@echo "  PACKAGES=\"claude zsh\"  select packages for one run (else packages.local, else all)"
	@echo "  DRY_RUN=1             preview install, update, rollback, repair or relink: the suite runs with"
	@echo "                        --dry-run and changes no harness (it may still store the pinned version"
	@echo "                        under ~/.local/share/agent-suite), Stow runs with -n, and secrets, hooks,"
	@echo "                        harness roots and the T3 Code service are left alone"
	@echo "  REV=<sha>             the retained version 'make rollback' returns to (a full commit ID)"

# The suite step runs before Stow and the service. When it fails, including a
# migration it refuses and leaves for you to finish by hand, nothing is stowed
# and the service is left alone, so Stow never claims what the installer owns.
install: ## Seed secrets, wire hooks, install the selected harnesses from the pin, then stow the rest and install the T3 Code service
ifeq ($(DRY_RUN),)
	@$(SUBMAKE) seed-secrets
	@$(SUBMAKE) hooks
	@$(SUBMAKE) harness-roots
endif
	@$(SUITE) install $(HARNESS_ARGS) -- $(DRY_ARG); status=$$?; \
	if [ $$status -ne 0 ]; then \
	  echo; echo "agent-suite install failed (exit $$status), so Stow and the T3 Code service were skipped."; \
	  echo "Fix what it reported above, then run 'make install' again."; \
	  exit $$status; \
	fi
	@$(SUBMAKE) stow
ifeq ($(DRY_RUN),)
	@$(SUBMAKE) t3-service
else
	@echo "  DRY_RUN   secrets, hooks, harness roots and the T3 Code service left alone"
endif

check: ## Validate the pin and verify every selected harness against it, without repairing
	@$(SUITE) check $(HARNESS_ARGS)
	@if [ "$$(git -C "$(ROOT)" config core.hooksPath)" != ".githooks" ]; then \
	  echo "  warn  core.hooksPath is not .githooks — run 'make hooks'"; fi

status: ## Show stowed packages, the T3 Code service, and suite health and overrides
	@cd "$(ROOT)" || exit 1; for p in $(ALL); do \
	  case " $(PACKAGES) " in *" $$p "*) ;; *) printf "  %-12s %s\n" "$$p" "skipped here"; continue ;; esac; \
	  case "$$p" in antigravity|codex) printf "  %-12s %s\n" "$$p" "agent-suite, below"; continue ;; esac; \
	  if [ "$$p" = t3code ]; then \
	    s=$$("$(T3)" service status 2>/dev/null | sed -n 's/^ *Status: //p'); \
	    printf "  %-12s service %s\n" "$$p" "$${s:-unknown (no t3 launcher)}"; continue; \
	  fi; \
	  flags=""; if [ "$$p" = claude ]; then flags="$(STOW_FLAGS_claude)"; fi; \
	  out=$$(stow -n -v $$flags "$$p" 2>&1); \
	  if echo "$$out" | grep -q 'WARNING! stowing'; then s="conflict"; \
	  elif echo "$$out" | grep -q '^LINK:'; then s="not stowed"; \
	  else s="stowed"; fi; \
	  if [ "$$p" = claude ]; then s="$$s (personal content; agent-suite below)"; fi; \
	  printf "  %-12s %s\n" "$$p" "$$s"; \
	done
	@echo
	@$(SUITE) status $(HARNESS_ARGS)

# update and rollback rewrite agent-suite.lock only after the new version
# verifies, and never stage or commit it; the diff is shown to commit by hand,
# even when the operation fails.
update: ## Install the upstream default branch for every stable harness, rewrite the pin, and show it to commit
	@$(SUITE) update $(HARNESS_ARGS) -- $(DRY_ARG); status=$$?; \
	$(SUBMAKE) lock-diff; exit $$status

rollback: ## Return to the previous stable version, or REV=<sha>, rewrite the pin, and show it to commit
	@set --; if [ -n "$$REV" ]; then \
	  case "$$REV" in *[!0-9a-f]*) bad=1 ;; *) [ $${#REV} -eq 40 ] || bad=1 ;; esac; \
	  if [ -n "$$bad" ]; then echo "REV must be a full 40-character lowercase commit ID" >&2; exit 2; fi; \
	  set -- --revision "$$REV"; \
	fi; \
	$(SUITE) rollback $(HARNESS_ARGS) -- $(DRY_ARG) "$$@"; status=$$?; \
	$(SUBMAKE) lock-diff; exit $$status

lock-diff:
	@cd "$(ROOT)" || exit 1; echo; \
	if git diff --quiet -- $(LOCK); then echo "$(LOCK) unchanged."; \
	else git --no-pager diff -- $(LOCK); \
	  echo "Commit it with: git add $(LOCK) && git commit -m 'chore(agent-suite): bump the pin'"; fi

repair: ## Reconcile the selected harnesses' suite entries with their active source
	@$(SUITE) repair $(HARNESS_ARGS) -- $(DRY_ARG)

# Kept for muscle memory: repair, then restow claude's personal content. The
# restow is skipped when repair fails, and needs ~/.claude to be a real
# directory, never a folded link into this repo. DRY_RUN previews both.
relink: ## Repair the selected harnesses, then restow claude's personal content
	@$(SUBMAKE) repair
	@cd "$(ROOT)" || exit 1; case " $(STOW_PKGS) " in *" claude "*) ;; *) exit 0 ;; esac; \
	if [ -L "$(HOME)/.claude" ] || [ ! -d "$(HOME)/.claude" ]; then \
	  echo "  SKIPPED   claude — ~/.claude is not a real directory; see 'Folded harness roots' in README.md"; \
	  exit 1; \
	fi; \
	if out=$$(stow $(STOW_N) --restow $(STOW_FLAGS_claude) claude 2>&1); then \
	  echo "  $(if $(DRY_RUN),would restow,restowed ) claude"; \
	else echo "  CONFLICT  claude — inspect with 'stow -n --restow claude'"; \
	  echo "$$out" | sed 's/^/            /'; exit 1; fi

# Creates each selected harness root one component at a time, never through a
# link: a folded root (a link into this repo) is left for the installer to
# refuse with its recovery steps, rather than growing a directory in a package.
harness-roots:
	@for h in $(HARNESSES); do \
	  case $$h in claude) r="$(ROOT_claude)" ;; codex) r="$(ROOT_codex)" ;; antigravity) r="$(ROOT_antigravity)" ;; esac; \
	  p="$(HOME)"; for c in $$(echo "$$r" | tr / ' '); do \
	    p="$$p/$$c"; \
	    if [ -L "$$p" ]; then break; \
	    elif [ ! -e "$$p" ]; then mkdir "$$p" || exit 1; \
	    elif [ ! -d "$$p" ]; then break; fi; \
	  done; \
	done

# Every selected package is stowed even after a conflict, so one run reports
# everything wrong; any conflict still fails the target. DRY_RUN previews with
# stow -n; a missing ~/.claude is then the directory harness-roots would create.
stow:
	@cd "$(ROOT)" || exit 1; failed=""; for p in $(STOW_PKGS); do \
	  if [ "$$p" = claude ] && [ -n "$(STOW_N)" ] && [ ! -e "$(HOME)/.claude" ] && [ ! -L "$(HOME)/.claude" ]; then \
	    echo "  would stow claude into a new ~/.claude"; continue; fi; \
	  if [ "$$p" = claude ] && { [ -L "$(HOME)/.claude" ] || [ ! -d "$(HOME)/.claude" ]; }; then \
	    echo "  SKIPPED   claude — ~/.claude is not a real directory"; failed="$$failed $$p"; continue; fi; \
	  flags=""; if [ "$$p" = claude ]; then flags="$(STOW_FLAGS_claude)"; fi; \
	  if out=$$(stow $(STOW_N) $$flags "$$p" 2>&1); then echo "  $(if $(STOW_N),would stow,stowed   ) $$p"; \
	  else echo "  CONFLICT  $$p"; echo "$$out" | sed 's/^/            /'; failed="$$failed $$p"; fi; \
	done; \
	if [ -n "$$failed" ]; then \
	  echo; echo "Not stowed:$$failed"; \
	  echo "Inspect with 'stow -n <package>', then move the file at the target aside or skip the package."; \
	  exit 1; \
	fi

seed-secrets: ## Copy the zsh secrets example to ~/.zsh_secrets (mode 600) when none exists
	@case " $(PACKAGES) " in *" zsh "*) ;; *) exit 0 ;; esac; \
	if [ -e "$(SECRETS)" ]; then exit 0; fi; \
	umask 077; cp "$(SECRETS_SEED)" "$(SECRETS)" && \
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

hooks: ## Point this repo at its tracked .githooks directory
	@git -C "$(ROOT)" config core.hooksPath .githooks && echo "  hooks     dotfiles -> .githooks"
