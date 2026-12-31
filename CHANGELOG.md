# Changelog

All notable changes to top-op. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [Semantic Versioning](https://semver.org/) (pre-1.0: minor versions may change the case-file
and API format). The release workflow uses the section of the tagged version as the release notes.
0.1.0 and 0.2.0 were not tagged releases; their links point at the last commit of each.

## [Unreleased]

top-op is now an AI plugin. An AI assistant does every step through the MCP server, and the user
points at numbered entities in a small viewer that opens in the browser. The CAD-style workbench
GUI of 0.3.0 is removed; a desktop app and GUI additions built after 0.3.0 never shipped and are
gone as well.

### Added
- Numbered entities shared by the user and the AI: surfaces `S#` (stable per mesh), bodies `B#`
  (design, keep-in and keep-out zones), loads `L#`, supports `F#` and result regions `R#`
  (members, plates, nodes and blobs from a skeleton of the result, with length and thickness).
  Labels take lists and ranges (`"S3, S5-S7"`).
- Browser viewer, started by `show_model` inside the MCP server (`127.0.0.1:8000`, or the next
  free port): the part with its labels, zones, load and support glyphs, the result coloured by
  region, a density view and live progress. Clicks are saved for the AI's `get_selection`. It
  follows edits the AI makes within a few seconds (no reload), and a pick follows its entity
  when labels shift (`renamed`; picks of removed entities are `stale`). Clicking a load or support
  glyph or a zone picks that entity.
- MCP tools (39 in all), among them `show_model`, `list_entities`, `describe_entity`,
  `get_selection`, `thicken_region`, `remove_entities`, `add_zone` (box / sphere / cylinder
  keep-in or keep-out zones from numbers), `list_samples` / `open_sample`, `about` and
  `diagnostics`. `add_load` / `add_support` take `target="S3,S5"`; `add_zone(target="S8",
  wall=3)` keeps material in a ring around a bolt or pin hole, so the bore stays open.
- Loads: `moment`, a remote `point` (carried by the selection like a rigid spider), and
  `distribution` `uniform` | `area` (pressure) | `bearing` (pin in a hole). Pure torques run.
- Results: per-load-case compliance and stress, checks after every run (separate bodies, floating
  keep-ins, sealed cavities, loads on void) with warnings, `export_stl(fill_cavities, drop_debris)`
  and `max_excluding_bc` in `result_stress_summary`. `voxel_stats` estimates the whole run time
  (`est_typical_s` for a run that stops on the plateau).
- Will it hold: material presets (PLA, PETG, ABS, Al6061, steel; N, mm, MPa) or a custom E and
  yield (`set_material`, `create_project(material=...)`, `topop run --material/--yield-strength`).
  Runs report the max displacement, a safety factor against yield and a one-line verdict, and
  `compliance.solid` (the part cut at density 0.5, as exported) next to `compliance.grey`.
- `set_params(min_feature=...)`: a minimum member size in mesh units; rmin follows it when the
  resolution changes.
- Warm start: MCP `run` (`warm_start`, default "auto") starts a finer or re-zoned re-run from the
  previous run's density (fewer iterations; with `min_feature` across resolutions too), and says
  so (`warm_started_from`). A set-up that already converged repeats that run's start, so it gives
  the same part. REST and `topop run` runs start cold.
- Progress notifications show the elapsed time, s/it and the time left.
- Warnings when a keep-in buries a load or support face or fills a hole, when most of the part is
  only 1-2 voxels thick, when a loaded hole is a few voxels wide, and when a stress limit is
  missed (saying whether the peak is a boundary singularity).
- Claude Code plugin with the `topology-optimization` skill (`/plugin install top-op@top-op`).
  It needs no Python, uv or git: its launcher installs top-op with its own Python, with the
  dependency versions the tests use, and updates in the background at most once a day.
- Claude Desktop extension (`.mcpb`, attached to each release) with licence key, data folder and
  viewer port settings.
- Built-in samples (L-bracket, cantilever, simply supported beam); `topop samples`,
  `topop diagnostics`.
- Soft licence keys (`topop license ...`, checked offline). Nothing is ever blocked; without a key
  exports carry a non-commercial notice.
- Docs: `docs/USER_GUIDE.md`, `docs/TROUBLESHOOTING.md`, `docs/VALIDATION.md`.

### Changed
- License changed from MIT to PolyForm Noncommercial 1.0.0: free for non-commercial use,
  commercial use needs a key (`PRICING.md`). v0.3.0 and earlier stay MIT.
- Runs also stop on an objective plateau; Heaviside projection follows a schedule fitted to
  `max_iter`.
- The memory cap of a run is half the computer's RAM (at least 2 GB) instead of a fixed 6 GB;
  `TOPOP_MEMORY_CAP_GB` overrides it.
- STEP import needs `cadquery-ocp` 7.8 or 7.9 (version 8 is not supported yet and is refused with a
  clear message). The STEP extra is about 1 GB installed.
- `cryptography` and `charset-normalizer` are new runtime dependencies (cryptography < 49 on
  Intel macOS, the last version with wheels there).
- Exports (MCP `export_stl` / `export_files`, `result_preview`, `topop run`, REST `result.stl` /
  `preview.png`) are trimmed to the CAD surface by default when the design mesh is watertight.
  The trim keeps keep-in bosses outside the design, clears keep-outs and never fills a hole of the
  design; `trim=false` / `--no-trim` gives the raw voxel surface.
- `topop run` prints what MCP `run` reports (solid and grey compliance, strength verdict, the
  stress-limit miss) and drops loose specks like the MCP export (`--no-drop-debris`).
- Faster iterations: the stress adjoint reuses the forward solve's multigrid set-up, and the
  finest level uses a constant smoother bound; the time estimate per extra load case is refitted.

### Fixed
- ASCII STLs with non-UTF-8 bytes (an accented part name) load; corrupt files say how to fix them.
- 3MF files that would unpack to more than the run memory cap / 40 (`TOPOP_MAX_UNPACKED_MB`
  overrides it), or are compressed more than 200:1, are refused before they fill the memory.
- The viewer reuses a server on its port only if it is the same top-op version with the same data
  folder; otherwise it moves to the next free port instead of failing or opening another program.
- `rmin` at or below 1 (no filter) or above 50 voxels, and absurd or non-finite load numbers, are
  refused with a message that names the field; a case file that still carries such an rmin gets
  one warning. REST validation errors with out-of-range numbers are a 422, not a 500.
- A float32 iterative run no longer reports a meaningless solid compliance; a missing mesh path
  says whether it is a folder or a relative path and gives the absolute path.
- Trimmed exports keep holes and faces at the CAD wall at any resolution (the voxel surface used
  to stop up to half a voxel short of it), and a keep-in boss taller than the plate no longer caps
  a through hole.
- A 24-segment hole (steps of exactly 15 degrees) is a cylinder surface, so rings, hole warnings
  and the trim's bore protection work on it.
- `get_selection` / `show_model` drop R# picks of an older run once the viewer has moved to a
  newer one, as the viewer does; `set_params(min_feature=...)` and `set_grid` refuse a
  min_feature that would need rmin above 50 voxels.

### Removed
- The CAD-style workbench GUI of 0.3.0 (ribbon, feature tree, property pages, face painting,
  gizmo primitives). Everything it did is reachable through the MCP tools.
- The inline MCP Apps viewer (`ui://topop/viewer.html` and its viewer-only tools): the viewer opens
  in the browser in every client.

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
