# Skriptor — developer convenience targets.
.DEFAULT_GOAL := help
SHELL := /bin/bash
COMPOSE := docker compose

.PHONY: help secrets env up up-gpu down restart build logs ps config migrate \
        create-admin approve unlock reset-totp audit-ref finish-erasures retention-preview \
        retention-run erasure-export erasure-replay erasure-forget restore-probe trust-ca fmt \
        lock lock-gpu lock-ci clean

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
	  awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

secrets: ## Generate local secrets into ./secrets/
	@bash scripts/gen-secrets.sh

env: ## Create .env from .env.example if missing
	@[ -f .env ] || (cp .env.example .env && echo "created .env")

up: env secrets ## Build & start the stack (uses COMPOSE_PROFILES from .env)
	$(COMPOSE) up -d --build

up-gpu: env secrets ## Start the stack with the GPU worker profile
	COMPOSE_PROFILES=gpu,keycloak $(COMPOSE) up -d --build

down: ## Stop the stack (keeps volumes)
	$(COMPOSE) down

restart: ## Restart the stack
	$(COMPOSE) restart

build: ## Build images
	$(COMPOSE) build

logs: ## Tail logs (make logs S=api)
	$(COMPOSE) logs -f $(S)

ps: ## Show service status
	$(COMPOSE) ps

config: ## Validate & render the merged compose config
	COMPOSE_PROFILES=cpu,keycloak,observability,backup $(COMPOSE) config >/dev/null && echo "cpu profile OK"
	COMPOSE_PROFILES=gpu,keycloak $(COMPOSE) config >/dev/null && echo "gpu profile OK"

migrate: ## Run DB migrations (usually automatic via the migrate service)
	$(COMPOSE) run --rm migrate alembic upgrade head

create-admin: ## Create/promote a local admin: make create-admin EMAIL=you@example.com
	$(COMPOSE) exec api python -m app.manage create-admin --email "$(EMAIL)"

approve: ## Pilot mode: let a waiting account in: make approve EMAIL=someone@example.com
	$(COMPOSE) exec api python -m app.manage approve --email "$(EMAIL)"

unlock: ## Lift login lockout / per-IP limits: make unlock EMAIL=you@example.com | IP=203.0.113.7 | ALL=1
	$(COMPOSE) exec api python -m app.manage unlock $(if $(EMAIL),--email "$(EMAIL)") $(if $(IP),--ip "$(IP)") $(if $(ALL),--all)

reset-totp: ## Switch off a user's 2FA (lost authenticator): make reset-totp EMAIL=you@example.com
	$(COMPOSE) exec api python -m app.manage reset-totp --email "$(EMAIL)"

audit-ref: ## Audit rows about an e-mail address (stored as a reference): make audit-ref EMAIL=x@example.com
	$(COMPOSE) exec api python -m app.manage audit-ref --email "$(EMAIL)" --list

finish-erasures: ## Finish pending account erasures now (jobs ended or past the time limit)
	$(COMPOSE) exec api python -m app.manage finish-erasures

retention-preview: ## Count what a retention run would delete with the configured periods
	$(COMPOSE) exec api python -m app.manage retention preview

retention-run: ## Run retention now in the effective mode (DRY_RUN=1: count only; FORCE_ORPHANS=1: delete held-back orphans)
	$(COMPOSE) exec api python -m app.manage retention run $(if $(DRY_RUN),--dry-run) $(if $(FORCE_ORPHANS),--force-orphans)

erasure-export: ## Before a DB restore: save the erasure journal to FILE (default backups/erasure-export-<time>.jsonl)
	@mkdir -p backups
	$(COMPOSE) exec -T api python -m app.manage erasure-journal export > "$(or $(FILE),backups/erasure-export-$(shell date +%Y%m%d-%H%M%S).jsonl)"

erasure-replay: ## After a DB restore: delete again what was deleted since (FILE=export or copy; DRY_RUN=1: count only)
	$(COMPOSE) run --rm --no-deps -T maintenance python -m app.manage erasure-journal replay $(if $(FILE),--file - < "$(FILE)") $(if $(DRY_RUN),--dry-run)

