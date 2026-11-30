# Changelog

All notable changes to top-op. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [Semantic Versioning](https://semver.org/) (pre-1.0: minor versions may change the case-file
and API format). The release workflow uses the section of the tagged version as the release notes.
0.1.0 and 0.2.0 were not tagged releases; their links point at the last commit of each.

## [Unreleased]

### Added
- Desktop app: `topop app` (and `topop-app`) starts the engine on local port 8737 (a free port when it is busy) and opens the GUI in a
  native window (pywebview, optional `desktop` extra), or the browser when no window is available.
  PyInstaller bundles for macOS arm64 (.dmg), Windows x64 (.zip) and Linux x64 (.tar.gz) are built by a new
  `desktop.yml` workflow and attached to GitHub releases; code signing and notarisation run when the signing
  secrets exist. `make desktop` builds one locally.
- Soft licence keys: `topop license status | activate | deactivate`, checked offline (Ed25519), stored in the
  per-OS settings folder or given in `TOPOP_LICENSE_KEY`. Nothing is ever blocked; without a valid key the
  CLI prints one non-commercial notice line, the GUI shows a "Non-commercial use" badge, and every STL export
  (GUI download, strut STL, MCP, `topop run`, `topop struts`) carries the licence status in its header, as do
  the `license` fields of `run.json` / `struts.json`. Diagnostics never include the licensee or licence id. Maintainer tool `scripts/license_tool.py` (keygen, issue, verify).
- API: `GET /api/about` (version, release date, licence status, optional update check with
  `TOPOP_UPDATE_CHECK=1`), `POST` / `DELETE /api/license`, `GET /api/diagnostics`; MCP tool `about`.
- Built-in sample projects (L-bracket, cantilever, simply supported beam) shipped in the package:
  `GET /api/examples`, `POST /api/examples/{id}/project`.
- GUI: welcome window with one-click samples, Help menu (user guide, keyboard shortcuts, About), About
  dialog with licence key entry and "Copy diagnostics", status-bar licence badge, material presets (steel
  S235/S355, aluminium 6061-T6, Ti-6Al-4V, PLA, PETG, PA12), unit-system labels (no conversion),
  safety-factor helper for the stress limit, exports named after the project, an app icon and favicon.
- CLI `topop diagnostics [--json]` and `topop samples [--json]`; `topop run <sample-id>` runs a built-in
  sample. MCP tools `diagnostics`, `list_samples` and `open_sample`.
- The desktop bundles and archives carry `LICENSE`, `COMMERCIAL-LICENSE.md`, `PRICING.md` and a generated
  `THIRD_PARTY_LICENSES.txt` (licence texts of every bundled open-source package, plus the LGPL notice of
  the OCCT kernel in STEP builds).
- Docs: `docs/USER_GUIDE.md`, `docs/TROUBLESHOOTING.md`, `docs/VALIDATION.md` (with
  `tests/test_validation.py` and `scripts/validation_report.py`), `docs/LICENSING_OPS.md`.

### Changed
- License changed from MIT to PolyForm Noncommercial 1.0.0: free for non-commercial use, commercial use
  needs a separate license. v0.3.0 and earlier stay MIT.
- Added commercial plans and terms: `PRICING.md` and `COMMERCIAL-LICENSE.md` (draft).
- GUI error messages are in plain words: field names instead of raw paths, the user's own force and
  fixture names instead of zero-based indices, a "Lost connection to the top-op engine" notice with Retry;
  the original text stays behind "Details".
- GUI dialogs use native modal `<dialog>` elements (focus trapped, Escape closes, focus returns).
- `cryptography` is a new runtime dependency.
- The development version is now 0.4.0.dev0 (0.3.0 was the last MIT release).
- README: the desktop download comes first; the Python install moved under "Power users".

## [0.3.0] - 2026-11-27

First public release.

### Added
- Strut generation (`topop struts`, MCP `generate_struts`, `POST /api/runs/{id}/struts`): turns a run into an
  explicit truss of round bars with spherical joints, either a minimum-volume layout LP over a ground structure
  (HiGHS, multiple load cases) or the medial axis of the SIMP solid; unioned with keep-in bodies, clipped to the
  design and verified by FE against the SIMP result. The layout LP retries with more candidate bars when the
  capped set is infeasible.
