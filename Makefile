PY ?= python3
VENV ?= .venv
BIN = $(VENV)/bin

.PHONY: setup hooks test demo watch trap doctor
setup: hooks
	$(PY) -m venv $(VENV)
	$(BIN)/pip install -q -e '.[dev]'
	docker pull -q python:3.12-slim

hooks:
	git config core.hooksPath scripts/hooks

test:
	$(BIN)/python -m pytest -q

demo:
	$(BIN)/redtogreen demo --llm replay

watch:
	$(BIN)/redtogreen watch --llm replay

trap:
	$(BIN)/redtogreen trap --runs 3 --report

doctor:
	$(BIN)/redtogreen doctor