erasure-forget: ## Restore that undoes a deletion: take ID=<uuid> out of the erasure journal (maintenance stopped)
	$(COMPOSE) run --rm --no-deps maintenance python -m app.manage erasure-journal forget --id "$(ID)"

# The probe's throwaway PostgreSQL runs as user postgres: its one-off container gets
# the rights to hand it a directory and switch to it (the service itself has neither).
PROBE_CAPS := --cap-add CHOWN --cap-add SETUID --cap-add SETGID

restore-probe: ## Test-restore a backup set into a scratch DB: make restore-probe KEY=/path/key.txt [TS=...]
	@[ -f "$(KEY)" ] || { echo "usage: make restore-probe KEY=<age identity file> [TS=<timestamp>]"; exit 2; }
	$(COMPOSE) run --rm --no-deps -T $(PROBE_CAPS) pg-backup restore-probe $(TS) < "$(KEY)"

trust-ca: ## (macOS) Trust Caddy's dev root CA so browsers/backend accept *.localhost
	$(COMPOSE) cp caddy:/data/caddy/pki/authorities/local/root.crt caddy/root.crt
	sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain caddy/root.crt
	@echo "Caddy dev CA trusted. Restart your browser."

fmt: ## Format/lint backend
	$(COMPOSE) run --rm api ruff check --fix app && $(COMPOSE) run --rm api ruff format app

lock: ## Re-lock backend base deps + dev tools after editing pyproject.toml (UV_ARGS=--upgrade: bump all)
	cd backend && uv pip compile pyproject.toml --universal --python-version 3.13 \
	  --generate-hashes --quiet $(UV_ARGS) -o requirements.lock
	cd backend && uv pip compile pyproject.toml --extra dev -c requirements.lock --universal \
	  --python-version 3.13 --generate-hashes --quiet $(UV_ARGS) -o requirements-dev.lock

# uv takes a pin's hashes from the existing output file when the version there is the
# same: compiled onto itself, the lock would keep the old release's hashes for a version
# edited in place. uv gets a copy with only the pins instead, under the same name in a
# temporary directory (the header and the "via" lines stay the same): every hash comes
# from PyPI, and the lock changes only where a pin or PyPI's files for a release did.
lock-gpu: ## Hash every pin of backend/requirements-gpu.lock afresh from PyPI after editing pins (then verify on the GPU)
	set -o pipefail && d="$$(mktemp -d "$${TMPDIR:-/tmp}/lock-gpu.XXXXXX")" && trap 'rm -rf "$$d"' EXIT && \
	  grep -E '^[^#[:space:]]' backend/requirements-gpu.lock | sed 's/ \\$$//' \
	    > "$$d/requirements-gpu.lock" && \
	  (cd "$$d" && uv pip compile requirements-gpu.lock --no-deps --generate-hashes \
	    --python-version 3.12 --python-platform aarch64-manylinux_2_28 --quiet \
	    -o requirements-gpu.lock) && \
	  cp "$$d/requirements-gpu.lock" backend/requirements-gpu.lock

# The CI tools in ci/ take only releases that are at least 7 days old, like
# Dependabot's cooldown (uv's --exclude-newer; the CI's locks job checks it too).
# The header names this target, not the cutoff: a run that moves no pin changes nothing.
CI_LOCK_CUTOFF = $(shell python3 -c 'import datetime as d; print((d.datetime.now(d.timezone.utc) - d.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ"))')

lock-ci: ## Re-lock the CI tools after editing ci/*.in and on Dependabot PRs (UV_ARGS=--upgrade: bump all)
	for f in ci/requirements-*.in; do \
	  uv pip compile "$$f" --universal --python-version 3.13 --generate-hashes --quiet \
	    --exclude-newer "$(CI_LOCK_CUTOFF)" --custom-compile-command "make lock-ci" \
	    $(UV_ARGS) -o "$${f%.in}.txt" || exit 1; \
	done

clean: ## Stop and remove volumes (DESTROYS DATA)
	$(COMPOSE) down -v
