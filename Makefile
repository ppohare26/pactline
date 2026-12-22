# Pactline developer commands. Run `make help` for the list.
SHELL := /bin/bash
.DEFAULT_GOAL := help
UV ?= uv
COMPOSE ?= docker compose

.PHONY: help setup env up down up-full logs ps lint format typecheck test test-integration test-all experiment \
        cov cov-gate design-check security check clean data test-data bench parity \
        pipeline dagster dbt-docs demo api gate ui test-ui demo-snapshot demo-app demo-requirements

CMAPSS_DIR ?= data/landing/cmapss
DAYS ?= 3
DAGSTER_HOME ?= $(CURDIR)/dagster_home

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# ---------------------------------------------------------------- setup
setup: env ## Install Python 3.12 + dependencies and git hooks
	$(UV) sync
	$(UV) run pre-commit install
	@echo "Setup done. Next: make up && make test"

env: ## Create .env with random local secrets; adds new ones to an existing .env (never overwrites)
	@if [ -f .env ]; then echo ".env exists, leaving it alone"; else \
	  sed -e "s/^PACTLINE_PG_PASSWORD=.*/PACTLINE_PG_PASSWORD=$$(openssl rand -hex 16)/" \
	      -e "s/^PACTLINE_PG_APP_PASSWORD=.*/PACTLINE_PG_APP_PASSWORD=$$(openssl rand -hex 16)/" \
	      -e "s/^PACTLINE_PG_READONLY_PASSWORD=.*/PACTLINE_PG_READONLY_PASSWORD=$$(openssl rand -hex 16)/" \
	      -e "s/^PACTLINE_API_KEY=.*/PACTLINE_API_KEY=$$(openssl rand -hex 24)/" .env.example > .env; \
	  chmod 600 .env; echo "Created .env with random database passwords and API key"; fi
	@for v in PG_APP_PASSWORD PG_READONLY_PASSWORD API_KEY; do \
	  if ! grep -q "^PACTLINE_$$v=." .env; then \
	    sed -i.bak "/^PACTLINE_$$v=/d" .env && rm -f .env.bak; \
	    echo "PACTLINE_$$v=$$(openssl rand -hex 16)" >> .env; echo "Added PACTLINE_$$v to .env"; fi; done

# ---------------------------------------------------------------- services
up: env ## Start PostgreSQL (the only container in day-to-day dev), migrate the metadata store, check
	$(COMPOSE) up -d --wait postgres
	$(UV) run pactline db upgrade
	$(UV) run pactline doctor

down: ## Stop containers (the data volume is kept)
	$(COMPOSE) --profile full down

up-full: env ## Build the image; migrate, serve the API and smoke-test both in containers (as CI does)
	$(COMPOSE) --profile full up -d --build api
	$(COMPOSE) --profile full run --rm app

logs: ## Follow container logs
	$(COMPOSE) logs -f

ps: ## Show containers and their memory use
	$(COMPOSE) ps
	@docker stats --no-stream $$($(COMPOSE) ps -q) 2>/dev/null || true

# ---------------------------------------------------------------- quality
lint: ## Ruff lint + format check
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format: ## Auto-format and fix lint where safe
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

typecheck: ## mypy (strict)
	$(UV) run mypy

test: ## Unit + design tests (no services needed)
	$(UV) run pytest

test-integration: ## Integration tests (needs `make up`)
	$(UV) run pytest -m integration

test-ui: ## Browser journeys (T-UI-001..006) against a seeded API and UI (installs Chromium once)
	$(UV) run playwright install chromium
	$(UV) run pytest -m ui tests/ui

test-all: ## Every test, including integration
	$(UV) run pytest -m ""

cov: ## Tests with a coverage report
	$(UV) run pytest --cov --cov-report=term-missing --cov-report=xml

cov-gate: cov ## NFR-09: >= 90% on contracts + engine, >= 75% overall
	$(UV) run coverage report --include='src/pactline/contracts/*,src/pactline/engine/*' --fail-under=90 > /dev/null
	$(UV) run coverage report --fail-under=75 > /dev/null
	@echo "Coverage gate passed"

# ---------------------------------------------------------------- data and performance
data: ## Download the NASA C-MAPSS files (SHA-256 verified) into data/landing/cmapss
	$(UV) run python -m pactline.sources.cmapss $(CMAPSS_DIR)

test-data: ## Contract tests on the real C-MAPSS files (needs `make data`)
	PACTLINE_CMAPSS_DIR=$(CMAPSS_DIR) $(UV) run pytest -m data -v

