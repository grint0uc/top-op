# top-op — conventions

3D topology optimization tool, driven by an AI agent over MCP. Python core (numpy/scipy) + MCP server + FastAPI server + a thin single-file Three.js viewer (TS/Vite, opened in the browser) that is only a pointing channel between user and agent (numbered entities, no editing UI).
Full design: `docs/PLAN.md`. Read it before touching anything non-trivial.

## Layout
- `topop/core/` — pure numerics. **No imports from `topop.server` or any web lib.** Contract: `topop/core/problem.py`.
- `topop/server/` — FastAPI. Contract: `topop/server/schemas.py` (pydantic → OpenAPI → `web/src/api/types.gen.ts`; entity routes are plain dicts, not in the schema).
- `topop/agent.py` (Session, shared by CLI/MCP), `topop/mcp_server.py` (tools + INSTRUCTIONS), `topop/entities.py` (S/B/L/F/R model + label resolver), `topop/core/regions.py` (result → R# members/nodes via skeleton).
- `web/` — viewer source only (vanilla TS + three.js + `@modelcontextprotocol/ext-apps`, no React). Builds to the single self-contained `topop/server/viewer/index.html` (no network fetches: MCP Apps default CSP).
- `plugin/` + `.claude-plugin/marketplace.json` — Claude Code plugin + skill. `packaging/mcpb/` — Claude Desktop extension (.mcpb, `uv` server type).
- `tests/` — pytest. `web/e2e/` — Playwright.
- `examples/` — generated STLs (`examples/make_examples.py`), committed.

## Hard conventions (every module must agree)
- Element grid shape `(nx, ny, nz)`, arrays indexed `[ix, iy, iz]`, flat ids are **C-order** (`np.ravel_multi_index`).
- Node grid `(nx+1, ny+1, nz+1)`, same C-order flat ids. Node `(ix,iy,iz)` sits at `origin + h*(ix,iy,iz)`.
- Load/Support node ids are **full-grid** node ids. `fem.py` compresses to active nodes internally.
- DOF id = `3*node + axis` (axis 0,1,2 = x,y,z).
- Hex8 local node order (natural coords): `(-,-,-) (+,-,-) (+,+,-) (-,+,-) (-,-,+) (+,-,+) (+,+,+) (-,+,+)` — see `Grid.element_nodes()`.
- `active[ix,iy,iz]` bool: element exists. `passive` int8: 0 free, 1 forced solid, -1 forced void. Passive elements are assembled but excluded from the volume constraint and never updated.
- Transforms over the wire: 16 floats, **column-major** (three.js `Matrix4.toArray()`); server: `np.asarray(t).reshape(4,4).T` gives the row-major matrix.
- Primitives: box = unit cube centered at origin scaled by `size`; sphere radius `size[0]`; cylinder axis = local **Y**, radius `size[0]`, height `size[1]` (three.js `CylinderGeometry` convention). Then `transform` applied.
- Density frames over WebSocket (binary): `u32 it, u32 nx, u32 ny, u32 nz, u8[nx*ny*nz]` little-endian, C-order, value = round(rho*255). Inactive elements = 0. No in-repo consumer; the viewer polls `run_progress` / `GET /api/runs/{id}/progress` (same u8 block, base64).
- Entity labels: `S<n>` = facet id n-1 at the default 5° (always for STEP), `B#` bodies (B1 design, then ref models/zones), `L#` loads, `F#` supports, `R#` result regions of a finished run (members first by length, then nodes). Labels are 1-based and stable while the project doesn't change; `target="S3,S5"` is accepted wherever a selection is.
- Viewer: browser-only. `show_model` serves the viewer from the MCP process (uvicorn daemon thread on 127.0.0.1:`TOPOP_PORT`, default 8000, unless something already answers there) and opens `/viewer?project=…[&run=…]` in the user's browser once per project (`TOPOP_NO_BROWSER=1` disables). Clicks persist to `<TOPOP_DATA_DIR>/selections/<project_id>.json`; the agent reads them with `get_selection`. The MCP Apps plumbing (`ui://topop/viewer.html` resource, app-only tools `viewer_state`/`set_selection`/`run_progress`, `web/src/transport/host.ts`) is dormant: no tool links it. Tests stub `mcp_server.open_standalone` (conftest).
- Selections (`schemas.Selection`): `faces` (raw triangle ids; no in-repo producer now), `facets` (coplanar groups from `/facets`), `normal` (direction + angle), `plane` (grid nodes near a plane), `box|sphere|cylinder`. All resolve server-side to full-grid node ids in `core/selection.py`. Agents (Claude) use the non-`faces` kinds.
- Agent interface: `topop run case.json` (case = `ProjectIn` JSON with `path` instead of `mesh_id`), `topop describe mesh.stl` (facet table), `topop mcp` (MCP server over the same API). The MCP server is the primary product surface; anything the viewer can do must also be reachable by tools.
- v0.2 params (`RunParams`/`ParamsSpec`): `optimizer` oc|mma, `symmetry` planes (densities mirrored each iteration), `stress_limit`+`stress_pnorm` (p-norm von Mises constraint, forces mma; p continues 8 → `stress_pnorm`, default 64; see docs/STRESS.md), `overhang` build direction (Langelaar AM filter, 45°). `Result.stress` / `IterationInfo.stress_max` carry von Mises. Facets carry `kind` plane|cylinder|other (+axis/radius) and `brep_face` for STEP input.
- Units: none enforced. Whatever the mesh is in. Compliance reported in those units.

## Commands
- `uv sync` — install. `uv run pytest -q` — core+server tests. `uv run pytest -q -m "not slow"` in CI loops.
- `cd web && npm ci && npm run build` (= `make build`) — viewer into `topop/server/viewer/index.html` + `topop/server/static/index.html` redirect (both committed; rebuild and commit whenever `web/` changes; `make static-check` verifies). `npm run dev` — Vite with proxy to :8000.
- `make mcpb` — build the Claude Desktop extension into `dist/mcpb/`. `make plugin` — validate the Claude Code plugin + marketplace (needs `claude`).
- `uv run topop serve` — standalone viewer at `/viewer` + API on :8000. `uv run topop run case.json` — headless.
- `make test`, `make e2e`, `make build`, `make dev`.

## Style
- Python 3.12+, type hints, `ruff` (line length 100). Comments only where logic is non-obvious. No docstring essays.
- TS strict. No `any` without a comment. No new UI/chart libraries without asking.
- Tests are the spec: a function without a test is unfinished. Mark >10 s tests `@pytest.mark.slow`.
- Agents: own only the files named in your brief. Do not edit `problem.py` / `schemas.py` / `CLAUDE.md`; if the contract is wrong, say so in your report instead.
