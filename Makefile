PYTHON ?= uv run python
PEXPECT_DIR ?= /tmp/pexpect-pkg

.PHONY: test lint coverage fetch-tmux build-check check-versions test-node check dev-install test-e2e test-e2e-docker bump-version demo demo-gif

test:
	$(PYTHON) -m unittest discover -s tests -t .

lint:
	$(PYTHON) -m ruff check mux15 tests

coverage:
	$(PYTHON) -m coverage run -m unittest discover -s tests -t .
	$(PYTHON) -m coverage report

fetch-tmux:
	$(PYTHON) tools/fetch_tmux.py

build-check: fetch-tmux
	set -e; \
	trap 'rm -f mux15/_build_info.json' EXIT; \
	$(PYTHON) tools/stamp_build.py $(STAMP_ARGS); \
	rm -rf build dist; \
	uv build; \
	$(PYTHON) -m twine check dist/*; \
	$(PYTHON) tools/check_dist.py dist

check-versions:
	$(PYTHON) tools/version.py check

test-node:
	npm ci
	npm test
	$(PYTHON) tools/check_npm_packages.py

check: check-versions lint coverage test-node build-check

# E2e tests must run in Docker to avoid tampering with host tmux sessions.
test-e2e: test-e2e-docker

# Docker is mandatory. If unavailable, stop; never run tests directly on host.
test-e2e-docker: fetch-tmux
	PYTHONPATH=$(PEXPECT_DIR) $(PYTHON) -m pytest tests/e2e/ -v --docker

dev-install: fetch-tmux
	uv sync
	uv tool install --editable . --force

# Render the demo video into tools/demo/out/.
demo:
	docker buildx build -f tools/demo/Dockerfile --target out --no-cache-filter render -o tools/demo/out .

# Render the README GIF.
demo-gif:
	docker buildx build -f tools/demo/Dockerfile --target out-gif --no-cache-filter render-gif -o tools/demo/out .
	cp tools/demo/out/demo.gif docs/demo.gif

bump-version:
	uv run --no-project python tools/version.py bump "$$VERSION"
