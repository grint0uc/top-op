# Contributing to top-op

Bug reports, example parts that break things, and pull requests are all welcome. For anything larger
than a fix, open an issue first so we can agree on the approach. The design is in
[docs/PLAN.md](docs/PLAN.md); the conventions every module relies on are in [CLAUDE.md](CLAUDE.md).

## Setup

You need [uv](https://docs.astral.sh/uv/) and, for viewer work and the extension build, Node 22.

```
git clone https://github.com/grint0uc/top-op
cd top-op
make install          # uv sync --all-groups + npm ci in web/
uv sync --extra step  # optional: STEP import, needed for the STEP tests
make dev              # API with reload on :8000 + Vite dev server for the viewer
```

The end-to-end tests need a Playwright Chromium: `cd web && npx playwright install chromium` once.

## Tests and lint

```
make test-fast   # uv run pytest -q -m "not slow"   (the usual loop)
make test        # everything, including tests marked slow (> 10 s)
make lint        # ruff check, ruff format --check, web typecheck
make check       # lint + test-fast: run this before every commit
make e2e         # Playwright: standalone viewer + real server on :8765, MCP Apps bridge in a fake host
make mcpb        # Claude Desktop extension: validate, pack, smoke-test (needs Node for npx)
make plugin      # validate the Claude Code plugin and marketplace (needs the claude CLI)
```

CI runs `make lint`, the fast tests, a check that the committed viewer build matches a fresh build,
and Playwright. `extension.yml` validates the plugin and builds and smoke-tests the `.mcpb` on Linux,
macOS and Windows when `topop/`, `packaging/`, `plugin/` or the lock file change. The slow and perf
tests run weekly.

Rules of thumb:

- **Tests are the spec.** A new function or behavior comes with a test. Mark tests that take more
  than about 10 s with `@pytest.mark.slow`.
- Python 3.12+, type hints, ruff with line length 100. Comment only where the logic is not obvious.
- TypeScript is strict; no `any` without a comment saying why. Please ask before adding a UI or chart
  library.
- The built viewer (`topop/server/viewer/index.html`, plus the redirect in `topop/server/static/`) is
  committed so that every install ships it. If you change anything in `web/`, run `make build` and
  commit the result, or CI's static check fails.

## How the code is split

- `topop/core/` is pure numerics (numpy/scipy). It must not import from `topop/server/` or any web
  library. Its contract is `topop/core/problem.py`.
- `topop/server/` is the FastAPI app. Its contract is `topop/server/schemas.py`, which generates the
  OpenAPI schema and from it `web/src/api/types.gen.ts` (`make types`).
- `topop/mcp_server.py` is the product's main interface: every capability is an MCP tool, and the
  numbered entities (`topop/entities.py`) are how the user and the AI refer to things. Scripted use
  goes through `topop run` and `topop describe`.
- `web/` is the viewer only: TypeScript, three.js and the MCP Apps SDK, built into one
  self-contained HTML file. It shows and selects; it never sets up or runs a study itself. It talks
  to the host bridge (`tools/call`) inside a chat and to the REST API when standalone.

## Changing a contract

`problem.py` and `schemas.py` are shared by every part of the code base, and much of top-op was built
by several people (and AI agents) working in parallel on separate files. The convention that keeps
that working: **change only the files your task is about**, and treat the two contract files as
owned by the maintainer. If a contract is wrong or missing something, say so in the issue or PR
description and propose the change on its own (contract change, `make types`, docs) rather than
folding it into a feature. The grid ordering, DOF numbering, transform layout and wire formats in
`CLAUDE.md` are hard conventions; code that disagrees with them is a bug.

## Commits and pull requests

- Keep commits focused. The subject line says what changed in plain words, capitalized, no trailing
  period, optionally with an area prefix: `Solver: Lanczos bound for the Chebyshev smoother`,
  `CI: cross-machine tolerance for the history regression`. Add a body when the why is not obvious.
- Add a line under "Unreleased" in [CHANGELOG.md](CHANGELOG.md) for user-visible changes.
- Fill in the PR template; make sure `make check` passes.

## Releases (maintainer)

1. **Version and date.** In `topop/__init__.py`, bump `__version__` and set `RELEASE_DATE` to the
   release day (`YYYY-MM-DD`). Perpetual licence keys are checked against `RELEASE_DATE`, so it must be
   the real date of the release, not of the last commit, and equal to the date of the version's
   CHANGELOG heading (step 4; `release.yml` checks this). Keep `web/package.json`'s version in step.
   Between releases `__version__` is a development version (`0.4.0.dev0`, npm `0.4.0-dev.0`).
2. **Plugin.** Set `version` in `plugin/.claude-plugin/plugin.json` to the semver form of the package
   version (`0.4.0`; `0.4.0.dev0` becomes `0.4.0-dev.0`). `make mcpb` and `extension.yml` fail when
   they differ, and the plugin version is what makes Claude Code offer users the update. Pin
   `plugin/.mcp.json` to the tag (`git+https://github.com/grint0uc/top-op@vX.Y.Z`); `release.yml`
   warns when it does not. Plugin users run whatever ref that file names, so between the commit
   reaching `main` and the tag push, plugin installs fail to start the server: push the tag right
   away.
3. **Licence public key.** Check that `PUBLIC_KEYS` in `topop/licensing.py` holds the current public
   key (and any older ones still in use). With an empty list, no customer key verifies. See
   [docs/LICENSING_OPS.md](docs/LICENSING_OPS.md).
4. **Changelog.** Rename the "Unreleased" section of `CHANGELOG.md` to `## [x.y.z] - YYYY-MM-DD` and
   add a fresh empty "Unreleased" section above it. The release notes are taken from this section.
5. **Checks.** `make check`, `make e2e`, `make static-check` if `web/` changed, `make mcpb` and
   `make plugin`. Before the first release with the extension, and after changes in `packaging/`,
   run **Actions > Claude extension > Run workflow** and install the `top-op-mcpb` artifact in Claude
   Desktop on macOS or Windows to check that it starts.
6. **Tag.** Commit, then `git tag vX.Y.Z && git push origin vX.Y.Z` (or **Actions > Release > Run
   workflow** with the tag and branch).

The release workflow (`.github/workflows/release.yml`) checks that the tag matches `__version__`,
that `RELEASE_DATE` matches the CHANGELOG date and that `PUBLIC_KEYS` is not empty, warns if the
plugin does not pin the tag, builds the wheel and sdist, checks that the wheel ships the built
frontend, and publishes the GitHub release with the changelog section as its notes. In parallel it
calls `extension.yml`, which builds the `.mcpb` and smoke-tests it on Linux, macOS and Windows, and
attaches `top-op-<version>.mcpb` to the same release. A failed extension build does not hold back
the wheel and sdist; re-run the extension jobs and the bundle attaches to the existing release.

The Claude Code plugin needs no upload: Claude Code reads the marketplace
(`.claude-plugin/marketplace.json`) and the plugin from the repository's default branch.

The `.mcpb` is not signed. Signing needs a code-signing certificate and
`npx @anthropic-ai/mcpb sign`; nothing in CI does it yet. Never commit certificates or passwords
(`.gitignore` covers `*.pem`, `*.p12`, `*.pfx`); the licence signing key (`license_tool.py keygen`)
is never a CI secret at all. Details on the bundle and the plugin: [packaging/README.md](packaging/README.md).

By contributing you agree that your contributions are licensed under the
[PolyForm Noncommercial License 1.0.0](LICENSE), and you grant Luka Virk a perpetual, worldwide,
non-exclusive, royalty-free, irrevocable license to use, modify, sublicense and relicense them under
any terms, including commercial ones.