parity: ## T-PAR-001: verdicts vs Data Contract CLI (isolated via uvx; needs network once)
	$(UV) run python scripts/parity_datacontract.py

bench: ## NFR-03/04 benchmark: 5M telemetry rows, DuckDB capped at 1.5 GB (needs `make data`)
	$(UV) run python benchmarks/bench_engine.py --data $(CMAPSS_DIR)

# ---------------------------------------------------------------- pipelines (Stage 4)
pipeline: ## Load DAYS simulated days (default 3) landing -> gold, then dbt build (needs `make data`)
	$(UV) run pactline pipeline run --days $(DAYS)

api: ## Serve the REST API on http://127.0.0.1:8000 (docs at /docs; needs `make up`)
	$(UV) run pactline serve

ui: ## Open the UI on http://127.0.0.1:8501 (needs the API: run `make api` in another terminal)
	$(UV) run streamlit run app/streamlit_app.py --server.address 127.0.0.1 --server.port 8501 \
	  --server.headless true --browser.gatherUsageStats false

experiment: ## RUL experiment (FR-25): clean vs enforced vs unenforced, DAYS=60 SEEDS=5 (needs `make data`)
	$(UV) run pactline experiment rul --days $(or $(EXP_DAYS),60) --seeds $(or $(SEEDS),5) \
	  --out data/experiment/rul-report.md --out-json data/experiment/rul-result.json

demo: ## The v0.1.0 demo: quarantine -> fix the contract -> replay -> gold (isolated in data/demo; needs `make data`)
	PACTLINE_CMAPSS_DIR=$(CMAPSS_DIR) ./scripts/demo.sh

demo-snapshot: ## Build the hosted demo's snapshot into dist/ (demo + two faulted days; needs `make data`)
	PACTLINE_CMAPSS_DIR=$(CMAPSS_DIR) ./scripts/demo_snapshot.sh

demo-app: ## Run the hosted demo locally on http://127.0.0.1:8502 (newest build in dist/, else the pinned download)
	PACTLINE_DEMO_SNAPSHOT=$(lastword $(sort $(wildcard dist/pactline-demo-snapshot-*.tar.gz))) $(UV) run streamlit run app/demo_app.py \
	  --server.address 127.0.0.1 --server.port 8502 --server.headless true --browser.gatherUsageStats false

demo-requirements: ## Regenerate app/requirements.txt (the hosted demo's light dependencies) from uv.lock
	./scripts/demo_requirements.sh

dagster: ## Open the Dagster UI on http://127.0.0.1:3000 (telemetry off, one warehouse writer)
	@mkdir -p $(DAGSTER_HOME)
	@printf 'telemetry:\n  enabled: false\nconcurrency:\n  pools:\n    default_limit: 1\n' > $(DAGSTER_HOME)/dagster.yaml
	DAGSTER_HOME=$(DAGSTER_HOME) $(UV) run dagster dev -h 127.0.0.1 -m pactline.pipelines.definitions

dbt-docs: ## Generate and serve the dbt docs for the gold layer on http://127.0.0.1:8081
	cd transform && PACTLINE_WAREHOUSE_PATH=$(CURDIR)/data/warehouse/pactline.duckdb $(UV) run dbt docs generate --profiles-dir . \
	  && PACTLINE_WAREHOUSE_PATH=$(CURDIR)/data/warehouse/pactline.duckdb $(UV) run dbt docs serve --profiles-dir . --host 127.0.0.1 --port 8081

design-check: ## Contracts (pactline validate) + requirement traceability
	$(UV) run pactline validate
	$(UV) run python scripts/check_traceability.py

BASE ?= origin/main
gate: ## CI breaking-change gate on your contract edits vs BASE (default origin/main); LABEL=... to approve
	$(UV) run pactline gate --base $(BASE) $(if $(LABEL),--label $(LABEL))

security: ## Secret scan, static analysis, workflow audit, dependency audit
	gitleaks git --redact --no-banner .
	$(UV) run bandit -q -c pyproject.toml -r src scripts app
	uvx zizmor@1.33.1 --offline --persona=auditor .github/workflows
	$(UV) run python scripts/audit_dependencies.py

check: lint typecheck test design-check ## Everything CI runs that needs no services

clean: ## Remove tool caches and build output (keeps .env, .venv and data/)
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov dist build
	rm -f coverage.xml .coverage
