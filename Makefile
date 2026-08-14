# Thin wrapper over dev.py so `make` and Windows share one source of truth.
#   make l0
#   make l0 ARGS="-k distinct -vv"
#   make l3 ENV=test
.DEFAULT_GOAL := help
PY  ?= python
ENV ?= dev
SHELL := /bin/bash

.PHONY: help
help:
	@$(PY) dev.py --list

.PHONY: $(MAKECMDGOALS)
%:
	@$(PY) dev.py $@ --env $(ENV) $(if $(ARGS),-- $(ARGS),)
