# Troubleshooting

Find the message you see, or the symptom. Each entry says what it means and what to do. How to use
top-op is in [USER_GUIDE.md](USER_GUIDE.md).

- [Starting top-op](#starting-top-op)
- [Importing a part](#importing-a-part)
- [The study is not ready to run](#the-study-is-not-ready-to-run)
- [During a run](#during-a-run)
- [The result looks wrong](#the-result-looks-wrong)
- [Projects and files](#projects-and-files)
- [Licence key](#licence-key)
- [Reporting a problem](#reporting-a-problem)

## Starting top-op

### macOS: "top-op cannot be opened because Apple cannot check it for malicious software"

The build you downloaded is not signed by Apple. Open it once like this:

1. In Finder, right-click (or Control-click) **top-op** in Applications and choose **Open**.
2. Click **Open** in the dialog.

If there is no Open button: **System Settings > Privacy & Security**, scroll down, click **Open
Anyway**. Or in Terminal: `xattr -dr com.apple.quarantine /Applications/top-op.app`.

The macOS build is for Apple silicon (M1 and later). On an Intel Mac, use the Python install in the
[README](../README.md#power-users-python-install).

### Windows: "Windows protected your PC"

SmartScreen warns about apps it has not seen often. Click **More info**, then **Run anyway**.

Unpack the whole `.zip` first, then run `top-op\top-op.exe`. Running it from inside the zip fails.

### Windows: nothing appears, but top-op is running

The window needs the Microsoft Edge WebView2 runtime, which Windows 10 and 11 normally have. Without
it, top-op opens your web browser instead and keeps running in the background. Closing the browser
tab does not stop it. Stop it in Task Manager (end **top-op**), install the WebView2 runtime from
Microsoft, and start again. What happened is written to `desktop.log` in the data folder
(`C:\Users\<you>\.cache\topop`).

### Linux: the app opens my browser, not a window

That is expected. The Linux build has no native window. Use top-op in the browser tab it opens.
Start it from a terminal (`./top-op/top-op`) and press Ctrl+C there to stop it.

### Linux: "version `GLIBC_2.39' not found"

The Linux build needs glibc 2.39 or newer (Ubuntu 24.04 or newer, or a distribution of the same age).
On older systems, use the Python install.

### "Lost connection to the top-op engine. Is it still running?"

The GUI cannot reach the engine. In the desktop app, the engine stops when you close the window:
start top-op again. With `topop serve`, check the terminal: the server may have stopped or crashed.
Then click **Retry**.

### `topop serve`: "address already in use"

Another program, or another top-op, already uses port 8000. Use a different port:
`topop serve --port 8001`, then open <http://localhost:8001>. `topop app` uses port 8737, or a free port when 8737 is busy (a second copy of the app then starts
with fresh GUI settings, because the browser keeps them per port).

### "Request refused: top-op only accepts requests from this computer"

top-op answers only pages served from your own computer. Open it at `http://localhost:<port>` or
`http://127.0.0.1:<port>`, not through another site. If you run `topop serve --host 0.0.0.0` to use it
from another machine, list the host names that clients use in `TOPOP_ALLOWED_HOSTS` (comma-separated).

## Importing a part

### "top-op opens STL, STEP, 3MF, OBJ and PLY files"

The file type is not supported. Export one of those from your CAD. Binary STL or STEP work best.

### "The file holds no triangles top-op can read"

The file is empty, damaged, or not really a mesh. Export it again from your CAD and retry.

### "STEP support is not installed in this copy of top-op"

Your copy was installed without the STEP component. Either export an STL from your CAD, or use the
desktop app (it includes STEP), or add STEP to a Python install:
`uv tool install "topop[step] @ git+https://github.com/grint0uc/top-op"`, or `uv sync --extra step`
in a clone.

### "The file is too large for top-op to accept"

Uploads are limited to 200 MB. Simplify the mesh in your CAD (coarser tessellation), or raise the
limit before starting top-op: `TOPOP_MAX_UPLOAD_MB=500`.

### The part imports, but the Design body page says Watertight: no

The mesh has holes or open edges. top-op still voxelizes it, but thin walls or gaps can come out
wrong. Repair the mesh in your CAD or a mesh tool, or export it again as a closed solid.

## The study is not ready to run

When you click **Run**, top-op checks the set-up first. The message names your own forces and
fixtures ("Force 1", "Fixture 1", or the name you gave them).

### "There is no force yet" / "There is no fixture yet"

Select faces, then **Boundary Conditions > Force** or **Boundary Conditions > Fixture**. A study needs
at least one of each.

### "The fixtures do not hold the part still: it can still slide or spin"

The fixtures leave the part free to move as a whole. Typical causes: only one direction ticked on a
single fixture, or a fixture on a single line of nodes. Tick **X**, **Y** and **Z** on one fixture, or
add a second fixture somewhere else. The CLI says the same thing as "supports leave N rigid-body
mode(s) free".

### "Fixture N blocks no direction"

The fixture has X, Y and Z all unticked. Tick at least one.

### "Force N (or Fixture N) touches no grid nodes"

The selected faces lie outside the design space, or the region is smaller than one grid cell. Use
**Preview nodes** to see what it hits. Reselect it, or raise the resolution
(**Domain > Resolution**).

### "... reaches into empty space (outside the part or inside a keep-out body)"

Part of the selection is in a place with no material. Reselect it, or move the keep-out body away
from it.

### "Nothing is left to optimize: keep-in bodies cover the whole part"

Keep-in bodies fill the entire design body. Make them smaller or remove one.

### "Load case N has no force"

All forces in that case are zero. Enter a non-zero X, Y or Z value.

### "Load case N pushes only where the part is fixed, so nothing is loaded"

The force sits on fixed faces, so it goes straight into the support. Move the force away from the
fixture, or free that direction on the fixture.

### "The solver could not find a stable answer: the part is not held still"

The stiffness matrix could not be solved. This almost always means the fixtures are too weak, even
if the check above passed. Tick more directions or add another fixture.

### A message about the grid or memory: "... above the 6.0 GB memory cap; lower ..."

The run would need more than 6 GB, so it is refused before it starts. Lower **Elements along longest
side** on the Domain page. The message often suggests a value that fits.

### "N runs are already queued"

top-op runs one study at a time and lets 4 more wait. Wait for one to finish, or stop one. The
limit can be raised with `TOPOP_MAX_QUEUED`, but every waiting run holds memory.

### A field error, for example "Volume to keep (volume fraction) must be less than 1"

A value is out of range. Fix the field it names. Click **Details** to see the original message.

## During a run

### The run is very slow

Time per iteration grows roughly with the cube of the resolution. Check **Est. time** on the Domain
page before you run. Do a first run at 30-40 elements along the longest side, then go finer. A stress
limit and many load cases make each iteration slower.

### "The run ran out of memory"

The computer ran out of memory during the run. Lower the resolution (**Domain > Resolution**) and run
again. Close other large programs. Keep to about 150 000 active elements on a 16 GB machine.
**Precision: float32** on the Study page (Solver group) saves some memory.

### The run stops early

It stops when no cell changes by more than **Tolerance** (0.01), or at **Max iterations**. If the
result still looks unfinished, lower the tolerance or raise the iterations.

### With a stress limit, the peak stress ends above the limit

The limit is applied to a smoothed (p-norm) peak, not to every single cell, so the real peak can end
a little above it. Sharp inner corners overshoot most. Keep a margin. Details in
[STRESS.md](STRESS.md) and [VALIDATION.md](VALIDATION.md).

## The result looks wrong

### Islands of material that do not connect

Usually the fixtures or forces are not where you think. Check them with **Preview nodes**. Also try a
higher resolution, a larger **Filter radius rmin**, or more iterations.

### Thin features are missing

Anything thinner than about two grid cells disappears in the grid. Raise the resolution. Use a
keep-in body for features you must keep.

### Stair-stepped surfaces

top-op works on a grid of cubes. Raise **Smoothing iterations** and tick **Trim to CAD** before
exporting the STL. Higher resolution gives smoother results.

### Hot spots in the von Mises view at corners and edges

Grid stresses are unreliable at surfaces and sharp corners. Use the view to compare areas, not to
sign off a part. Check the final design in a proper FE tool.

### The compliance number is huge or tiny

Compliance scales with 1 / E. With the default E = 1 it has no physical meaning. Pick a material on
the Material page. Compare compliance only between runs with the same set-up.

### The result is not symmetric although the part is

Small numerical differences break symmetry. Add a symmetry plane (**Optimize > Symmetry plane**).

## Projects and files

### "The project's geometry is not loaded. Re-upload ..."

You opened a project.json whose part the engine no longer has (another computer, or a cleared data
folder). Click **Fetch from server** first. If that fails, re-upload the same file; every selection
comes back.

### "The top-op engine does not have this mesh / project / run any more"

The data folder was cleared, or the GUI is talking to a different engine. Re-import the part or
reopen the project.json.

### I clicked New and lost my set-up

**New** has no confirmation and no undo. Save with **Model > Save project.json** before trying
something new.

### Where are my files?

- Uploaded parts, projects and runs: the data folder, `~/.cache/topop` on every system
  (`C:\Users\<you>\.cache\topop` on Windows). Set `TOPOP_DATA_DIR` to move it.
- Licence key: `license.key` in the settings folder (see [USER_GUIDE.md](USER_GUIDE.md#licence-key)).
- Exports: wherever your browser or the desktop window saves downloads.

## Licence key

top-op never blocks a feature because of the licence. These messages only change the notice.

### "invalid licence key: this is not a top-op licence key"

What you pasted is not a key. A key starts with `TOPOP1.` and has two dots. Copy the whole key again.

### "invalid licence key: the licence key is damaged" / "the licence key signature does not verify"

Part of the key is missing or changed. Copy it again from the e-mail or invoice, all of it. Line
breaks and spaces do not matter.

### "invalid licence key: this build of top-op has no licence public key configured"

Your copy was built without the key-checking data, so no key can be verified. Install an official
release from GitHub Releases.

### "licence format version ... is not supported by top-op ...; update top-op"

The key is newer than your top-op. Update top-op.

### "... expired on DATE; renew it to keep commercial use"

Your subscription ended. Renew it (see [PRICING.md](../PRICING.md)) and activate the new key.

### "... the key covers versions released up to DATE"

You have a perpetual licence, and this version was released after your update period ended. Keep
using an older version commercially, or renew updates.

### The key is activated, but status still shows something else

If the environment variable `TOPOP_LICENSE_KEY` is set, it wins over the stored key. Remove it, or put
the new key there. `topop license status` shows where the key comes from (`key from`).

## Reporting a problem

1. Open **Help > About top-op and licence** and click **Copy diagnostics**. It copies versions,
   operating system, thread settings and licence plan and status. It never includes the key, the
   licensee name or the licence id, and your home folder is shown as `~`. Without the GUI, run
   `topop diagnostics` (the same JSON) or call the MCP tool `diagnostics`.
2. Click **Report a problem**, or open an issue at <https://github.com/grint0uc/top-op/issues>.
3. Paste the diagnostics, say what you did, and attach the part or the project.json if you can share
   it.

From the command line, `topop license status --json` and the `--help` of each command are useful too
(`license status` does show the licensee: it is for you, not for a public issue).
The desktop app writes its log to `desktop.log` in the data folder.
