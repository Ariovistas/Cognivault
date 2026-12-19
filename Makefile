# Cognivault developer shortcuts. Everything runs offline by default.
PY ?= python3
VENV ?= .venv
BIN := $(VENV)/bin
export COGNIVAULT_DATA ?= $(CURDIR)/.cognivault

.PHONY: help install demo serve test lint format eval ui docker clean

help:
	@echo "make install  - create .venv and install Cognivault with dev tools"
	@echo "make demo     - seed the demo library (3 users, 14 documents) and serve it on http://localhost:8000"
	@echo "make test     - run the test suite"
	@echo "make lint     - ruff check and format check"
	@echo "make eval     - retrieval evaluation with a Recall@10 gate (writes eval-report.md)"
	@echo "make ui       - rebuild the web app (needs Node 20+)"
	@echo "make docker   - docker compose up --build"

$(BIN)/cognivault:
	$(PY) -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip
	$(BIN)/pip install -q -e '.[dev]'

install: $(BIN)/cognivault

demo: install
	$(BIN)/cognivault demo --reset
	$(BIN)/cognivault serve

serve: install
	$(BIN)/cognivault serve

test: install
	$(BIN)/pytest -q

lint: install
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

format: install
	$(BIN)/ruff format .
	$(BIN)/ruff check --fix .

eval: install
	$(BIN)/cognivault eval --fail-under 0.9 --out eval-report.md

ui:
	cd frontend && npm ci && npm run build

docker:
	docker compose up --build

clean:
	rm -rf $(VENV) .pytest_cache .ruff_cache *.egg-info eval-report.md
