# top-op user guide

top-op takes a part you already have, keeps the material that carries the loads and removes the
rest. You tell it three things: where the part is held, where it is pushed, and how much material to
keep. It gives back a lighter shape as an STL.

This guide uses the names you see on screen. If something goes wrong, see
[TROUBLESHOOTING.md](TROUBLESHOOTING.md).

- [Start top-op](#start-top-op)
- [The screen](#the-screen)
- [Ten-minute tutorial: the L-bracket sample](#ten-minute-tutorial-the-l-bracket-sample)
- [Your own part, step by step](#your-own-part-step-by-step)
- [Settings in plain words](#settings-in-plain-words)
- [Reading the results](#reading-the-results)
- [Exporting and using the result](#exporting-and-using-the-result)
- [Saving your work](#saving-your-work)
- [Licence key](#licence-key)
- [Privacy](#privacy)
- [Glossary](#glossary)

## Start top-op

- **Desktop app:** open top-op like any other app. It starts its engine in the background and
  opens a window. Closing the window stops the engine. On Linux it opens your web browser instead.
- **Python install:** run `topop serve` and open <http://localhost:8000>, or run `topop app` to get
  the same window as the desktop app.

The first time, a **Welcome to top-op** window opens. It offers three samples, **Import your own
model**, **Open a saved project** and a link to this guide. You can reopen it from
**Help > Welcome and samples** (the **?** button in the title bar).

## The screen

- **Title bar:** project name (click to rename), quick-access buttons, the **Help** menu (?), the
  keyboard-shortcut switch and the light/dark theme switch.
- **Ribbon:** five tabs that follow the workflow: **Model**, **Boundary Conditions**, **Domain**,
  **Optimize**, **Results**. Picking a tab opens that step's settings.
- **Feature tree** (left): Design body, Reference bodies, Loads, Supports, Domain / Mesh, Study
  settings, Material, Results. Click an item to edit it.
- **Job monitor** (left, below the tree): Run and Stop, progress, compliance, volume and stress.
- **Viewport** (centre): the 3D view. The view cube turns it.
- **Property pages** (right): the settings of whatever you picked.
- **Status bar** (bottom): unit system, active tool, grid size, element count, memory estimate,
  iteration, compliance, volume, and the licence badge.

Keyboard shortcuts are in **Help > Keyboard shortcuts**. The main ones: `1` rotate view, `2` pick
faces, `3` paint faces, `4` gizmo, `5` query, `F` fit all, `Esc` clear the selection.

## Ten-minute tutorial: the L-bracket sample

The L-bracket is a wall bracket. Its base plate is bolted down, the top of the wall is pushed
sideways, and a cable slot through the plate must stay open.

1. **Open the sample.** In the Welcome window, click **L-bracket**. (Later: **Model > Samples**.)
   The part loads with one force, one fixture and one keep-out body already set, and the Study page
   opens.
2. **Look at the set-up.** In the feature tree, open **Loads**: "wall outer face (x=0), z>=45".
   Open **Supports**: "plate bottom (facet 0)", fixed in X, Y and Z. Open **Reference bodies**: the
   keep-out box over the slot. Click any item to see it highlighted in the viewport.
3. **Check the grid.** Click **Domain > Voxelize**. The Domain page shows the grid, the cell size,
   the number of active elements, and estimates for memory and time per iteration. This sample uses
   40 elements along the longest side, which is a good draft size.
4. **Run.** Click **Optimize > Run** (or **Run** in the Job monitor). The density updates live in
   the viewport. Compliance should drop quickly and then flatten. The sample stops after 40
   iterations. **Stop** ends a run early and keeps what it has.
5. **Look at the result.** Open the **Results** tab. Move **Density threshold** to see which cells
   count as solid. Click **Result mesh** to build the smooth surface. Tick **Trim to CAD** to cut the
   result to the original outer surfaces, so the bolt face and the wall face stay flat.
6. **Export.** Click **Results > Export > STL**. The file is named after the project, the volume
   kept and the date, for example `L-bracket_30pct_2026-11-30.stl`.

The other two samples are a **Cantilever beam** (clamped at one end, loaded at the tip) and a
**Simply supported beam** (a fixed end, a roller and a load at mid-span).

## Your own part, step by step

### 1. Model: import the part

Click **Model > Import**, or drop a file anywhere on the window. top-op opens **STL, STEP, 3MF, OBJ
and PLY**.

- The part you import is the **design body**: the space the optimizer may fill. Import the largest
  shape the final part may occupy, not the part you already designed.
- Watertight meshes work best. The Design body page shows **Watertight** yes or no.
- **STEP** gives exact faces: holes come in as cylinders with their radius. STEP needs the STEP
  component; the desktop app includes it. If it is missing, export an STL from your CAD instead.
- **Move / rotate** and **Reset pose** under **Design body** place the part. Place it before you
  add forces and fixtures.

### 2. Boundary Conditions: where it is held and where it is pushed

First select faces, then turn the selection into a force or a fixture.

Ways to select (ribbon **Select** group):

- **Pick faces** (`2`): click a face. Shift+click grows it over the flat region around it.
  Ctrl/Cmd+click removes a face.
- **Paint faces** (`3`): drag over faces. Ctrl/Cmd-drag erases.
- **Query** (`5`): select without clicking.
  - **Normal**: every surface face pointing in a direction, within an angle, optionally inside a box.
  - **Plane**: the grid nodes on a plane. Useful when there is no face exactly where you need one.
  - **Facets**: flat (and cylindrical) face groups from the part's facet table, largest first.
  Click **Select** to use the query.
- **Region** (box, sphere, cylinder): everything inside a shape you place with the gizmo.

Then, in the **Define** group:

- **Force**: a load on the selection. Enter the **total** force in X, Y and Z. It is spread over the
  selected area; you do not divide it yourself.
- **Fixture**: a support. Tick the directions that are blocked: **X**, **Y**, **Z**. All three ticked
  is a clamp or a bolted face. Unticked directions may slide; that is a roller.

**Preview nodes** (in **Check**, or on each item's page) shows which grid points the selection really
hits. Use it when a face is small or thin: a selection that hits no grid points cannot carry a load.

Rules that matter:

- The fixtures must hold the part completely still. A single roller lets it slide or spin, and the
  run is refused. One fully fixed face is usually enough.
- Do not put a force on a fixed face. The force goes straight into the support and loads nothing.
- **Load case**: forces with the same case number act together. Forces in different cases are
  separate situations (for example, "pushed left" and "pushed right"). The optimizer finds one shape
  that works for all cases.

### 3. Domain: resolution and keep-in / keep-out

**Domain > Resolution** opens the Resolution page.

- **Elements along longest side**: how fine the grid is. This is the biggest speed knob. Start at
  30-40 for a first look and go to 60-100 for the final run. Time and memory grow roughly with the
  cube of this number.
- **Padding (cells)**: empty cells around the part. Leave it at 1.
- **Voxelize** shows the real grid, cell size h, active elements, **Est. memory** and **Est. time**
  per iteration. A warning appears when the run gets large. Keep to about 150 000 active elements on
  a 16 GB machine.

**Reference bodies** are extra shapes that force material in or out:

- **Keep-out**: no material inside. Use it for bolt access, cable paths, clearance for moving parts.
- **Keep-in**: always solid. Use it for bosses, mounting pads and faces you must keep.

Add one with **Reference STL** (any mesh) or **Keep-out box / sphere / cylinder**, then place it with
the gizmo (`4`; `G` move, `R` rotate, `S` scale) or with the pose fields. Change **Type** on the
Reference body page to switch between keep-in and keep-out. Keep-in and keep-out cells do not count
towards the volume you keep.

### 4. Optimize: settings and Run

**Optimize > Settings** opens the Study page; **Optimize > Material** opens the Material page. The
next section explains each setting. Then click **Run**.

During the run the Job monitor shows the iteration, compliance (C), volume (V) and, when a stress
limit is set, the peak stress and whether the limit is met. One run runs at a time; more runs wait in
a queue.

### 5. Results: look, check, export

See [Reading the results](#reading-the-results) and
[Exporting and using the result](#exporting-and-using-the-result).

## Settings in plain words

Defaults are in brackets. If you are unsure, keep the default.

### Material page

- **Unit system** [mm · N · MPa]: labels only. top-op converts nothing. Your mesh, your forces and E
  must all be in the system you pick. A part modelled in mm with forces in N needs E in MPa.
- **Material**: presets for Steel S235 and S355, Aluminium 6061-T6, Titanium Ti-6Al-4V, PLA, PETG
  and Nylon PA12. Picking one sets E and ν in the chosen unit system. These are typical datasheet
  values; check your supplier's.
- **Young's modulus E** [1]: stiffness. E scales the compliance and the displacements. It does not
  change the shape top-op finds, and it does not change the stress (stress depends on the forces,
  the geometry and ν). With the default of 1, the compliance number has no physical meaning. Pick a
  material to get real compliance values and the safety-factor helper.
- **Poisson's ratio ν** [0.3].

### Study page

**Objective and constraints**

- **Volume fraction** [0.3]: the share of the design body to keep. 0.3 keeps 30 % and removes 70 %.
  0.2-0.4 is the usual range. Lower is lighter but thinner and less stiff.
- **Optimizer** [oc]: oc is fast and fine for most studies. mma handles a stress limit. top-op picks
  mma by itself when you set a stress limit.
- **Stress limit** [off]: a maximum von Mises stress, in the stress unit of the unit system (force
  per length squared, for example MPa = N/mm²). Use it when a stiff shape still has a hot spot. Runs
  with a stress limit take longer. Technical background: [STRESS.md](STRESS.md).
- **Safety factor on yield**: shown when a material preset is picked. It sets the stress limit to
  yield divided by the factor. A factor of 2 on S235 sets the limit to 117.5 MPa.
- **Stress p-norm (final)** [64]: how strictly the peak is tracked. Leave it.
- **Symmetry planes**: mirror the design across a plane through the middle (or at a position you
  type). The result is exactly symmetric. Use it when the part and loads are symmetric and you want
  the result to be too. **Optimize > Symmetry plane** adds one.

**Manufacturing**

- **Overhang build direction** [none]: for 3D printing. The result has no overhang steeper than 45
  degrees when built in this direction. It shapes the part; it does not add support structures.

**SIMP and filter**

- **Penalization p** [3]: pushes cells to be fully solid or empty. Leave it.
- **Filter radius rmin** [2 cells]: the thinnest member. Larger gives fewer, thicker members. It is
  counted in cells, so the same value gives thicker members at a lower resolution.
- **Heaviside projection** [off]: a crisper solid/empty result. It can need more iterations.
- **Continuation** [off]: raises p from 1 to its final value over the first 20 iterations. It can
  avoid a poor early layout.

**Convergence**

- **Max iterations** [100]: the run stops here at the latest. 40-100 is typical.
- **Tolerance** [0.01]: the run stops early when no cell changes by more than this.
- **Move limit** [0.2]: how much a cell may change per iteration. Leave it.
- **Density frame every** [1]: how often the viewport updates.

**Solver** (closed by default): **Linear solver** [auto] and **Precision** [float64]. Leave them.
float32 uses less memory on very large runs.

## Reading the results

- **Density view**: every cell has a density between 0 (empty) and 1 (solid). Cells in between are
  "grey". **Density threshold** sets which cells count as solid in the view and the export [0.5].
- **Von Mises**: colours the cells by stress. Turn it on with **Results > Von Mises**. Use it to find
  hot spots, not as a final stress check: voxel surfaces are stair-stepped, so stresses at sharp
  inner corners and at surfaces come out too high or too low.
- **Compliance (C)**: how much the part gives under the load. Lower means stiffer. It is in force x
  length (for example N·mm). Compare it only between runs with the same part, forces and fixtures.
- **Volume (V)**: the share of material kept. It should end at your volume fraction.
- A good run shows compliance falling and then flattening. If the result looks like scattered
  islands, the fixtures or forces are probably wrong, or the resolution is too low.

top-op gives a **design proposal**, not a certified analysis. Rebuild the shape in CAD and check it
in your usual FE tool before it carries a real load. How accurate the numbers are is documented in
[VALIDATION.md](VALIDATION.md).

## Exporting and using the result

**Results > Export** (and the Export group on the Results page):

- **STL**: the result surface. **Smoothing iterations** rounds off the voxel steps; **Trim to CAD**
  intersects the result with your original part, so mounting faces and holes stay exact. Use both
  for printing.
- **VTI**: density and stress for [ParaView](https://www.paraview.org).
- **NPZ**: the raw density array, for your own scripts.
- **project.json**: the full set-up with the run record, to reopen later, or to re-run with
  `topop run` on the same computer (it refers to the part stored in the data folder).

Exports become available when a run has finished or been stopped.

**Into a slicer** (PrusaSlicer, Cura, Bambu Studio, ...): load the STL directly. Use **Trim to
CAD** and a few smoothing iterations.

**Into CAD** (Fusion, SolidWorks, Onshape, FreeCAD, ...): the STL is a triangle mesh, not a solid with
faces. Most teams use it as a reference: import it next to the original part and model the final
shape over it with ordinary features. Converting the mesh straight into a solid works in some tools
(for example Fusion's mesh-to-BRep, SolidWorks' mesh import as a solid body) but gives a heavy,
faceted body.

## Saving your work

- The GUI keeps the current project in the browser (or the desktop window) between sessions. It
  holds one project at a time. The browser keeps it per address: the desktop app always uses
  port 8737, so it finds the project again; a second copy started while the first runs gets another
  port and starts empty, and so does `topop serve` on a different `--port`.
- **Model > New** clears the project at once. There is no confirmation and no undo. **Delete** and
  **Backspace** remove the active force, fixture or reference body at once, too.
- **Model > Save project.json** saves the set-up to a file. **Model > Open project.json** loads it
  again. If the engine no longer has the part, top-op asks you to re-upload the same file; every
  selection comes back.
- Uploaded parts, projects and runs are stored in the data folder: `~/.cache/topop` on every
  operating system (on Windows, `C:\Users\<you>\.cache\topop`). Set `TOPOP_DATA_DIR` to move it.

## Licence key

top-op is free for non-commercial use. Commercial use (work for a company, client work, parts you
sell) needs a commercial licence; see [PRICING.md](../PRICING.md). To buy one, open a
[GitHub issue](https://github.com/grint0uc/top-op/issues) titled "Commercial license" or contact
[@grint0uc](https://github.com/grint0uc).

Without a key, every feature works. The status bar shows **Non-commercial use**, and the command line
prints one notice line.

To enter a key you bought:

1. Open **Help > About top-op and licence**.
2. Paste the key (it starts with `TOPOP1.`) into **Enter a licence key**. Line breaks and spaces in a
   pasted key do not matter.
3. Click **Activate**.

The status bar then shows your plan and name, for example **Pro · Demo Co**. **Remove licence key**
deletes it from this computer.

From the command line:

```
topop license status            # what this computer has
topop license activate KEY      # KEY can also be a file path, or - to read from stdin
topop license deactivate        # remove the stored key
```

The key is checked on your computer. Nothing is sent anywhere. It is stored in `license.key` in the
top-op settings folder:

| system | folder |
|---|---|
| Windows | `%APPDATA%\top-op` |
| macOS | `~/Library/Application Support/top-op` |
| Linux | `$XDG_CONFIG_HOME/top-op`, or `~/.config/top-op` |

For servers and scripts you can set the key in the environment variable `TOPOP_LICENSE_KEY` instead.
It wins over the stored file.

What the statuses mean (status bar badge, then `topop license status`):

| badge | CLI status | meaning |
|---|---|---|
| Non-commercial use | `noncommercial` | no key; free for non-commercial use only |
| Pro · Demo Co (your plan and name) | `valid` | the key covers this version; commercial use is fine |
| Licence expired | `expired` | the subscription ended; renew to keep commercial use |
| Licence: newer version | `not_covered` | a perpetual key whose update period ended before this version was released. Keep using an earlier version commercially, or renew updates |
| Licence key invalid | `invalid` | the key is damaged or not a top-op key; copy it again |

top-op keeps working in every case. Only the notice changes.

With a valid key, every STL top-op exports (the GUI's STL download, the strut STL, MCP
`export_stl` / `export_files`, `topop run`, `topop struts`) carries your licensee name in its 80-byte
header, and `run.json` / `struts.json` carry it in their `license` field. Without one they say
"non-commercial use". **Copy diagnostics** and `topop diagnostics` leave the licensee name and the
licence id out, so a bug report never shows them.

## Privacy

Your parts never leave your computer. top-op has no account, no cloud and no telemetry. The engine
listens only on your own computer (127.0.0.1).

The one network request: the desktop app asks GitHub whether a newer release exists, so that
**Help > About** can say "Update available". It sends nothing about you or your parts. Set the
environment variable `TOPOP_UPDATE_CHECK=0` to turn it off. `topop serve` does not check unless you
set `TOPOP_UPDATE_CHECK=1`.

## Glossary

- **Design body**: the space top-op may put material in.
- **Reference body**: an extra shape that is a keep-in (always solid) or keep-out (always empty).
- **Force / load**: a push or pull on a set of faces, given as a total vector.
- **Fixture / support**: faces that are held. Each of X, Y, Z can be blocked or free.
- **Roller**: a fixture with some directions free, so the part can slide along it.
- **Rigid-body motion**: sliding or spinning of the whole part. The fixtures must prevent all of it.
- **Load case**: a group of forces that act at the same time.
- **Voxel / cell / element**: one small cube of the grid. top-op works on these, not on your
  triangles.
- **Resolution**: the number of cells along the longest side of the part.
- **Volume fraction**: the share of the design body that is kept.
- **Density**: per cell, 0 = empty, 1 = solid.
- **Compliance**: the work done by the forces; lower means stiffer.
- **Von Mises stress**: one number per cell that combines all stress components; compare it with
  the material's yield strength.
- **SIMP**: the method top-op uses (Solid Isotropic Material with Penalization).
- **Facet**: a group of flat or cylindrical faces of the part, listed in the facet table.
