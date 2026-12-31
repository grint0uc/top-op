# top-op user guide

top-op takes a part you already have, keeps the material that carries the loads and removes the
rest. Three things decide the result: where the part is held, where it is pushed, and how much
material to keep. You tell your AI assistant those three things in plain words. It sets up the
study with top-op's tools, runs it on your computer and gives back a lighter shape as an STL.

You never fill in a form. The only screen is a small viewer that opens in your web browser and
shows your part with numbers on it, so you can say "S3" or click it instead of describing a face
in words.

This guide assumes top-op is installed in your AI client (see the
[README](../README.md#install)). The examples say "Claude", but any MCP client works the same way.
If something goes wrong, see [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

- [How a study goes](#how-a-study-goes)
- [The viewer](#the-viewer)
- [Five-minute tutorial: the L-bracket sample](#five-minute-tutorial-the-l-bracket-sample)
- [Your own part, step by step](#your-own-part-step-by-step)
- [What you can ask for](#what-you-can-ask-for)
- [Reading the results](#reading-the-results)
- [Exporting and using the result](#exporting-and-using-the-result)
- [Where your work is kept](#where-your-work-is-kept)
- [Licence key](#licence-key)
- [Privacy](#privacy)
- [Glossary](#glossary)

## How a study goes

1. You name a file. Claude loads it and shows it in the viewer with numbered surfaces.
2. You say which surfaces are held and which are pushed, by clicking them or by number.
3. Claude proposes the supports and loads with their labels and checks them with you.
4. Claude runs a quick coarse study. You watch the density form in the viewer.
5. You talk about the result by its numbered regions and ask for changes. Claude runs again, finer.
6. Claude exports the STL to a folder you name.

Everything Claude does is a tool call you can see in the chat (`load_mesh`, `add_support`, `run`,
...). Claude's tools are described in [AGENT.md](AGENT.md).

## The viewer

Claude opens the viewer with the `show_model` tool. It opens in your default browser (once per
project) at `http://127.0.0.1:8000/viewer?project=...` (the next free port if another program
holds 8000); nothing needs to be started by hand. If the browser does not open, use the link Claude
prints, or set `TOPOP_NO_BROWSER=1` to open it yourself.

### What the numbers mean

| label | what | drawn as |
|---|---|---|
| **S1, S2, ...** | surfaces of your part: a flat face, a cylinder (hole, boss, round fillet) or another curved patch. S1 is the largest. The same file always gets the same numbers | coloured patches on the part |
| **B1, B2, ...** | bodies. B1 is your part (the design space). B2 and up are keep-in zones (always solid) and keep-out zones (always empty) | keep-in and keep-out zones are see-through and hatched |
| **L1, L2, ...** | loads (forces) Claude added | arrows, one on each separate patch it acts on |
| **F1, F2, ...** | supports (fixtures) Claude added | triangles with a ground bar, one on each patch |
| **R1, R2, ...** | regions of the optimized result: members (bars, with length and thickness), plates (flat walls, with length x width and wall thickness), nodes (where members meet) and blobs (compact lumps). R1 is the longest member. Keep-in zones are not regions; they stay their B# | the result, coloured by region |

L# and F# renumber when one is removed (remove L1, and L2 becomes L1). R# numbers belong to one run;
a new run numbers its own regions.

### Pointing at things

- **Click** a surface, body, arrow, support triangle or result region to select it. Clicking a number tag does
  the same. Click it again to deselect it.
- **Shift+click** adds to the selection or removes from it.
- The selection field in the status bar at the bottom shows what is selected. Each entry has a
  remove button (×); **Clear** empties the selection; **Escape** does the same. With only surfaces
  selected, the status bar also shows their total area.
- Hover over anything for a one-line description: a surface's kind, area, normal or radius; a
  load's size and direction; a region's length and thickness.

Claude reads the selection with its `get_selection` tool, so "this face", "these two" and "the one
I clicked" work. After clicking, write something like "use my selection" in the chat.

### The buttons

The toolbar buttons are icons; hover over one to see its name.

| button | what it does |
|---|---|
| **Isometric**, **Top**, **Front**, **Right**, **Zoom to fit** | camera views; Zoom to fit frames everything |
| **Labels** | show or hide the number tags (each sits beside its entity on a short leader line) |
| **Ghost** | translucent part: see through it |
| **Result** | show the optimized result (after a run) |
| **Density** | show the density as cubes, with a threshold slider in the status bar (after a run) |
| **Reload** (circular arrow, right) | load the model again (rarely needed: the viewer follows Claude's changes by itself) |
| **List** (left) | the feature tree on the left: Parts (B1 and its Surfaces), Bodies, Loads, Supports, Regions. Click a group heading to fold it. Tab to an entry and press Enter to select it; the arrow keys move up and down the tree, Left and Right fold and unfold a group |

Tags on the far side of the part are hidden unless selected; load and support tags always show (with a
dashed leader when behind the part). The viewer fills the browser window in one light theme.

While a run goes, the viewer shows the iteration count and the density forming, with the part
ghosted. When the run finishes it loads the result and its R# labels. Loads, supports and zones
that Claude adds or removes appear within a few seconds, without a reload; the camera and the
Result / Density / Ghost toggles stay as you left them. Your picks follow their entity when the
labels shift (after L1 is removed, the old L2 is the new L1).

Very large parts are simplified for display ("Display simplified" appears). The
numbers and the study are not affected.

`result_preview` and `preview_mesh` also give Claude PNG pictures it can show you.

## Five-minute tutorial: the L-bracket sample

The L-bracket is a wall bracket. Two bolts next to the wall hold its base plate down, a pin in
the hole through the wall pushes it sideways, and a cable slot through the plate must stay open.
The numbers below are what top-op really shows for it.

1. **Open the sample.** Say:

   > Open the top-op L-bracket sample and show it to me.

   Claude calls `open_sample("bracket")` and `show_model`. You see 13 surfaces. S1 is the underside
   of the base plate, S3 the outer face of the wall, S9 the Ø12 hole through the wall and S10-S13
   the four Ø6 bolt holes. The sample is already set up: F1 fixes the two bolt holes next to the
   wall (S11, S13) in X, Y and Z; L1 is a pin in the hole S9 that pulls 100 N down (-Z), as a
   bearing load on the side of the bore it presses on. B2 is the keep-out
   cable slot; B3 (bosses around the two bolt holes) and B4 (an eye around the pin hole) are
   keep-in zones, so they stay solid.

2. **Check it.**

   > How big is the grid, and how long will it take?

   Claude calls `voxel_stats`: 42 x 32 x 32 cells of 2 mm, 9 340 active elements (540 of them kept
   solid by B3 and B4), about 0.3 s per iteration, no warnings. 40 elements along the longest side is a good draft size.

3. **Run.**

   > Run it.

   The sample stops after 34 iterations (8-20 s on the shared 4-core machine these docs were
   written on). In the viewer the density forms live. Compliance falls from about 66 700 to
   about 6 260 and flattens, and the volume sits at 30 %. Claude also reports how stiff the part
   cut at density 0.5 is and, once you name a material, whether it holds (a safety factor).

4. **Look at the result.** Claude calls `show_model(run_id=...)`. The result is coloured by region:
   6 members (R1-R6) and 1 node (R7), where they meet at the foot of the wall. Click **Density**
   and move the slider to see which cells count as solid. Ask:

   > Which members carry most of the load? Is anything too thin?

   Claude answers from the region list (R1 is 43 long and about 9 thick but narrows to 4 at its
   thinnest point; R2 is 40 long and 8 at its thinnest) and can call `result_stress_summary` for
   the peak stress.

5. **Export.**

   > Export it with a little smoothing, to /home/me/parts/bracket.stl.

   Claude calls `export_stl(smooth=2)`. The export is trimmed to the CAD surface by default, so
   the bolt and pin holes keep their exact size, the bosses and the eye stay, and the slot stays
   open. Paths must be absolute (the top-op server does not know your current folder).

The other samples are a **cantilever** (clamped at one end, loaded at the tip) and a **simply
supported beam** (a fixed end, a roller and a load at mid-span).

## Your own part, step by step

### 1. Open the part

> Optimize /home/me/parts/mount.stl. It is in millimetres.

top-op opens **STL, OBJ, 3MF and PLY**, and **STEP** when the optional STEP component is installed
(the Claude Desktop extension and the Claude Code plugin do not include it; see the
[README](../README.md#other-mcp-clients-uvx)).

- The part you give is the **design space**: the region the optimizer may fill. Give the largest
  shape the final part may occupy, not the part you already designed.
- Watertight meshes work best. `load_mesh` says whether the mesh is watertight.
- **STEP** gives exact surfaces: every B-rep face is one S#, and holes come in as cylinders with
  their radius.
- Give the full path. The top-op server does not run in your current folder.

### 2. Say where it is held and where it is pushed

Look at the numbered surfaces and click or name them:

> *(clicks S4, S5, S6 and S7)* These four holes are bolted. Push down on S2 with 500 N.

Claude reads your selection, then proposes the set-up with labels before adding it:

> F1 fixes S4-S7 in X, Y and Z; L1 pushes 500 N in -Z on S2. OK?

After `add_support` and `add_load`, the viewer shows the new arrows and pins, and Claude reports how
many grid points each one hit.

Rules that matter:

- **Supports** block movement in X, Y and Z, or only some of them. All three is a clamp or a bolted
  face. A support with some directions free is a roller (it may slide).
- The supports must hold the part completely still. A single roller lets it slide or spin, and the
  run is refused.
- **Forces** are the total force on the surface. top-op spreads it over the surface; you do not
  divide it yourself.
- Do not put a force on a fixed surface. It goes straight into the support and loads nothing.
- **Forces off the part**: say where the force really acts ("a camera 1.14 m above the socket
  pushes 3.5 N sideways"). Claude adds one load on the socket surface acting at that point; the
  surface then carries the force plus the lever moment. A twisting moment (torque) works the same
  way, with or without a force.
- **Pressure** on a face (a deck, a floor, a lid): ask for a pressure, so every bit of area gets the
  same share. **A pin or bolt in a hole**: ask for a bearing load; only the half of the hole the pin
  pushes into is loaded.
- **Load cases**: forces in the same case act together. Forces in different cases are separate
  situations ("pushed left" and "pushed right"); the optimizer finds one shape that works for all
  of them. Say "as a separate load case".
- For a place no surface covers ("the top 10 mm of the wall", "every face pointing up"), describe
  it. Claude can select by direction, by plane, or by a box, sphere or cylinder region.

### 3. Keep-in and keep-out zones

- **Keep-out**: no material inside. For bolt access, cable paths, clearance for moving parts.
- **Keep-in**: always solid. For bosses, mounting pads and faces you must keep.

Describe a box, sphere or cylinder zone in numbers ("keep a 20 mm cylinder along Y clear around
the axle at (0, 0, 40)", `add_zone`), or give Claude an STL of the zone and say where it goes
("/home/me/parts/clearance.stl is a keep-out"). It becomes the next B#, and warnings name it by that
label. Make zones at least two cells thick. After a run you can also lock a result member: "keep R3
and make it 2 mm thicker" (`thicken_region`), or forbid material where a member was ("no material
where R5 is").

Keep-in and keep-out cells do not count towards the volume you keep. "Remove B2" deletes a zone.

### 4. Resolution and checks

Resolution is the number of cells along the longest side of the part. It is the biggest speed
knob: time and memory grow roughly with its cube. Claude starts at 30-40 for a first look and goes
to 60-100 for the final run. `voxel_stats` reports the grid, the cell size, the number of active
elements, memory and time estimates, and warnings. The time estimate (`est_total_s`, for the full
iteration limit on an otherwise idle computer) counts load cases, a stress limit, overhang,
projection and slender parts; a run that converges early takes less. Keep to about 150 000 active
elements on a 16 GB machine.

### 5. Run

> Run a quick coarse study first.

One run runs at a time. While it runs, the viewer shows its progress. Claude's `run` call waits
until the run ends before Claude answers, so start coarse and check the time estimate first. A good run shows compliance falling and then
flattening, with the volume at your volume fraction; it ends as "converged" once the shape stops
changing or the compliance has levelled off.

After every run top-op checks the result: pieces or keep-in zones that do not connect to the part,
loads that sit on empty space, supports nothing touches, and sealed cavities (traps for resin or
powder; "fill the cavities" when exporting closes them). Claude tells you about these before
exporting. With several load cases, it reports compliance and peak stress per case.

### 6. Talk about the result

Refer to the result by its region numbers:

> R2 looks thin. Why is there nothing between R4 and R6? Make it mirror-symmetric and run again at
> 70 elements.

Claude can list all regions with length, thickness and neighbours (`list_entities`), describe one in
detail (`describe_entity`), give the peak stress and where it is (`result_stress_summary`), and
show PNG views (`result_preview`).

### 7. Export

> Export it to /home/me/parts/mount_opt.stl.

See [Exporting and using the result](#exporting-and-using-the-result).

## What you can ask for

Defaults are in brackets. If you are unsure, keep the default; Claude knows the sensible ranges.

**Amount of material and material**

- **Volume fraction** [0.3]: the share of the design space to keep. 0.3 keeps 30 %. 0.2-0.4 is the
  usual range. Lower is lighter but thinner and less stiff.
- **Young's modulus E** [1] and **Poisson's ratio** [0.3]: "the material is aluminium, E = 69 000
  MPa". E scales the compliance and displacements; it does not change the shape top-op finds or the
  stress. top-op converts no units: mesh, forces and E must be in one consistent system (mm, N and
  MPa go together). With the default E = 1 the compliance number has no physical meaning.

**Design rules**

- **Stress limit** [off]: "keep von Mises below 150 MPa". Uses the mma optimizer and takes longer.
  The limit applies to a smoothed peak, so the real peak can end slightly above it; keep a margin.
  Background: [STRESS.md](STRESS.md).
- **Symmetry**: "make it symmetric about the middle in Y". The result is exactly mirror-symmetric.
  Loads, supports and the part should be symmetric too; top-op warns about the ones that are not
  (by L#, F# and B#) and makes keep-in zones solid on both sides of the plane.
- **Overhang / build direction** [none]: "it will be printed upright, +Z". The result has no
  overhang steeper than 45 degrees in that direction. It shapes the part; it does not add support
  structures.
- **Struts**: "turn the result into round struts". Builds a truss of round bars from the result and
  checks it by FE against the original result.

**Fine-tuning** (rarely needed)

- **Filter radius** [2 cells]: the thinnest member. Larger gives fewer, thicker members. Counted in
  cells, so it gives thicker members at a lower resolution.
- **Max iterations** [100] and **tolerance** [0.01]: the run stops at the iteration limit, when no
  cell changes by more than the tolerance, or when the compliance has stayed within 0.1 % for 10
  iterations.
- **Penalization** [3], **move limit** [0.2], **Heaviside projection** [off] (crisper result; it
  sharpens in steps that finish by about 70 % of the iteration limit, so give it at least about 80
  iterations), **continuation** [off] (eases in the penalization over 20 iterations), **solver**
  [auto], **precision** [float64; float32 saves memory on very large runs].

## Reading the results

- **Density**: every cell has a density between 0 (empty) and 1 (solid). The threshold [0.5] sets
  which cells count as solid in the view and in the export.
- **Regions**: the result split into members, plates, nodes and blobs, with lengths and thicknesses
  in your mesh units (mean, a robust minimum "p10" and the minimum). They are measured from the
  voxel result, so expect about one cell of error. Mirror twins of a symmetric result get the same
  numbers. Lattice-like results still give many short pieces.
- **Compliance**: how much the part gives under the load. Lower means stiffer. Compare it only
  between runs with the same part, forces, supports and resolution.
- **Von Mises stress**: one number per cell. Use it to find hot spots, not as a final stress check:
  voxel surfaces are stair-stepped, so stresses at sharp inner corners come out too high or too low.
  The peak often sits right at a load or support, where a point-like fixture overstates it; the
  stress summary then also gives the peak away from loads and supports.
- Scattered islands of material usually mean the supports or forces are not where you think, or
  the resolution is too low.

top-op gives a **design proposal**, not a certified analysis. Rebuild the shape in CAD and check it
in your usual FE tool before it carries a real load. How accurate the numbers are is documented in
[VALIDATION.md](VALIDATION.md).

## Exporting and using the result

Ask for:

- **STL**: the result surface. **Smoothing** (0-10 passes) rounds off the voxel steps but shrinks
  thin members. **Fill cavities** makes sealed internal voids solid. The reply counts separate
  shells. The STL is **trimmed to CAD** by default when your part is watertight: the result is
  intersected with your original part plus its keep-in zones, minus the keep-out zones, so
  mounting faces and hole walls stay exact and a keep-in never fills a hole of the part. Ask for
  an untrimmed export to get the raw voxel surface. Tiny loose specks that carry nothing are left
  out (ask to keep them).
- **All files** into a folder: `result.stl`, `result.png`, `result.vti` (density and stress for
  [ParaView](https://www.paraview.org)), `density.npz` (raw arrays for your own scripts) and
  `run.json` (the set-up and run, which `topop run run.json` re-runs).
- **The set-up as a case file** (`export_case`), to re-run later with `topop run` or reopen with
  `load_case`.

Paths must be absolute. An existing file is only replaced if you say so.

**Into a slicer** (PrusaSlicer, Cura, Bambu Studio, ...): load the STL directly, trimmed and lightly
smoothed.

**Into CAD** (Fusion, SolidWorks, Onshape, FreeCAD, ...): the STL is a triangle mesh, not a solid
with faces. Most teams use it as a reference: import it next to the original part and model the
final shape over it with ordinary features. Converting the mesh straight into a solid works in some
tools but gives a heavy, faceted body.

## Where your work is kept

- Loaded parts, projects, runs and the viewer selection live in the data folder, `~/.cache/topop`
  on every system (`C:\Users\<you>\.cache\topop` on Windows). Set `TOPOP_DATA_DIR` to move it; the
  Claude Desktop extension has a **Data folder** setting for it.
- Projects stay there between conversations. In a new chat, say "list my top-op projects" or
  "show the bracket project again".
- The standalone viewer (`topop serve`) and the CLI use the same folder by default, so they see
  the projects Claude made.
- There is no undo. Removing a load, support or zone takes effect at once; Claude can add it again.

## Licence key

top-op is free for non-commercial use. Commercial use (work for a company, client work, parts you
sell) needs a commercial licence; see [PRICING.md](../PRICING.md). To buy one, open a
[GitHub issue](https://github.com/grint0uc/top-op/issues) titled "Commercial license" or contact
[@grint0uc](https://github.com/grint0uc).

Without a key, every feature works. top-op says it is the non-commercial edition in three places:
"non-commercial use" in the header of every STL it exports, the `about` tool, and one line on the
terminal from `topop run` and `topop serve`.

To enter a key you bought (it starts with `TOPOP1.`; line breaks and spaces do not matter), use any
one of these:

- **Claude Desktop extension**: the extension's setting **Commercial licence key (optional)** in
  Claude Desktop's extension settings.
- **Claude Code plugin**: the plugin's `licence_key` option (marked sensitive, so Claude Code keeps
  it in its credential store).
- **Any install, from a terminal**:

  ```
  topop license activate KEY      # KEY can also be a file path, or - to read from stdin
  topop license status            # what this computer has
  topop license deactivate        # remove the stored key
  ```

  If `topop` is not on your PATH, use `uvx --from git+https://github.com/grint0uc/top-op topop
  license activate KEY`.
- **An MCP config**: set the environment variable `TOPOP_LICENSE_KEY`.

The key is checked on your computer. Nothing is sent anywhere. `topop license activate` stores it in
`license.key` in the top-op settings folder:

| system | folder |
|---|---|
| Windows | `%APPDATA%\top-op` |
| macOS | `~/Library/Application Support/top-op` |
| Linux | `$XDG_CONFIG_HOME/top-op`, or `~/.config/top-op` |

`TOPOP_LICENSE_KEY` (and the extension or plugin setting, which fills it) wins over the stored file.
An empty setting falls back to the stored file. Ask Claude "what is top-op's licence status?" to
check: it calls `about`.

| status | meaning |
|---|---|
| `noncommercial` | no key; free for non-commercial use only |
| `valid` | the key covers this version; commercial use is fine |
| `expired` | the subscription ended; renew to keep commercial use |
| `not_covered` | a perpetual key whose update period ended before this version was released. Keep using an earlier version commercially, or renew updates |
| `invalid` | the key is damaged or not a top-op key; copy it again |

top-op keeps working in every case. Only the notice changes.

With a valid key, every STL top-op exports carries your licensee name in its 80-byte header, and
`run.json` / `struts.json` carry it in their `license` field. `topop diagnostics` and the
`diagnostics` tool leave the licensee name and the licence id out, so a bug report never shows them.

## Privacy

Your parts stay on your computer. top-op has no account, no cloud and no telemetry. The viewer
only talks to the local top-op server that serves it. `topop serve` listens only on your own computer (127.0.0.1).

Installing and the first start download top-op and its Python packages (from GitHub and PyPI).
After that, top-op itself makes no network requests, except that `GET /api/about` asks GitHub for
the latest release if you set `TOPOP_UPDATE_CHECK=1`.

Your AI client is a separate matter: what you type, and what top-op's tools return (file paths,
surface lists, numbers), goes to the AI model as part of the conversation, and so does any PNG
from `preview_mesh` or `result_preview`. The geometry the viewer draws goes to your browser from the local
server, not through the chat.

## Glossary

- **Design space**: the space top-op may put material in (B1, the part you give).
- **Keep-in / keep-out zone**: an extra body (B2 and up) that is always solid or always empty.
- **Surface (S#)**: a group of flat or cylindrical faces of the part, or one exact face of a STEP
  file.
- **Force / load (L#)**: a push or pull on a set of surfaces, given as a total vector.
- **Support / fixture (F#)**: surfaces that are held. Each of X, Y, Z can be blocked or free.
- **Roller**: a support with some directions free, so the part can slide along it.
- **Rigid-body motion**: sliding or spinning of the whole part. The supports must prevent all of it.
- **Load case**: a group of forces that act at the same time.
- **Region (R#)**: a piece of the optimized result: a member (bar), a plate (wall), a node (a joint)
  or a blob.
- **Voxel / cell / element**: one small cube of the grid. top-op works on these, not on your
  triangles.
- **Resolution**: the number of cells along the longest side of the part.
- **Volume fraction**: the share of the design space that is kept.
- **Density**: per cell, 0 = empty, 1 = solid.
- **Compliance**: the work done by the forces; lower means stiffer.
- **Von Mises stress**: one number per cell that combines all stress components; compare it with
  the material's yield strength.
- **SIMP**: the method top-op uses (Solid Isotropic Material with Penalization).
- **MCP**: the protocol AI clients use to call tools.
