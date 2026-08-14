.DEFAULT_GOAL := help
SHELL := /bin/bash
PY    := python -m
ENV   ?= dev

.PHONY: help install install-dev lint typecheck fmt self l0 l1 l2 l3 l4 l5 \
        pr-gate nightly report traceability clean

help:  ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	  | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-16s\033[0m %s\n",$$1,$$2}'

install:      ## Runtime deps only
	pip install -e .

install-dev:  ## Everything (mock + db + dev tooling)
	pip install -e ".[mock,db,dev,xml]"

lint:         ## ruff
	$(PY) ruff check src tests
	$(PY) ruff format --check src tests

fmt:          ## Auto-format
	$(PY) ruff format src tests
	$(PY) ruff check --fix src tests

typecheck:    ## mypy over the harness
	$(PY) mypy

self:         ## Harness self-tests (proves the framework)
	$(PY) pytest tests/self -q

l0:           ## L0 static guardrails (target: < 15s, no AWS, no DB)
	CAQH_QA_ENV=$(ENV) $(PY) pytest tests/l0_static -q

l1:           ## L1 unit  (P1)
	CAQH_QA_ENV=$(ENV) $(PY) pytest tests/l1_unit -q

l2:           ## L2 component, moto  (P1)
	CAQH_QA_ENV=$(ENV) $(PY) pytest tests/l2_component -q -n 4

l3:           ## L3 data / SQL  (P2)
	CAQH_QA_ENV=$(ENV) $(PY) pytest tests/l3_data -q

l4:           ## L4 integration, real Glue  (P3)
	CAQH_QA_ENV=$(ENV) $(PY) pytest tests/l4_integration -q --dist loadgroup -n 2

l5:           ## L5 end-to-end  (P4)
	CAQH_QA_ENV=$(ENV) $(PY) pytest tests/l5_e2e -q

pr-gate: lint typecheck self l0  ## PR gate (P0 scope; grows to +l1 +l2 in P1)

nightly:      ## Full regression (P3+)
	CAQH_QA_ENV=$(ENV) $(PY) pytest tests -q --alluredir=reports/allure

traceability: ## Regenerate the coverage / defect matrix
	CAQH_QA_ENV=$(ENV) $(PY) pytest tests --collect-only -q >/dev/null
	@echo "-> reports/traceability.json"

report:       ## Serve the Allure report
	allure serve reports/allure

clean:
	rm -rf reports .pytest_cache .mypy_cache .ruff_cache
	find . -type d -name __pycache__ -prune -exec rm -rf {} +