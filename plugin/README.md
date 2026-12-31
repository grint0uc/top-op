# top-op plugin for Claude Code

3D topology optimisation from the chat. Open an STL, 3MF or OBJ part, point at numbered surfaces
(S1, S2, ...), bodies and zones (B1, ...), loads (L1, ...), supports (F1, ...) and result regions
(R1, ...), and let Claude set up the problem, optimise it on your machine and export an STL.

## Install

```
/plugin marketplace add grint0uc/top-op
/plugin install top-op@top-op
```

On Claude Code 2.1.275 or later this also works in one step:
`/plugin install top-op --marketplace grint0uc/top-op`.

Nothing else to install: no Python, no uv, no git. The plugin starts the server with
`scripts/topop-mcp.sh`, which uses [uv](https://docs.astral.sh/uv/) if you have it and otherwise
downloads a pinned, checksum-verified copy into the plugin's data folder. The first start then
installs top-op from its GitHub source archive with a Python of its own (whatever your uv settings
say) and the numeric packages (numpy, scipy, ...): about 600 MB on disk, kept in the plugin's data folder and removed with the
plugin (with your own uv, its package cache stays where your uv keeps it). It installs the
dependency versions top-op's tests run with (`constraints.txt`, from `uv.lock`) on Python 3.13, and
uses a new install only once it imports top-op's server and numeric stack. Later starts run the
installed copy directly, with no network. At most once a day the launcher checks GitHub in the
background; when top-op changed, it installs the new version next to the old one (about 40 MB
more until the old copy is deleted) and switches at the next start, only if the new one runs.

If Claude Code gives up waiting on the first start, reconnect the server in `/mcp` (or restart
Claude Code): each try keeps what already finished downloading. Data folder, update log and how to
reset: [TROUBLESHOOTING](https://github.com/grint0uc/top-op/blob/main/docs/TROUBLESHOOTING.md#installing-and-starting).

Needs `sh`, `curl` or `wget`, and `tar`, which macOS and Linux have. Windows has no `sh` of its
own: install [Git for Windows](https://git-scm.com/download/win) and put its `bin` folder
(`C:\Program Files\Git\bin`) on your PATH, which its default install does not do (it adds only
`Git\cmd`), then restart Claude Code. Or register the server yourself as in the
[main README](https://github.com/grint0uc/top-op#claude-code-plugin).

## What you get

- The `top-op` MCP server: every top-op tool (load a mesh, loads, supports, keep-out zones, run,
  stress summary, STL export) plus the numbered viewer, which `show_model` opens in your browser.
- The `topology-optimization` skill, which teaches Claude the workflow: show the model, agree on
  loads and supports by label before adding them, run coarse then fine, discuss result regions,
  export.

The viewer is served by the MCP server itself at http://127.0.0.1:8000, or the next free port if
another program holds it (the `viewer_port` setting changes the first port tried; set
`TOPOP_NO_BROWSER=1` to stop the automatic browser open). Click entities, then say "use my selection" in the chat.

## Licence

Free for non-commercial use under the PolyForm Noncommercial 1.0.0 licence. For commercial use, buy
a key ([PRICING.md](https://github.com/grint0uc/top-op/blob/main/PRICING.md)) and enter it in the
plugin's settings (`licence_key`), or store it with `topop license activate`. Nothing is blocked
without a key.
