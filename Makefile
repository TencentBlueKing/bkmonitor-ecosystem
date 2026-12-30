GO ?= go
PYTHON ?= python
PIP ?= pip
SHELL := bash

.PHONY: help
help:
	@echo "Make Targets: "
	@echo "init: Download dependencies"
	@echo "render: Render the documents in the templates directory to docs"
	@echo "lint: Lint code"

.PHONY: mod
init:
	$(GO) install mvdan.cc/gofumpt@latest
	$(GO) install -v github.com/incu6us/goimports-reviser/v3@latest
	uv sync
	uv run pre-commit install




.PHONY: lint
lint:
	diff -u <(echo -n) <(gofumpt -w "./examples/go-examples")

.PHONY: render
render:
	$(PYTHON) ./tools/formatter/main.py
	@if [ -f "tools/formatter/context/inner.py" ]; then \
		$(PYTHON) ./tools/sync/inner/docs_mappings_validate.py; \
	fi
