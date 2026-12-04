# BondForge developer commands. Run `make help` for the list.
IMAGE ?= bondforge:local
UV    ?= uv

.DEFAULT_GOAL := help
.PHONY: help install lock-check test lint format-check typecheck check health docker-build docker-run run

help: ## Show available commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-14s %s\n", $$1, $$2}'

install: ## Create the local environment exactly from uv.lock (dev tools included)
	$(UV) sync --frozen

lock-check: ## Fail if uv.lock is out of date with pyproject.toml
	$(UV) lock --check

test: ## Run the test suite
	$(UV) run --frozen pytest

lint: ## Lint with ruff
	$(UV) run --frozen ruff check .

format-check: ## Check formatting with ruff
	$(UV) run --frozen ruff format --check .

typecheck: ## Static type check with mypy (strict)
	$(UV) run --frozen mypy

check: lock-check lint format-check typecheck test ## Run every local quality gate

health: ## Run the health check locally (no Docker)
	PYTHONPATH=src $(UV) run --frozen python -m cli.main health

docker-build: ## Build the runtime image
	docker build -t $(IMAGE) .

docker-run: ## Run the health check inside the image
	docker run --rm $(IMAGE)

run: docker-build docker-run ## One command: build the image and run it (Phase 1: health check only)
