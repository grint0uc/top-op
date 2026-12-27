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
`bin/topop-mcp.sh`, which uses [uv](https://docs.astral.sh/uv/) if you have it and otherwise
downloads a pinned, checksum-verified copy into the plugin's data folder. The first start then
downloads top-op's source (from GitHub, as an archive), its own Python and the numeric packages
(numpy, scipy, ...): about 400 MB on disk, kept in the plugin's data folder and removed with the
plugin (with your own uv they go to uv's usual cache). Later starts are offline; the launcher
checks GitHub for a newer top-op at most once a day and starts from the installed copy when there
is no network.

If Claude Code gives up waiting on the first start, reconnect the server in `/mcp` (or restart
Claude Code): each try keeps what already finished downloading.

Needs `sh`, `curl` or `wget`, and `tar`, which macOS and Linux have. On Windows the plugin needs
Git for Windows (Git Bash) for `sh`; without it, register the server yourself as in the
[main README](https://github.com/grint0uc/top-op#claude-code). The launcher has been run on Linux;
CI runs it on Linux, macOS and Windows.

## What you get

- The `top-op` MCP server: every top-op tool (load a mesh, loads, supports, keep-out zones, run,
  stress summary, STL export) plus the numbered viewer, which `show_model` opens in your browser.
- The `topology-optimization` skill, which teaches Claude the workflow: show the model, agree on
  loads and supports by label before adding them, run coarse then fine, discuss result regions,
  export.

The viewer is served by the MCP server itself at http://127.0.0.1:8000 (set `TOPOP_NO_BROWSER=1` to stop
the automatic browser open). Click entities, then say "use my selection" in the chat.

## Licence

Free for non-commercial use under the PolyForm Noncommercial 1.0.0 licence. For commercial use, buy
a key ([PRICING.md](https://github.com/grint0uc/top-op/blob/main/PRICING.md)) and enter it in the
plugin's settings (`licence_key`), or store it with `topop license activate`. Nothing is blocked
without a key.
