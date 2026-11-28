PY ?= python3
VENV ?= .venv
BIN = $(VENV)/bin

.PHONY: setup hooks test demo watch trap trap-pack trap-report doctor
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

# about 1.5 h in replay mode; prints results and leaves the published files alone
trap:
	$(BIN)/redtogreen trap --runs 3

# the 20 Trap Pack cases only, about 10 min
trap-pack:
	$(BIN)/redtogreen trap --runs 3 --only '[0-9]*'

# rewrites tests/trap_*/results.* and TRAPS.md; for live-model runs
trap-report:
	$(BIN)/redtogreen trap --runs 3 --report

doctor:
	$(BIN)/redtogreen doctor
