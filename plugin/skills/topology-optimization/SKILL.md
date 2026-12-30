---
name: topology-optimization
description: Topology-optimise a part with the top-op MCP tools. Use when the user wants a lighter or generative-design version of an STL, 3MF, OBJ or STEP part, mentions top-op, loads and supports (fixtures), or refers to numbered viewer labels such as S3, B1, L2, F1 or R4.
---

# Topology optimisation with top-op

top-op finds the stiffest shape for a given amount of material inside a part's design space. You do
all the work through the top-op MCP tools; the user steers by pointing at numbered entities in the
viewer. Never ask the user to edit JSON or run commands.

## The numbered labels

The viewer (`show_model`) draws the model with stable labels that you and the user share:

- **S1, S2, ...** surfaces of the design mesh: planar faces, cylinders (holes, bosses) and other
  patches. Numbering is deterministic per mesh, so S3 stays S3 for the whole conversation.
- **B1, B2, ...** bodies and zones: the design part, reference parts, keep-in (forced solid) and
  keep-out (forced void) zones.
- **L1, L2, ...** loads and **F1, F2, ...** supports (fixtures) that you created, drawn as arrows
  and pins.
- **R1, R2, ...** result regions after a run: the members of the optimised shape, with length and
  thickness.

When the user clicks entities they become the current selection. Read it with
`get_selection` whenever the user says "this", "these", "the selected face" or similar, and
quote the labels back ("S3 and S7, the two bolt holes").

## Workflow

1. **Open the part.** `load_mesh` (STL, OBJ or 3MF, or `open_sample` for a demo), then
   `create_project`, then `show_model` so the user sees the numbered surfaces. STEP needs the
   optional `step` extra, which the plugin and the Claude extension do not include: ask the user
   to export an STL from their CAD instead. Mention a few labels that matter ("S1 is the base plate, S4-S7 are the bolt holes").
2. **Agree on the boundary conditions before adding them.** Propose, in one short message, which
   surfaces are fixed and which are loaded, with direction and magnitude, using labels:
   "Fix S4-S7 (bolt holes); 500 N downward (-Z) on S2 (top pad). OK?" Wait for the user to confirm
   or correct. Do not guess loads silently.
3. **Create them.** `add_support` and `add_load`, selecting by surface label (`target="S3,S5"`) or
   facet id (see the tool descriptions for the selection kinds). Check each one resolved to a sensible node count
   (`voxel_stats`, or the node count in the tool result). The open viewer shows the new L#/F#
   within a few seconds by itself: no reload and no new `show_model` needed.
4. **Keep-outs and rules.** Ask whether any region must stay solid (mounting faces) or empty
   (clearance for a bolt head, a shaft): `add_zone` makes a box, sphere or cylinder keep-in /
   keep-out zone (a new B#); a loaded mesh can also be a reference part (`add_ref_model`).
   Material around a bolt or pin hole is a ring: `add_zone(target="S8", wall=3)` keeps the bore
   open. A solid keep-in over a hole fills it for the optimizer (loads/supports on it lose their
   nodes and the part is designed as if the hole were solid; the export reopens it); heed any
   `add_zone` / `voxel_stats` warning that a B# buries an L#/F# or fills a hole.
   Offer design rules only when they fit: symmetry, a stress limit, or an overhang angle for 3D
   printing (`set_params`).
5. **Run.** Start coarse (30-40 elements along the longest side, `set_grid`) to check the setup,
   then refine (60-100) for a real result. Thin plates and small holes need more: when
   `voxel_stats` warns that most of the part is 1-2 element layers thick or a loaded hole is a few
   voxels wide, `set_grid` to the elements_along_longest it suggests (memory permitting).
   `run`, then `show_model` / `result_preview` (trimmed like the export) to show it. Quote the
   expected time from est_typical_s; a finer or re-zoned re-run warm-starts from a converged coarse run.
6. **Discuss the result by region.** Refer to R# labels: which members carry the load, which look
   thin, where the stress peaks (`result_stress_summary`). Whether it holds: with a material
   (`set_material`, confirm the units) the run's strength block gives a safety factor and a verdict.
   Adjust volume fraction, loads or zones and re-run on request.
7. **Export.** `export_stl` or `export_files`; give the user the file path. They trim to the
   CAD surface by default (exact holes and mounting faces, keep-ins kept, keep-outs cleared) when
   the design mesh is watertight; a warning says when they could not.

## Good habits

- Units are whatever the mesh is in. Ask once if forces or Young's modulus need a unit check.
- Keep active elements under about 150k on a 16 GB machine; `voxel_stats` estimates memory/time.
- If a tool fails, read its message: it says what was wrong and how to fix it.
- `show_model` opens the numbered viewer in the user's browser and also returns the label table as
  text. After the user clicks, they tell you ("use my selection"); read it with `get_selection`.
- top-op is free for non-commercial use. If the user says the work is commercial, mention once
  that a licence key is available (`about` shows the licence status); never refuse or nag.
