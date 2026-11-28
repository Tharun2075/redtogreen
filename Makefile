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
	@echo "Next (redtogreen is not on your PATH; use $(BIN)/redtogreen or run: source $(BIN)/activate):"
	@echo "  $(BIN)/redtogreen replay traces/20261128T062234Z-7a88cc.jsonl --check"
	@echo "  $(BIN)/redtogreen monitor traces/20261128T062234Z-7a88cc.jsonl"
	@echo "  $(BIN)/redtogreen trap --runs 1 --llm replay"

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