- GUI redesigned as a CAD-style workbench: ribbon with workflow tabs (Model, Boundary Conditions, Domain,
  Optimize, Results), feature tree, property pages, status bar, light and dark themes.
- top-op lite (`lite/`): a single-page in-browser version (STL import, face selection, keep boxes, SIMP in a
  Web Worker, STL export) for trying the method without installing anything.
- Release housekeeping: MIT license, package metadata, contributing guide, issue and PR templates, tag-driven
  release workflow.

### Changed
- Stress constraint is robust at default settings: per-step constraint target with a floor, automatic
  p-continuation from 8 to `stress_pnorm` (now the final exponent, default 64), move caps while the constraint
  is active, a hard volume row, continuation gated on damping.
- Performance: symmetric assembly map (15-17 % lower peak memory), bandwidth ordering by RCM or axis sweep,
  automatic switch from multigrid to the banded solver, calibrated memory and time estimates.

### Fixed
- Validation: supports that leave rigid-body modes free and loads lost to fixed DOFs are rejected; a singular
  stiffness raises instead of returning garbage; input models reject unknown fields and NaN; face ids, angles
  and the load-case index are bounded.
- Core: facets resolved on the raw mesh (non-uniform design scale no longer permutes them), load cases
  renumbered, memory guard checked before voxelizing, inside-out meshes repaired on load, versioned NPZ and
  STEP caches, filter clipping, BLAS threads pinned inside the assembler only.
- Server, CLI and MCP: bounded WebSocket queues, store refresh across processes, upload size cap, host and
  origin checks, queued-run limit, finished runs released from memory, atomic writes; MCP exports require
  absolute paths and never overwrite silently; meaningful CLI exit codes; `describe_mesh(project_id)` reports
  world-space geometry.
- CI stability fixes in the Playwright suite and the history regression test.

## [0.2.0] - 2026-10-08

### Added
- MMA optimizer (`optimizer: "mma"`), alongside OC.
- Symmetry planes: densities mirrored every iteration.
- Von Mises stress recovery and a p-norm aggregated stress constraint (`stress_limit`, `stress_pnorm`);
  `stress_max` per iteration, stress field in the VTI and NPZ exports and `GET /api/runs/{id}/stress`.
- Langelaar 45 degree overhang filter for additive manufacturing, all six build directions.
- STEP import (optional `step` extra): B-rep faces as exact facets with their kind, cached tessellation,
  example `bracket.step`.
- Facets: planar region growing, cylinder detection for holes and fillets (`kind`, `radius`, `axis`), sphere
  detection, `facet_faces` endpoint and MCP tool.
- Trim to CAD: intersect the result with the design mesh (`--trim`, `trim=true`).
- Frontend controls for optimizer, symmetry, stress and overhang; stress colormap; exact facet highlighting;
  design-mesh transform; STEP upload.
- CLI flags `--optimizer`, `--stress-limit`, `--overhang`, `--symmetry`, `--trim`; MCP `set_params` fields and
  `result_stress_summary`.
- GitHub Actions: CI on every push and pull request (lint, fast tests, static-bundle check, Playwright) and a
  weekly slow suite.

### Fixed
- CG breakdown on warm-started solves (Lanczos bound for the Chebyshev smoother, staged fallbacks).
- Overhang base plate is the first active layer, not padding.

## [0.1.0] - 2026-10-08

### Added
- Core: scan-line voxelizer, hex8 FEM with CSR pattern assembly, density filter, Heaviside projection, OC
  optimizer, cantilever benchmark.
- Solver performance: geometric-multigrid PCG, banded Cholesky for small problems, adaptive CG tolerance,
  in-place assembly, memory and time estimates.
- Selections (faces, facets, normal, plane, box, sphere, cylinder) resolved to grid nodes; STL, VTI and NPZ
  export; headless PNG renderer.
- FastAPI server: project, mesh and run store, threaded run manager with WebSocket density streaming, exports
  and previews.
- Three.js frontend: picking, painting, primitives with a gizmo, query selections, density view, project
  import and export; Playwright specs against a mock and the real server.
- Agent interface: headless `Session`, `topop run` and `topop describe`, MCP server, example case files.

[0.3.0]: https://github.com/grint0uc/top-op/releases/tag/v0.3.0
[0.2.0]: https://github.com/grint0uc/top-op/tree/45998e7
[0.1.0]: https://github.com/grint0uc/top-op/tree/eff2cfa
