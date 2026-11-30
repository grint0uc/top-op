# Contributing to top-op

Bug reports, example parts that break things, and pull requests are all welcome. For anything larger
than a fix, open an issue first so we can agree on the approach. The design is in
[docs/PLAN.md](docs/PLAN.md); the conventions every module relies on are in [CLAUDE.md](CLAUDE.md).

## Setup

You need [uv](https://docs.astral.sh/uv/) and, for frontend work, Node 22.

```
git clone https://github.com/grint0uc/top-op
cd top-op
make install          # uv sync --all-groups + npm ci in web/
uv sync --extra step  # optional: STEP import, needed for the STEP tests
make dev              # API with reload on :8000 + Vite dev server with a proxy to it
```

The end-to-end tests need a Playwright Chromium: `cd web && npx playwright install chromium` once.

## Tests and lint

```
make test-fast   # uv run pytest -q -m "not slow"   (the usual loop)
make test        # everything, including tests marked slow (> 10 s)
make lint        # ruff check, ruff format --check, web typecheck
make check       # lint + test-fast: run this before every commit
make e2e         # Playwright: UI on the mock API, and UI + real server on :8765
```

CI runs `make lint`, the fast tests, a check that the committed frontend bundle matches a fresh build,
and both Playwright projects. The slow and perf tests run weekly.

Rules of thumb:

- **Tests are the spec.** A new function or behavior comes with a test. Mark tests that take more
  than about 10 s with `@pytest.mark.slow`.
- Python 3.12+, type hints, ruff with line length 100. Comment only where the logic is not obvious.
- TypeScript is strict; no `any` without a comment saying why. Please ask before adding a UI or chart
  library.
- The built frontend in `topop/server/static/` is committed so that `pip install` gives a working GUI.
  If you change anything in `web/`, run `make build` and commit the result, or CI's static check fails.

## How the code is split

- `topop/core/` is pure numerics (numpy/scipy). It must not import from `topop/server/` or any web
  library. Its contract is `topop/core/problem.py`.
- `topop/server/` is the FastAPI app. Its contract is `topop/server/schemas.py`, which generates the
  OpenAPI schema and from it `web/src/api/types.gen.ts` (`make types`).
- `web/` is the frontend: a plain Three.js viewport class, React only for the panels, a zustand store.
- Everything the GUI can do must also be possible from `topop run`, `topop describe` and the MCP server
  (`topop mcp`), so scripts and Claude sessions are never second-class.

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
   CHANGELOG heading (step 3; `release.yml` checks this). Keep `web/package.json`'s version in step.
   Between releases `__version__` is a development version (`0.4.0.dev0`, npm `0.4.0-dev.0`).
2. **Licence public key.** Check that `PUBLIC_KEYS` in `topop/licensing.py` holds the current public
   key (and any older ones still in use). With an empty list, no customer key verifies. See
   [docs/LICENSING_OPS.md](docs/LICENSING_OPS.md).
3. **Changelog.** Rename the "Unreleased" section of `CHANGELOG.md` to `## [x.y.z] - YYYY-MM-DD` and
   add a fresh empty "Unreleased" section above it. The release notes are taken from this section.
4. **Checks.** `make check`, `make e2e`, and `make static-check` if `web/` changed. Optionally
   `make desktop` for a local bundle and `dist/desktop/top-op/top-op --smoke` (Linux; on macOS
   `dist/desktop/top-op.app/Contents/MacOS/top-op --smoke`).
5. **Desktop dry run.** Before the first release with desktop builds, and after any change in
   `packaging/`, run **Actions > Desktop app > Run workflow** and try the macOS and Windows archives on
   real machines. The workflow also runs on pull requests that touch `packaging/`,
   `topop/desktop.py` or `pyproject.toml`.
6. **Tag.** Commit, then `git tag vX.Y.Z && git push origin vX.Y.Z` (or **Actions > Release > Run
   workflow** with the tag and branch).

The release workflow (`.github/workflows/release.yml`) checks that the tag matches `__version__`,
that `RELEASE_DATE` matches the CHANGELOG date and that `PUBLIC_KEYS` is not empty (the desktop jobs
check it too), builds the wheel and sdist, checks that the wheel ships the built frontend, and
publishes the GitHub
release with the changelog section as its notes. In parallel it calls `desktop.yml`, which builds
macOS arm64 (`.dmg`), Windows x64 (`.zip`) and Linux x64 (`.tar.gz`) bundles, smoke-tests each, and
attaches them to the same release. A failed desktop build does not hold back the wheel and sdist;
re-run the desktop jobs and they attach to the existing release.

### Signing secrets

Signing runs only when these repository secrets exist (**Settings > Secrets and variables >
Actions**). Without them the bundles are built unsigned and the workflow posts an "unsigned" notice.
Only the signing steps of `desktop.yml` get the values; the install and build steps see just whether
they exist. Never commit certificates or passwords (`.gitignore` covers `*.pem`, `*.p12`, `*.pfx`); the
licence signing key (`license_tool.py keygen`) is never a CI secret at all.

| secret | what |
|---|---|
| `APPLE_DEVELOPER_ID_P12` | base64 of the "Developer ID Application" certificate with its private key (.p12) |
| `APPLE_DEVELOPER_ID_PASSWORD` | the .p12 export password |
| `APPLE_ID`, `APPLE_TEAM_ID`, `APPLE_APP_PASSWORD` | notarisation with `notarytool` (an app-specific password from appleid.apple.com) |
| `WINDOWS_CERT_PFX` | base64 of the Authenticode code-signing certificate (.pfx) |
| `WINDOWS_CERT_PASSWORD` | its password |

macOS needs an Apple Developer Program membership. Windows needs a code-signing certificate from a CA
in .pfx form; certificates that live on a hardware token or a cloud HSM (most EV certificates, Azure
Trusted Signing) need a different signing step than `packaging/sign_windows.ps1`. The scripts are
`packaging/sign_macos.sh`, `packaging/notarize_macos.sh` and `packaging/sign_windows.ps1`; details in
[packaging/README.md](packaging/README.md). Until signing is set up, the README tells users how to get
past Gatekeeper and SmartScreen on first launch.

By contributing you agree that your contributions are licensed under the
[PolyForm Noncommercial License 1.0.0](LICENSE), and you grant Luka Virk a perpetual, worldwide,
non-exclusive, royalty-free, irrevocable license to use, modify, sublicense and relicense them under
any terms, including commercial ones.
