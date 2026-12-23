.DEFAULT_GOAL := help
.PHONY: help setup all build check report showcase seed test lint format typecheck ci clean

help: ## Show this list
	@awk 'BEGIN {FS = ":.*## "} /^[a-z-]+:.*## / {printf "  %-10s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

setup: ## Install the locked dependencies
	uv sync --locked

all: ## Ingest (if logged in), build, check and write the report
	uv run playlog run

build: ## Rebuild the warehouse from seed and raw files
	uv run playlog build

check: ## Run the data-quality checks
	uv run playlog check

report: ## Write reports/local (ignored by git) from the warehouse
	uv run playlog report

showcase: ## Rebuild the committed reports/latest from the seed only
	uv run python scripts/build_showcase.py

seed: ## Re-extract data/seed from this repository's git history
	uv run python scripts/recover_from_git_history.py

test: ## Run the tests with coverage
	uv run pytest --cov

lint: ## Lint and check the formatting
	uv run ruff check .
	uv run ruff format --check .

format: ## Fix what the linter can fix and reformat
	uv run ruff check --fix .
	uv run ruff format .

typecheck: ## Check the types
	uv run mypy

ci: lint typecheck test ## Everything the CI runs

clean: ## Delete the warehouse (`make build` brings it back)
	rm -rf data/warehouse
