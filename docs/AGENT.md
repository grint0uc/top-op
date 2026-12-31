# Driving top-op as an AI agent

top-op is used through its MCP server (`topop mcp`, stdio): the agent does every step with tools,
and the user steers by pointing at numbered entities in a browser viewer or by naming
them. The CLI (`topop describe`, `topop run`, `topop struts`) is the scripted equivalent. Both sit
on `topop/agent.py` (`Session`) and share `TOPOP_DATA_DIR` (default `~/.cache/topop`) with
`topop serve`, which serves the same viewer (`show_model` starts it for you).

## Setup

Install paths for users (Claude Desktop extension, Claude Code plugin, uvx for other clients) are in
the [README](../README.md#install). For development, from a clone:

```
claude mcp add top-op -- uv run --directory /path/to/top-op topop mcp
```

After `uv tool install "git+https://github.com/grint0uc/top-op"` (or pipx), `claude mcp add top-op -- topop mcp` is enough.
Equivalent `.mcp.json` entry: `{"mcpServers": {"top-op": {"command": "uv", "args": ["run", "--directory", "/path/to/top-op", "topop", "mcp"]}}}`.
Environment: `TOPOP_DATA_DIR` (projects elsewhere), `TOPOP_LICENSE_KEY` (commercial key),
`TOPOP_PORT` (the port the viewer is served on, default 8000; the next free port if it is
taken), `TOPOP_NO_BROWSER=1` (do not open the browser), `TOPOP_MEMORY_CAP_GB` (memory cap of a
run, default half the RAM, at least 2 GB), `TOPOP_MAX_UNPACKED_MB` (largest 3MF content read,
default the memory cap / 40). A running `topop serve` on the same data dir picks up projects, finished runs and
the viewer selection made here (and the other way round) without a restart. With the Claude Code
plugin, tool names are prefixed `mcp__plugin_top-op_top-op__`.

The server has 39 tools. The server instructions
(`INSTRUCTIONS` in `topop/mcp_server.py`) and the plugin's skill
(`plugin/skills/topology-optimization/SKILL.md`) give the model the workflow.

## Numbered entities

| label | entity | numbering |
|---|---|---|
| `S1, S2, ...` | surfaces of the design mesh (`plane`, `cylinder`, `sphere`, `other`) | `S<n>` = facet id `n-1` of `describe_mesh` at the default 5 degrees: ranked by area, largest first, identical for the same mesh in every session. STEP: the B-rep faces in `describe_mesh` order |
| `B1, B2, ...` | bodies: `B1` the design, `B2..` the reference models (`keep_in` / `keep_out`, also from `add_zone` and `thicken_region`) in project order; zone warnings name them (`keep_out B3 (walkway clearance) removes no elements`) | positional |
| `L1, ...` / `F1, ...` | loads / supports in project order; `anchors` holds one node per connected patch of resolved nodes (the viewer draws a glyph at each), `anchor` the largest patch's | positional: removing one renumbers the ones after it |
| `R1, R2, ...` | regions of a finished run (`topop/core/regions.py`): `member` (length, thickness), `plate` (length x width, outward `normal`, wall thickness), `node` (junction), `blob`. Thickness: `thickness_mean`, `thickness_p10` (10th percentile, a robust minimum), `thickness_min`. Keep-in cells belong to their `B#`, not to any region; stubs shorter than 2x their thickness merge into their node; mirror twins of a symmetric run report identical numbers | per run: longest member first; the latest finished run unless `run_id` is given |

Label arguments accept lists and ranges, any case: `"S3, s5-S7"`, `"S5-7"`, `["R1-2"]`. An unknown
label is an error that lists what exists ("unknown label S9: surfaces are S1-S6").

## The loop: show, point, set up, run, discuss

1. `load_mesh(path)` (absolute path; or `open_sample(id)` / `load_case(path)`) gives a `mesh_id`;
   `create_project(name, design_mesh_id, elements_along_longest=30..40)`.
2. `show_model(project_id)`: starts the viewer server if needed, opens the viewer in the user's browser (once per project) and returns, as text, every entity
   (surfaces with kind, area, centroid, normal or radius and axis; bodies; loads; supports;
   regions), the current selection and the viewer URL. Show the model before setting up
   loads; an open viewer then follows edits (loads, supports, zones) within a few seconds, so
   there is no need to call it again or to ask the user to reload. Call it again after a run.
3. Ask which surfaces are held and loaded. The user clicks them or names them. `get_selection()`
   returns the clicked labels with their entity rows and `source` (`viewer` | `ai`). A pick
   follows its entity: `renamed` maps old to new labels after a removal, and `stale` lists picks
   whose entity is gone (a removed load, a region of another run), which are left out of
   `labels`. Call it whenever the user says "this" or "these".
4. `add_support(project_id, target="S1")`, `add_load(project_id, target="S3", force=[100,0,0])`
   (exactly one of `target` or `selection`; raw selections below cover places no surface does).
   Each returns its label (`F1`, `L1`) and how many grid nodes it resolved to: 0 means it missed.
   Remote loads, moments and distributions: see [Loads](#loads-remote-point-moment-distribution).
   An `add_load` reply with `"error"` means the load cannot be applied (the run refuses it).
   Confirm back by label. `remove_entities(project_id, "L1,F2,B3")` removes by label.
5. `voxel_stats(project_id)`: grid size, `n_active`, memory, `est_sec_per_iter` and `est_total_s`,
   warnings (including symmetry), node counts per load/support. `est_total_s` covers `max_iter`
   iterations on an idle machine: an upper bound when the run converges earlier.
6. `run(project_id, max_iter=5)` as a smoke test, then the real run (it blocks until done and sends
   one progress notification per iteration). Compliance should fall and flatten, volume should sit
   at `volfrac`. `outcome` is `converged` when `change` drops below `tol` (0.01) **or** on the
   objective plateau (compliance within 0.1 % over the last 10 iterations at the final penalization,
   projection and p-norm, volume met, stress feasible); `message` says which, and for a plateau stop
   how many cells still change by more than `tol`. Read `checks` and `warnings` (below) before
   showing the result.
7. `show_model(run_id=...)` shows the result coloured by region and lists `R#` with length,
   thickness and neighbours. `list_entities(project_id, kind="regions", polylines=true)` and
   `describe_entity(project_id, "R2")` give details; `result_preview(run_id, view=...)` renders PNGs
   (`iso`, `+x` .. `-z`); `result_stress_summary(run_id)` gives the peak stress and its location.
8. Adjust and re-run: `set_params`, `set_grid`, `set_material`, `add_ref_model`,
   `add_zone(project_id, "box"|"sphere"|"cylinder", center, size, mode="keep_out"|"keep_in")` (a
   primitive keep-out / keep-in zone in world coordinates, a new `B#`), or
   `thicken_region(project_id, "R2", extra=..., mode="keep_in"|"keep_out")`, which turns result
   regions into a new reference body `B#` (keep_in: grown by `extra` world units and clipped to the
   domain; keep_out: forbids material there). `extra` below one voxel `h` does not grow the region
   (the result says so).
9. `export_stl(run_id, path)` or `export_files(run_id, directory)`. Both trim to the CAD surface
   by default (see [trim](#trim)); `fill_cavities=true` makes sealed internal voids solid first,
   `drop_debris` (default true) leaves out loose specks; the reply counts `bodies` (separate
   shells) and `cavity_shells`. Export paths
   (`export_stl`, `export_files`, `export_case`) must be **absolute** (the MCP server's working
   directory is not yours) and end in `.stl` / `.json`; an existing file is only replaced with
   `overwrite=true`.

The user's clicks in the browser viewer reach `get_selection` through the shared data dir; they tell you
in chat ("use my selection").

## Loads: remote point, moment, distribution

`add_load` takes, besides `force` (the total vector):

- `moment` = total moment `[mx,my,mz]` (force x length), right-hand rule. Without `point` it acts
  about the weighted centroid of the selected nodes. A pure torque (`force` `[0,0,0]`) is allowed.
- `point` = world point where the force and moment act (a lever, pole, tyre patch, pin centre off
  the part). It is moved onto the selection exactly: the moment gains `(point - centroid) x force`.
  The nodal split is an RBE3-like spider: the nodes carry exactly the total force and moment, spread
  along a rigid rotation (like a bonded or press fit). A loose pin or pole that only pushes where it
  touches loads the part more locally; for a slip fit, compare with `bearing`. A moment needs nodes
  that are not all on one line (or a moment not about that line).
- `distribution`: `uniform` (default, equal per node), `area` (tributary surface area per node: a
  uniform pressure; use it for decks, floors and pressures, `uniform` over-loads face edges),
  `bearing` (pin or bolt in a hole: only the half of the bore wall the force pushes into, cosine
  weighted). `bearing` needs a `cylinder` surface (or a cylinder selection on the bore's axis) and a
  force that is not along the hole axis.

Lever example (mm, N): a camera on a pole in a socket whose wall is S8 (socket axis x=-40, y=0, top
at z=50), camera 1.14 m above the socket top, 3.5 N sideways sway:
`add_load(target="S8", force=[0,3.5,0], point=[-40,0,1190])`. The socket wall carries 3.5 N plus the
~4.0e3 N*mm lever moment; no hand-built couples, and the resultant is the same at every resolution.
Pin example: `add_load(target="S16", force=[0,0,35600], distribution="bearing")`.

## Reading a run: checks, per-case output, stress at supports

- `checks` (also stored as `RunInfo.checks`) describes the result thresholded at density 0.5:
  `n_bodies`, `face_pieces`, sealed `cavities` and `cavity_volume`. `warnings` then says when the
  result falls apart: a keep-in body or piece not connected to the main body (the largest one that
  touches a support), a load with nodes on no solid element, a support that no solid touches at
  all, sealed cavities (`export_stl(fill_cavities=true)` fills those in design space; cavities in
  keep-out space cannot be filled). A support face the result uses only in part is normal.
- With several load cases, `case_compliance` and `case_stress_max` give the last iteration per case,
  in the order of `cases` (the project case numbers); compliance is their sum. Every history record
  carries them too.
- `result_stress_summary`: `at_bc` is true when the max sits on an element touching a load or
  support node (a boundary-condition singularity). Quote `max_excluding_bc` (`location_excluding_bc`,
  `max_excluding_bc_over_limit`) against yield or the limit instead.
- `message` notes: `projection unfinished (beta=N of 64)` (Heaviside had too few iterations: raise
  `max_iter`), `stress: constraint inactive ...` (the stress row was dropped for a while, see
  [STRESS.md](STRESS.md)), symmetry warnings.

## The viewer

The viewer runs in the user's browser. `show_model` serves it from the MCP process (a uvicorn
thread on `127.0.0.1:$TOPOP_PORT`; a top-op of the same version and data dir already answering
there is reused, and a port held by anything else moves it to the next free one) and opens
`/viewer?project=<id>[&run=<id>]` once per project.

- The page is `topop/server/viewer/index.html` (one self-contained file), read on every request; a
  placeholder page is served if it is missing.
- `show_model`'s `structuredContent` is `{project_id, run_id, project_name, counts, selection,
  standalone, browser}`; the geometry is not in it.
- The selection is stored in `<TOPOP_DATA_DIR>/selections/<project_id>.json`, so `topop mcp` and
  `topop serve` share it.
- REST API the viewer uses: `GET /api/projects/{id}/entities?run_id=&kind=`,
  `GET|PUT /api/projects/{id}/selection` (body `{labels, run_id?}`; bad label -> 422),
  `GET /api/projects/{id}/viewer-state?run_id=&max_bytes=`, `GET /api/runs/{id}/progress`,
  `GET /viewer?project=<id>&run=<id>`.

## The CLI

`topop describe part.stl --png part.png` (facet table: the same order as S#), write a case file,
`topop run case.json --out out/` (writes `result.stl`, `result.png`, `result.vti`, `density.npz`,
`run.json`; `run.json` re-runs with `topop run`).
Exit codes: 0 done, 1 failed (also when `result.stl` could not be written, e.g. no density above `--threshold`;
the other files are still written), 2 invalid case, project or flags (`--threshold` must be in (0, 1], `--smooth`
>= 0; issues printed), 3 out of memory, 130 interrupted. Overrides for the
design rules below: `--symmetry y` (or `y=12.5`, repeatable), `--overhang +z` (write `--overhang=-z` for negative
directions), `--stress-limit 200`, `--optimizer mma`; `--material PLA` (its E and nu replace the case file's
and shape the result; its yield gives the strength verdict) or `--yield-strength 50` (`run.json` keeps E and nu,
not the preset name or the yield). `result.stl` is trimmed to the CAD surface by default (`--no-trim`), loose specks
are dropped (`--no-drop-debris`) and `--fill-cavities` fills sealed voids, as the MCP export. The per-iteration
table gains `stress_max` (and `constraint` with a limit); the summary prints what MCP `run` returns: grey and solid
compliance, the final max stress and, with a limit, whether the constraint ended satisfied (a miss is a warning that
says where the peak is), the strength verdict (safety factor with a yield), and the solid checks.
`export_case` / `load_case` convert between a project and a case file (`examples/*.json`: a `ProjectIn` whose
meshes are `path`s relative to the file; selections may use `"mesh_id": "design"`).

## Facet tables (`describe_mesh`)

`describe_mesh(mesh_id)` prints the bbox and a facet table (id, the viewer label `S<id+1>` at the
default angle, area, kind, normal or axis+radius, centroid, bbox of every face group, largest first); `preview_mesh` is the picture. That table is in
the mesh file's own coordinates (`"frame": "mesh"`). Once the project gives the mesh a
`design_transform`, use `describe_mesh(mesh_id, project_id=...)` (`"frame": "world"`; `mesh_id` may
also be `"design"` or `"ref:<id>"`): the same facet ids with normals, centroids, bboxes, axes and
radii in world space. `list_entities` always reports surfaces in world space.

## Selections (loads, supports; coordinates in the mesh's own units, world space)

Every coordinate and direction (`direction`, `within`, plane `point`/`normal`, primitives) is in **world space**:
the mesh as the project places it, `design_transform` (or a reference model's `transform`) applied. Facet ids
are those of `describe_mesh` and do not depend on the transform; read normals and positions for a transformed
design from `describe_mesh(mesh_id, project_id=...)`.

| kind | JSON |
|---|---|
| facets | `{"kind":"facets","facet_ids":[0,3]}` ids from `describe_mesh`: planes and cylinders (add `"angle_deg"` if you changed it); STEP: B-rep faces |
| normal | `{"kind":"normal","direction":[0,0,1],"angle_deg":10,"within":[[x0,y0,z0],[x1,y1,z1]]}` |
| plane | `{"kind":"plane","point":[0,0,0],"normal":[1,0,0],"tol":0}` nodes on that plane, no mesh needed |
| box | `{"kind":"box","min":[..],"max":[..]}` or `{"kind":"box","center":[..],"size":[sx,sy,sz]}` |
| sphere | `{"kind":"sphere","center":[..],"radius":r}` |
| cylinder | `{"kind":"cylinder","center":[..],"radius":r,"height":h,"axis":"z"}` axis x, y, z or a vector |
| faces | `{"kind":"faces","face_ids":[..]}` raw triangle ids; avoid (`describe_entity` lists a surface's triangles) |

`mesh_id` defaults to `"design"` (`"ref:<id>"` names a reference model). Primitives pick the surface grid nodes inside
them. Canonical primitive form (what is stored): `transform` = 16 floats **column-major**
(three.js `Matrix4.toArray()`, translation in elements 12..14) and `size`; box = unit cube scaled by `size`, sphere radius
= `size[0]`, cylinder axis = local **Y** with radius `size[0]`, height `size[1]`. Force is the total vector, split over the nodes.

Reference bodies (`add_ref_model`, any loaded mesh + `transform`): `keep_in` = forced solid (extends the domain),
`keep_out` = forced void (clearance).

## Holes: cylinder facets

Every facet row has a `kind`: `plane` (unit `normal`), `cylinder` (`axis` and `radius`, normal `[0,0,0]`: holes, bosses, round
fillets) or `other` (curved, normal 0). A hole is therefore the `cylinder` facet with the radius you want (radius is in mesh
units, so a Ø12 hole has `radius` 6; in `examples/bracket.stl` that is facet 8, and the four Ø6 holes have radius 3):
`{"kind":"facets","facet_ids":[8]}` selects its wall, e.g. as a bolt support or a pin load. Use `axis` and `centroid` to tell
holes of equal radius apart. `facet_faces(mesh_id, facet_id)` returns the triangle ids of a facet
(the `faces` selection takes them, but `facets` does the same server-side). With a project, `target="S9"` is the same as
`{"kind":"facets","facet_ids":[8]}`.

## Design rules: symmetry, stress, overhang (`set_params`)

| field | effect |
|---|---|
| `optimizer` | `oc` (default: volume constraint only, fastest) or `mma` (any constraints, slower per iteration) |
| `symmetry` | mirror planes, `[{"axis":"y","position":null}]`; `position` is a world coordinate, `null` = centre of the design's bbox, snapped to the nearest voxel boundary or centre. Design variables are tied across the plane, so the result is exactly mirror-symmetric. `voxel_stats` and `run` warn per plane about a load case whose mirror image is neither +F nor -F of a case (mirror-image case pairs and antisymmetric cases are fine), a support without a mirror image (by F#), an asymmetric domain, and keep-in / keep-out bodies (by B#) that are not symmetric, e.g. a face on voxel centres that voxelizes one layer short. The run makes the mirror images of keep-in cells solid too (about every plane). `[]` removes |
| `stress_limit` | von Mises limit in the units of E (MCP: `0` removes). A p-norm aggregated constraint; forces `mma` (`voxel_stats` says so when `optimizer` is `oc`). `stress_pnorm` (default 64) is the FINAL exponent of an automatic p-continuation that starts at min(8, `stress_pnorm`) and doubles up to it as the run settles. The move is capped at 0.1 (0.05 once g > -0.1); while g < -0.3 for 5 iterations the stress row is dropped (no adjoint solve, full `move`) until g > -0.2. See docs/STRESS.md |
| `overhang` | additive-manufacturing build direction, `+x` .. `-z` (MCP: `"none"` removes): 45 degree Langelaar filter, every voxel must be supported from below. The base plate is the domain's **min** face along the axis for `+`, **max** face for `-`; no support structures are generated. OC halves the move of cells that flip-flop at the print front |
| `heaviside` | projection for crisp 0/1 edges: beta doubles 1 -> 64 on a schedule fitted to `max_iter` (finished by about 70 % of it, iteration 61 at the earliest), so the stop rules get time at the final projection. Shorter runs end with `projection unfinished (beta=N of 64)` in the message |

Reading the outcome: `run` returns `stress_max` (max von Mises of the last evaluated design) and `constraint` (`g`, null without a
limit: `g <= 0` is satisfied, the optimizer accepts up to 0.01; a larger value needs more iterations or a higher limit).
`result_stress_summary(run_id)` gives the final design's `max`, `mean_solid` (voxels with density >= 0.5) and the xyz `location`
of the max; the whole field is the `stress` array in `result.vti` and `density.npz` (and `GET /api/runs/{id}/stress`). These are
voxel stresses weighted by sqrt(density): sharp inner corners overshoot, so leave margin and compare relatively.

<a id="trim"></a>Trim: `export_stl`, `export_files`, `result_preview`, `topop run` and the REST `result.stl` / `preview.png`
all trim by default when the design mesh is watertight (`trim=false`, CLI `--no-trim`, gives the raw voxel surface). The
iso-surface is intersected with the design mesh plus its keep-in bodies, minus the keep-out bodies: the part stays inside the
CAD surface (bosses and pads that keep-ins add outside it are kept), keeps its exact flat faces and hole walls where material
reaches them, and a keep-in never fills a bore of the design; keep-ins within one voxel of the design (`thicken_region`
bodies) add no voxel steps. If a mesh is open or a boolean fails, the untrimmed STL is written (or that zone skipped) and the
reason is returned (`warnings`; REST: `X-Topop-Warnings`).

## STEP input (optional extra)

With `uv sync --extra step` (the OpenCascade kernel, `cadquery-ocp`), `load_mesh` and case-file `path`s also take `.step` / `.stp`
(mm as OpenCascade reports them, no rescaling). The file is tessellated once and cached; `describe_mesh` then lists
the **B-rep faces** as facets: `id` is the rank by exact area (descending), `brep_face` the face's index in the STEP file,
`kind` is `plane` / `cylinder` / `other`, and cylinders carry their exact `radius` and `axis`, so "the Ø12 hole" is the
`cylinder` facet with `radius` 6 and no guessing. `{"kind":"facets","facet_ids":[..]}` selects those faces exactly;
`angle_deg` is ignored, and ids are stable for a given file (they do not renumber like mesh facets). `normal`, `plane`
and the primitives work on the tessellation as for any mesh. Without the extra, uploading a STEP file fails with the install hint.

## Struts (post-processing)

`generate_struts(run_id)` (CLI `topop struts RUN_DIR`, reading the `run.json` and `density.npz` that `topop run --out RUN_DIR`
wrote) turns a finished run into round bars with spherical joints, unioned with the keep-in bodies and clipped to the design,
then voxelizes and FE-solves them. `mode="layout"` (default) is a minimum-volume truss LP over a ground structure of nodes at
the loads, supports, keep-ins and sampled from the SIMP solid; `mode="skeleton"` follows the medial axis of the solid (for
results that already look like beams). It reports bars, radii, volume vs the SIMP volume, compliance per load case vs SIMP
(`compliance_ratio` < 1 is stiffer), `stress_max` and whether the mesh is watertight, and writes `struts.stl`, `struts.json`
and `struts.png`. A warning that every bar sits at `min_radius` means the target volume is too small for the bar count: raise
`node_spacing` (CLI `--spacing`) or lower `min_radius`.

## Pitfalls

- **`within` boxes**: grid nodes sit up to h/2 outside the true surface and `within` clips strictly on node coordinates.
  Pad a box derived from the mesh bbox by one voxel `h` per side (`h` is in `voxel_stats`, about longest side / elements)
  and re-check after changing the resolution (h changes). Prefer `facets` or `plane` when a whole face will do.
- Facet ids are ranks by area for a given `angle_deg`; a changed angle renumbers them (STEP meshes: B-rep faces, never). Cylinders and other curved groups have normal 0: use `kind`, `radius` and `axis`.
- `overhang`: the base plate is the first grid layer that holds active cells along the build axis; cells of a keep-in
  body floating above a gap are unsupported by construction and will be removed.
- Always check the node counts before running; "resolves to zero nodes" blocks the run. Supports must stop all rigid motion.
- A `normal` or `within` taken from the raw `describe_mesh` table misses once the design has a rotation or scale in
  `design_transform`: describe it with `project_id` (world frame) instead.
- `topop serve` answers only requests addressed to localhost (`TOPOP_ALLOWED_HOSTS=name1,name2` adds hosts) and refuses
  state-changing requests from pages of other sites (403); uploads above `TOPOP_MAX_UPLOAD_MB` (200) get 413, and
  `POST /api/runs` gets 429 while `TOPOP_MAX_QUEUED` (4) runs wait. A stream client that falls behind gets every
  progress message but only the newest density frame, and is disconnected after 30 s without reading.
- Size: keep `n_active` <= about 150k on a 16 GB machine (`est_bytes`, `est_sec_per_iter` and `est_total_s` in `voxel_stats`, about 30 KB per element; the time counts load cases, stress, mma, overhang, heaviside, slenderness and volfrac, for an idle 4-core machine).
  Debug at 30-40 elements along the longest side, refine to 60-100 at the end. Above the memory cap `run` fails fast (exit 3).
- Features thinner than about 2 voxels vanish; `rmin` (voxels, default 2) also limits the smallest member. Non-watertight
  meshes voxelize poorly (see `is_watertight`).
- Units are whatever the mesh is in; E, forces and lengths must be consistent. Compliance is only comparable between runs
  of the same setup, not across resolutions.
- `run` blocks until done and sends one progress notification per iteration; `cancel_run(run_id)` stops it and keeps the result.
