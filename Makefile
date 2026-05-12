.PHONY: help install dev test lint fmt run cli evals evals-write docker clean

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "%-15s %s\n", $$1, $$2}'

install:  ## Install all deps via uv (incl dev extras)
	uv sync --extra dev

dev: install  ## Run the webhook server with autoreload
	uv run uvicorn app.main:app --reload --port 3000

test:  ## Run the full offline test suite
	uv run pytest tests/ evals/ -v

cov:  ## Run tests with coverage (HTML + terminal)
	uv run pytest --cov --cov-report=term-missing --cov-report=html
	@echo "open htmlcov/index.html"

lint:  ## Ruff lint
	uv run ruff check .

fmt:  ## Ruff format + auto-fix
	uv run ruff check . --fix
	uv run ruff format .

cli:  ## Run the CLI against a PR (PR=https://github.com/.../pull/N)
	@test -n "$(PR)" || (echo "usage: make cli PR=<github pr url>" && exit 1)
	uv run python -m app.cli --pr "$(PR)" $(ARGS)

evals:  ## Run live evals against all sample repos (needs OPENROUTER_API_KEY)
	uv run python -m evals.runner

evals-write:  ## Run evals and write evals/RESULTS.md
	uv run python -m evals.runner --write-results

docker:  ## Build the Docker image locally
	docker build -t code-reviewer:dev .

clean:  ## Remove caches
	rm -rf .pytest_cache .ruff_cache .mypy_cache build dist *.egg-info
	find . -type d -name __pycache__ -exec rm -rf {} +
