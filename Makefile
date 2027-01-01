PY := .venv/bin/python

.DEFAULT_GOAL := help
.PHONY: local help setup lint imports test check dev-web build-lambda

help:  ## list the targets
	@sed -n 's/^\([a-z-]*\):.*## /\1\t/p' Makefile

setup:  ## create .venv and install rk with the gateway and dev extras
	test -x $(PY) || uv venv .venv
	uv pip install --python $(PY) -e '.[gateway,dev]'

lint:  ## ruff
	.venv/bin/ruff check src tests

imports:  ## import contracts (importlinter.toml)
	PYTHONPATH=src .venv/bin/lint-imports --config importlinter.toml --no-cache

test:  ## pytest: fakes only, no credentials, no money
	$(PY) -m pytest -q

check: lint imports test  ## all three

local:  ## the whole gateway on this machine with a demo, on 127.0.0.1:8765; no cloud account
	$(PY) -m rk.cli local --demo

dev-web:  ## the web page over fakes, on 127.0.0.1:8765
	$(PY) scripts/dev_web.py

build-lambda:  ## dist/lambda/rkgw.zip; uploads nothing
	$(PY) scripts/build_lambda.py
