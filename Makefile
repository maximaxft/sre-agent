SHELL := bash
PYTHON ?= py -3.11
VENV_BIN := .venv/$(if $(filter Windows_NT,$(OS)),Scripts,bin)
PY := $(VENV_BIN)/python

.PHONY: venv test

venv:
	$(PYTHON) -m venv .venv
	$(PY) -m pip install -q -e .[dev]

test:
	$(PY) -m pytest -q
