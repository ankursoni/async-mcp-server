# Makefile for async-mcp-server prerequisites and development tasks

.PHONY: all setup db-create migrate ingest build run start stop format test coverage test-system clean help

all: help


setup:
	@echo "Installing dependencies using uv..."
	uv sync
	@if [ ! -f .env ]; then \
		echo "Initializing .env from dotenv template..."; \
		cp dotenv .env; \
	fi
	$(MAKE) db-create

db-create:
	@echo "Configuring PostgreSQL database using script..."
	bash scripts/configure_postgres_db.sh
	$(MAKE) migrate

migrate:
	@echo "Running Alembic migrations..."
	.venv/bin/python -m dotenv run -- .venv/bin/python -m app.alembic.run



ingest:
	@echo "Loading Trade Me localities into trademe_suburb..."
	.venv/bin/python -m dotenv run -- .venv/bin/python -m pipeline.trademe.ingest_localities

# Local uv if installed; otherwise `make build` runs uv from its official image,
# since Docker is needed for the build anyway.
UV ?= $(shell command -v uv 2>/dev/null)
UV_IMAGE ?= ghcr.io/astral-sh/uv:python3.14-trixie-slim

build:
	@echo "Refreshing newrelic (unpinned) in uv.lock, then building the image..."
ifneq ($(UV),)
	$(UV) lock --upgrade-package newrelic
	$(UV) sync
else
	@echo "uv not found; running it from $(UV_IMAGE)"
	docker run --rm --user "$$(id -u):$$(id -g)" -e UV_CACHE_DIR=/tmp/uv-cache -e UV_PROJECT_ENVIRONMENT=/tmp/venv \
		-v "$(CURDIR)":/src -w /src $(UV_IMAGE) uv lock --upgrade-package newrelic
endif
	docker compose build

run:
	@echo "Starting FastMCP server in foreground..."
	.venv/bin/python -m dotenv run -- .venv/bin/python -m app.main

start:
	@echo "Starting FastMCP server in background..."
	@mkdir -p logs
	@nohup .venv/bin/python -m dotenv run -- .venv/bin/python -m app.main > logs/server.log 2>&1 & echo $$! > logs/server.pid
	@echo "Server started with PID $$(cat logs/server.pid). Logs at logs/server.log"

stop:
	@if [ -f logs/server.pid ]; then \
		echo "Stopping FastMCP server (PID: $$(cat logs/server.pid))..."; \
		kill $$(cat logs/server.pid) 2>/dev/null || true; \
		rm -f logs/server.pid; \
		echo "Server stopped."; \
	else \
		echo "logs/server.pid not found. Is the server running in background?"; \
	fi

format:
	@echo "Formatting Markdown and Python files..."
	npx prettier --write '**/*.md'
	.venv/bin/isort --float-to-top . || true
	.venv/bin/black . || true

lint:
	@echo "Linting with pylint..."
	.venv/bin/pylint app || true

test:
	@echo "Running all tests (system tests require a running server: make start)..."
	.venv/bin/python -m dotenv run -- .venv/bin/pytest

coverage:
	@echo "Running unit tests with coverage (excludes system tests)..."
	.venv/bin/python -m dotenv run -- .venv/bin/pytest -m "not system" --cov=app --cov-report=term-missing

test-system:
	@echo "Running system integration tests (requires a running server: make start)..."
	.venv/bin/python -m dotenv run -- .venv/bin/pytest -m system

clean:
	@echo "Cleaning cache files and build debris..."
	.venv/bin/pyclean . --debris

help:
	@echo "Available commands:"
	@echo "  make setup      - Install dependencies, copy .env, and configure/migrate database"
	@echo "  make db-create  - Configure database and run migrations"
	@echo "  make migrate    - Run all database migrations"
	@echo "  make ingest     - Load Trade Me localities (trademe_suburb)"
	@echo "  make all        - Show this help usage output"
	@echo "  make build      - Upgrade newrelic in uv.lock and build the Docker image"
	@echo "  make run        - Start the FastMCP server in foreground"
	@echo "  make start      - Start the FastMCP server in background"
	@echo "  make stop       - Stop the background FastMCP server"
	@echo "  make format     - Prettify markdown files and format python code"
	@echo "  make test       - Run all test suites (system tests need 'make start')"
	@echo "  make coverage   - Run unit tests with coverage (excludes system tests)"
	@echo "  make test-system- Run system integration tests (requires 'make start')"
	@echo "  make clean      - Clean python caches and debris"
