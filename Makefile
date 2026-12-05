# BondForge developer commands. Run `make help` for the list.
IMAGE ?= bondforge:local
UV    ?= uv

.DEFAULT_GOAL := help
.PHONY: help install lock-check test lint format-check typecheck check health evaluate api docker-build docker-run docker-api run bench bench-check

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

bench: ## Benchmark batch pricing (reference vs optimised) and write benchmarks/results.json
	$(UV) run --frozen python scripts/run_benchmarks.py --output benchmarks/results.json

bench-check: ## Wall-clock performance checks (machine-dependent, so not part of `check`)
	$(UV) run --frozen pytest -m performance tests/performance

health: ## Run the health check locally (no Docker)
	PYTHONPATH=src $(UV) run --frozen python -m cli.main health

evaluate: ## Evaluate the synthetic sample locally (no Docker); JSON on stdout
	PYTHONPATH=src $(UV) run --frozen python -m cli.main evaluate data/sample/evaluation.json

api: ## Serve the optional HTTP API locally on 127.0.0.1:8000 (no Docker)
	PYTHONPATH=src $(UV) run --frozen uvicorn api.main:app --host 127.0.0.1 --port 8000

docker-build: ## Build the runtime image
	docker build -t $(IMAGE) .

docker-run: ## Evaluate the bundled synthetic sample inside the image
	docker run --rm $(IMAGE)

docker-api: ## Serve the optional HTTP API from the image on localhost:8000
	docker run --rm -p 127.0.0.1:8000:8000 --entrypoint python $(IMAGE) -m uvicorn api.main:app --host 0.0.0.0 --port 8000

run: docker-build docker-run ## One command: build the image and evaluate the sample end to end
