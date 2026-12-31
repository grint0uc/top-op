# Troubleshooting

Find the message you see, or the symptom. Each entry says what it means and what to do. Most
messages reach you through the AI: top-op's tools return them, and Claude (or your MCP client)
passes them on. How to use top-op is in [USER_GUIDE.md](USER_GUIDE.md).

- [Installing and starting](#installing-and-starting)
- [The viewer](#the-viewer)
- [Opening a part](#opening-a-part)
- [The study is not ready to run](#the-study-is-not-ready-to-run)
- [During a run](#during-a-run)
- [The result looks wrong](#the-result-looks-wrong)
- [Projects and files](#projects-and-files)
- [Licence key](#licence-key)
- [Reporting a problem](#reporting-a-problem)

## Installing and starting

### Claude Code plugin: the tools do not show up, or the server "failed to start"

The plugin needs no uv, git or Python of yours: its launcher (`scripts/topop-mcp.sh`) installs
top-op with a Python of its own into the plugin's data folder,
`~/.claude/plugins/data/top-op-top-op/` (Windows: under `%USERPROFILE%\.claude\plugins\data\`).
It needs `sh`, `curl` or `wget`, and `tar`. On Windows, `sh` comes with
[Git for Windows](https://git-scm.com/download/win); put its `bin` folder
(`C:\Program Files\Git\bin`) on PATH and restart Claude Code.

- The first start downloads about 600 MB (Python, numpy, scipy and the rest) and can take a few
  minutes. If Claude Code gives up waiting, reconnect the server in `/mcp` (or restart Claude
  Code); each try keeps what already finished downloading.
- The launcher's messages are in Claude Code's MCP log (`claude --debug`, or `/mcp` and the
  server's details). Background updates write `last-update.log` in the data folder.
- To start from scratch, quit Claude Code, delete the data folder and start again. Your projects
  are not in it (they are in `~/.cache/topop`).

### Claude Code plugin: it runs an old version (a tool the guide mentions is missing)

The launcher checks for a new top-op at most once a day, installs it in the background next to the
old copy, and switches at the start after that, only if the new copy imports and runs. The folder
in use is named in the `current` file of the data folder. To check for an update now, delete the
`last-attempt` file there (or start Claude Code with `TOPOP_REFRESH_MINUTES=0`), restart Claude
Code, wait until `last-update.log` says "refresh done", and restart once more.

The plugin installs the dependency versions top-op is tested with. If that fails (a very new
top-op with an older plugin), it installs the newest versions instead and says so in the log.

### Other MCP clients (`uvx ... topop mcp`): the tools do not show up

Check, in a terminal:

1. `uv --version`. If it is missing, install [uv](https://docs.astral.sh/uv/) and restart your AI
   client (it reads PATH when it starts).
2. `uvx --from git+https://github.com/grint0uc/top-op topop --help` (needs `git`). This downloads
   and caches everything, so the next start from your AI client is fast. Any error here is the
   real cause. Some clients stop waiting for an MCP server after a while: run this once, then
   restart the client. To get the newest top-op, add `--refresh` once.

### Claude Desktop: the extension installs but does not start

The extension runs `uv run --directory <extension folder> --no-dev --frozen topop mcp`. Claude
Desktop's documentation does not say that it provides `uv` itself, so install
[uv](https://docs.astral.sh/uv/) and restart Claude Desktop. The extension also needs the network
on its first start. Claude Desktop warns that the extension is not signed; that is expected.

### "STEP import needs OpenCascade: run `uv sync --extra step` ..."

This copy of top-op has no STEP component. The Claude Desktop extension and the Claude Code plugin
never include it (it is about 1 GB installed). Either export an STL (or OBJ, 3MF) from your CAD, or
run the server with the extra: in an MCP config, `"args": ["--from", "topop[step] @
git+https://github.com/grint0uc/top-op", "topop", "mcp"]`; in a clone, `uv sync --extra step`.

### "this OpenCascade (cadquery-ocp 8...) is not supported ..."

STEP import works with cadquery-ocp 7.8 and 7.9, not 8. A current top-op asks for `<8` by itself;
an environment set up by hand may still have 8. Install `"cadquery-ocp>=7.8,<8"` there, or
reinstall `topop[step]`.

## The viewer

### No browser tab opens, only a list of surfaces

`show_model` opens the viewer in your default browser once per project. If nothing opened (a headless
machine, a remote session, or `TOPOP_NO_BROWSER=1`), open the link the AI gives you, or
<http://127.0.0.1:8000>. Everything also works from the text list.

### "top-op viewer is not built"

The viewer page `topop/server/viewer/index.html` is missing from this copy (usually a clone where
it was deleted or not yet rebuilt). Run `make build` (or `cd web && npm ci && npm run build`). The
AI can still work with the numbered entities from the text.

### "Could not reach the top-op server: ..."

The viewer page is open but the server behind it stopped (the AI client was closed or restarted the
MCP server). Ask the AI to show the model again (`show_model`), which starts the server and gives a
fresh link.

### "Waiting for the model…" does not go away

The viewer could not load the model from the server. Press reload, or ask the AI to call
`show_model` again.

### "No projects yet. Ask the AI to load a model ..."

The viewer found no projects in its data folder. Either the AI has not loaded a part
yet, or `topop serve` and the MCP server use different data folders. Both use `~/.cache/topop`
unless `TOPOP_DATA_DIR` is set. In the Claude Desktop extension, the **Data folder** setting sets
it. Make both point at the same folder.

### The link the AI gives does not open, or opens the wrong port

The MCP server serves the viewer itself, at port 8000 or the port in `TOPOP_PORT` (the **Viewer
port** setting of the Claude Code plugin and of the Claude Desktop extension). If another program
holds that port, it moves to the next free one (up to 19 further) and the link names that port. It
reuses a top-op already answering on the port only when it is the same version with the same data
folder. If the link still does not open, ask the AI to call `show_model` again: the server lives
as long as the AI client's MCP server.

### `topop serve`: "address already in use"

Another program, or another top-op, already uses port 8000. Use another port:
`topop serve --port 8001`.

### "Invalid host header" or "cross-site request refused" from `topop serve`

top-op answers only requests addressed to your own computer, and refuses changes requested by pages
of other sites. Open it at `http://127.0.0.1:<port>`
or `http://localhost:<port>`. If you run `topop serve --host 0.0.0.0` to use it from another
machine, list the host names that clients use in `TOPOP_ALLOWED_HOSTS` (comma-separated).

### The AI does not see what I clicked

Say so: "I selected them in the viewer". The AI then calls `get_selection`. The selection is saved
per project, so it must be the project the AI is working on. Clicks in an old viewer of another
project go to that project.

### The AI says some selected labels are stale

A pick follows its entity when labels shift (the AI sees the new label), so a pick is only stale when
its entity is gone: the load or support was removed, the design mesh was replaced, or a new run
numbered its own regions. Click again in the current viewer.

### The viewer does not show a change the AI made

The viewer checks every few seconds for changes (loads, supports, zones, new runs, selections) and
shows them without a reload, keeping the camera. During a running optimization it waits and catches up
when the run ends. If a change still does not appear after about 5 s, the page may have lost its
connection to the server: press the reload button (circular arrow) or ask the AI to show the model
again.

### "Simplified for display: ..."

The part or result has too many triangles to send to the viewer in one go, so it was thinned out
for display. The study and the numbers are not affected. Small surfaces can lose their colour patch
in a heavily simplified view; their labels still exist in the list.

### No R# labels after a run

Regions appear once a run has finished: the viewer loads a newly finished run by itself within a
few seconds. If they still do not appear, press reload or ask the AI to show the model with that run.
A run that produced no solid (everything below the density threshold) has no regions.

## Opening a part

### "mesh file not found: ..." or "mesh file is a folder, not a mesh file: ..."

The path is wrong, relative, or names a folder; the message shows the full path top-op looked at.
The top-op server does not run in your folder, so give the full path of the file, for example
`/home/me/parts/bracket.stl` or `C:\Users\me\parts\bracket.stl`.

### The file type is not accepted, or it holds no triangles

top-op opens STL, OBJ, 3MF and PLY (and STEP with the STEP component). If the file is empty,
damaged or not a mesh, export it again from your CAD. Binary STL works best.

### "this 3MF unpacks to N MB, above the M MB limit ..." or "this 3MF is compressed N:1 ..."

3MF files are zip archives, and reading one takes about 35 times its unpacked size in memory. So a
3MF that unpacks to more than the run memory cap / 40 (100 MB with a 4 GB cap; the cap is half the
RAM, or `TOPOP_MEMORY_CAP_GB`), or is compressed more than 200:1 (real meshes are far below
that), is refused before it is read, so a broken or hostile file cannot fill the memory. Export
the part again (binary STL is smallest), or raise the size limit with `TOPOP_MAX_UNPACKED_MB`.

### `load_mesh` says the mesh is not watertight

The mesh has holes or open edges. top-op still voxelizes it, but thin walls or gaps can come out
wrong, and **trim to CAD** will not work. Repair the mesh in your CAD or a mesh tool, or export it
again as a closed solid.

### A face I care about is part of one big surface

Mesh files (STL and friends) are split into surfaces by angle, so a freeform area can come out as
one large `other` surface. Describe the part you mean ("the top 10 mm of the wall", "faces pointing
up near the hole"); the AI can select by direction, plane or region. A STEP file gives exact faces.

## The study is not ready to run

`run` checks the set-up first. Engine messages count loads and supports from 0, so "load 0" is L1
and "support 1" is F2.

### "project is not runnable: no loads defined" / "no supports defined"

A study needs at least one load and one support. Point at the surfaces and say what happens there.

### "... supports leave N rigid-body mode(s) free ..."

The supports leave the part free to slide or spin as a whole. Typical causes: only one direction
fixed on a single support, or a support on a single line of nodes. Fix X, Y and Z on one surface,
or add a second support elsewhere.

### "support N fixes no DOF" / "supports fix no DOF"

A support has X, Y and Z all free. Ask for at least one direction to be fixed.

### "load N resolves to zero nodes" / "support N resolves to zero nodes"

The selection hits no grid point: it lies outside the design space, or is smaller than one grid
cell. The AI's `voxel_stats` shows how many grid points each load and support hits. Select a larger
area, or raise the resolution.

### "... has nodes not attached to active elements"

Part of the selection lies where there is no material (outside the part, or inside a keep-out
zone). Select differently, or move the keep-out zone away from it.

### "no free design elements (everything is passive)"

Keep-in and keep-out zones cover the whole part, so nothing is left to optimize. Make a zone
smaller or remove one ("remove B3").

### "load case N acts only on fixed DOFs (nothing loads the part)" / "load case N has zero total force"

The forces of that load case sit only on fixed surfaces, so they go straight into the support, or
they add up to zero (a moment counts, so a pure torque is fine). Move the force away from the
support, or free that direction on the support.

### `add_load` answers with an "error" ("bearing distribution needs a cylindrical hole ...", "... cannot carry a moment ...")

The load is stored, but it cannot be applied, and `run` refuses it. Typical causes: a `bearing`
load on a surface that is not a hole, or with a force along the hole axis (use `area` for an axial
push); a moment (or a remote `point`) on a single node or on one row of nodes. Remove the load and
add it again with another surface or distribution.

### "symmetry y: load case N (L2) is not mirror-symmetric ..." and other symmetry warnings

With a symmetry plane, `voxel_stats` checks the set-up against it. A load case whose mirror image
is neither the same nor the opposite force of some case, supports without a mirror image (named by
F#), an asymmetric part and keep-in / keep-out zones (named by B#) give a warning. The result is
mirror-symmetric anyway, so it is a compromise. A keep-in that is "not mirror-symmetric by one voxel
layer" has a face on cell centres; the run makes the mirror cells solid too. Move the zone by half a
cell, or accept it.

### "stiffness matrix is singular or badly conditioned: check supports"

The equations could not be solved. This almost always means the supports are too weak, even if the
check above passed. Fix more directions or add another support.

### "... GB to voxelize, above the N GB memory cap; ..." (or a run refused for memory)

The run would need more memory than top-op allows itself, so it is refused before it starts. The
cap is half of the computer's RAM (at least 2 GB); the message says where it came from. Ask for a
lower resolution (the message often suggests a value that fits) or float32 precision. To allow
more, set `TOPOP_MEMORY_CAP_GB` in the MCP server's environment and restart the AI client; above
about 70% of the RAM the computer will start swapping.

### "rmin N is too large: it is in voxels ..."

The filter radius `rmin` counts element widths, not millimetres. Typical values are 1.5 to 3; the
limit is 50.

### "load L1: force ... is out of range" / "point ... is far outside the part"

A load's numbers cannot be meant: a component above 1e100, or a load point millions of part sizes
away. Give the force in the mesh's units and the point on or near the part.

### "N runs are already queued (TOPOP_MAX_QUEUED=4); ..."

One server process runs one study at a time and lets 4 more wait. Wait for one to finish. The limit
can be raised with `TOPOP_MAX_QUEUED`, but every waiting run holds memory.

### "invalid input: ..."

A value is out of range or misspelt, for example a volume fraction of 1 or more. The text names the
field. The AI normally fixes this by itself.

## During a run

### The run is very slow

Time per iteration grows roughly with the cube of the resolution. Ask for `voxel_stats` before a
fine run: `est_sec_per_iter` and `est_total_s` (the whole run at the iteration limit) count load
cases, a stress limit (about x2), overhang, projection, slender parts and low volume fractions, for
an otherwise idle computer; other programs slow it down. Do a first run at 30-40 elements along the
longest side; halving the resolution cuts the time about 6x. The AI's `run` call waits until the
run ends.

### "out of memory: ..."

The computer ran out of memory during the run. Lower the resolution and run again. Close other large
programs. Keep to about 150 000 active elements on a 16 GB machine. Precision float32 saves some
memory.

### The run stops early

It stops as "converged" when no cell changes by more than the tolerance (0.01), or when the
compliance has stayed within 0.1 % over the last 10 iterations (the objective plateau; the message
says how many cells still move), or at the iteration limit. If the result still looks unfinished,
ask for more iterations or a lower tolerance.

### "stopped at max_iter=N; projection unfinished (beta=16 of 64)"

With Heaviside projection the projection sharpens in six steps that finish by about 70 % of the
iteration limit, at iteration 61 at the earliest. The run was too short for that: ask for more
iterations (at least about 80), or turn the projection off.

### With a stress limit, the peak stress ends above the limit

The limit is applied to a smoothed (p-norm) peak, not to every single cell, so the real peak can end
a little above it. Sharp inner corners overshoot most. Keep a margin. Details in
[STRESS.md](STRESS.md) and [VALIDATION.md](VALIDATION.md).

## The result looks wrong

### Islands of material that do not connect

Usually the supports or loads are not where you think. Look at the arrows and pins in the viewer,
and the node counts in `voxel_stats`. Also try a higher resolution, a larger filter radius, or more
iterations. The run's `checks` and warnings name what is loose: "keep-in B3 is a separate body not
connected to the part", "the part has N separate bodies besides the main one", "L2: no solid element
... touches any of its nodes". A keep-in with no load or support on it floats unless the part grows
to it; connect it, or remove it.

### "N sealed cavities ... export_stl(fill_cavities=true) fills them"

The result encloses empty space (a trap for resin or powder). Export with fill cavities. Cavities in
keep-out space stay empty.

### Thin features are missing

Anything thinner than about two grid cells disappears in the grid. Raise the resolution. Use a
keep-in zone (or `thicken_region` on a result member) for features you must keep.

### Stair-stepped surfaces

top-op works on a grid of cubes. Exports are trimmed to CAD by default when the part is watertight,
so faces the material reaches are exact; ask for smoothing for the rest. Higher resolution gives
smoother results.

### The regions do not look like the members I see

Regions come from a curve skeleton of the voxel result. They suit bar-like results; flat walls come
out as plates (length x width, wall thickness). Spongy or lattice-like results split into many short
pieces, and lengths can be off by about one cell. Keep-in zones are not regions. Point at the region
in the viewer to see what it covers.

### Hot spots in the stress at corners and edges

Grid stresses are unreliable at surfaces and sharp corners. A peak on a load or support
(`result_stress_summary` `at_bc: true`) comes from the point-like fixture; read `max_excluding_bc`. Use them to compare areas, not to sign
off a part. Check the final design in a proper FE tool.

### The compliance number is huge or tiny

Compliance scales with 1 / E. With the default E = 1 it has no physical meaning. Give the material's
E in your unit system. Compare compliance only between runs with the same set-up.

### The result is not symmetric although the part is

Small numerical differences break symmetry. Ask for a symmetry plane, and check the symmetry
warnings of `voxel_stats` (a keep-in with a face on cell centres is one layer short on one side).

## Projects and files

### The AI cannot find a project or run any more ("... not found")

The data folder was cleared, or the server uses a different one (`TOPOP_DATA_DIR`, or the extension's
**Data folder** setting). Load the part again, or `load_case` a case file you exported.

### An export fails: "... must be absolute" / "already exists; pass overwrite=true"

Export paths must be absolute and end in `.stl` (or `.json` for a case file). An existing file is
only replaced when you say so.

### Where are my files?

- Loaded parts, projects, runs and the viewer selection: the data folder, `~/.cache/topop` on every
  system (`C:\Users\<you>\.cache\topop` on Windows). Set `TOPOP_DATA_DIR` to move it.
- Licence key: `license.key` in the settings folder (see [USER_GUIDE.md](USER_GUIDE.md#licence-key)).
- Exports: wherever you told the AI to write them.

## Licence key

top-op never blocks a feature because of the licence. These messages only change the notice.

### "invalid licence key: this is not a top-op licence key"

What you entered is not a key. A key starts with `TOPOP1.` and has two dots. Copy the whole key again.

### "invalid licence key: the licence key is damaged" / "the licence key signature does not verify"

Part of the key is missing or changed. Copy it again from the e-mail or invoice, all of it. Line
breaks and spaces do not matter.

### "invalid licence key: this build of top-op has no licence public key configured"

Your copy was built without the key-checking data, so no key can be verified. Install from the
official GitHub repository or release.

### "licence format version ... is not supported by top-op ...; update top-op"

The key is newer than your top-op. Update top-op (for uvx installs:
`uvx --refresh --from git+https://github.com/grint0uc/top-op topop --help`).

### "... expired on DATE; renew it to keep commercial use"

Your subscription ended. Renew it (see [PRICING.md](../PRICING.md)) and enter the new key.

### "... the key covers versions released up to DATE"

You have a perpetual licence, and this version was released after your update period ended. Keep
using an older version commercially (pin it with `@vX.Y.Z` in the git URL), or renew updates.

### The key is activated, but the status still shows something else

`TOPOP_LICENSE_KEY` wins over the stored key. The Claude Desktop extension and the Claude Code
plugin fill that variable from their licence-key setting; an empty setting falls back to the stored
key. Clear the setting or the variable, or put the new key there. `topop license status` shows where
the key comes from (`key from`).

## Reporting a problem

1. Ask the AI to run the `diagnostics` tool, or run `topop diagnostics` (`--json` for the raw data).
   It lists versions, operating system, thread settings, STEP support and licence plan and status.
   It never includes the key, the licensee name or the licence id, and your home folder is shown as
   `~`.
2. Open an issue at <https://github.com/grint0uc/top-op/issues>.
3. Paste the diagnostics, say which AI client and version you use, what you asked and what happened,
   and attach the part or an exported case file if you can share it.

`topop license status --json` and the `--help` of each command are useful too (`license status`
does show the licensee: it is for you, not for a public issue).
