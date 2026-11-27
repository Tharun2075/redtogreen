PY ?= python3
VENV ?= .venv
BIN = $(VENV)/bin

.PHONY: setup hooks test
setup: hooks
	$(PY) -m venv $(VENV)
	$(BIN)/pip install -q -e '.[dev]'
	docker pull -q python:3.12-slim

hooks:
	git config core.hooksPath scripts/hooks

test:
	$(BIN)/python -m pytest -q
