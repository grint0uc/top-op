.PHONY: install test test-fast lint check static-check ci build dev e2e types

install:
	uv sync --all-groups
	cd web && npm ci

test:
	uv run pytest -q

test-fast:
	uv run pytest -q -m "not slow"

lint:
	uv run ruff check .
	uv run ruff format --check .
	cd web && npm run typecheck

# pre-commit gate; `lint` already ends with the web typecheck (`cd web && npm run typecheck`)
check: lint test-fast

# CI gate: the committed viewer build must be what a fresh build produces (deterministic: same sources, same bytes).
# Builds into a temp dir (TOPOP_BUILD_OUT, see web/vite.config.ts), compares both outputs, leaves the tree alone.
static-check:
	tmp=$$(mktemp -d) && trap 'rm -rf "$$tmp"' EXIT && \
	(cd web && TOPOP_BUILD_OUT="$$tmp" npx vite build --logLevel warn) && \
	{ { diff -q "$$tmp/viewer/index.html" topop/server/viewer/index.html && diff -rq "$$tmp/static" topop/server/static; } || \
	  { echo 'run `make build` and commit topop/server/viewer/index.html and topop/server/static'; exit 1; }; }

# What .github/workflows/ci.yml runs after the toolchain setup (needs `make install` and the Playwright browser, which
# `playwright install` provides in CI; never run here): lint (ruff + web typecheck), fast tests on 2 threads,
# committed-frontend check, both Playwright projects.
ci:
	$(MAKE) lint
	TOPOP_THREADS=2 $(MAKE) test-fast
	$(MAKE) static-check
	$(MAKE) e2e

# One self-contained HTML file, topop/server/viewer/index.html (the MCP App resource ui://topop/viewer.html and
# `topop serve`'s /viewer), plus topop/server/static/index.html (a redirect from / to /viewer). Both are committed.
build:
	cd web && npm run build

dev:
	trap 'kill 0' INT TERM; \
	uv run uvicorn topop.server.app:app --reload --host 127.0.0.1 --port 8000 & \
	(cd web && npm run dev) & \
	wait

# Playwright against `uv run topop serve` on :8765 with a fresh data dir, using the BUILT viewer (`make build` first):
# standalone page, MCP Apps bridge inside a fake host page, label unit tests. Never runs `playwright install`.
e2e:
	cd web && npx playwright test --trace off

# regenerate web/src/api/types.gen.ts from the live FastAPI schema
types:
	uv run python -m topop.server.openapi > openapi.json
	cd web && npm run types

# Claude Desktop extension bundle (server type "uv", see packaging/README.md): stage, validate and pack with the
# official mcpb CLI (npx), then start the packed server as its manifest says. Output: dist/mcpb/top-op-<version>.mcpb
.PHONY: mcpb plugin
mcpb:
	uv run python packaging/build_mcpb.py

# Claude Code plugin (plugin/) and this repo's marketplace (.claude-plugin/marketplace.json); needs the `claude` CLI
plugin:
	claude plugin validate plugin --strict --profile directory
	claude plugin validate . --strict
