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

The plugin starts the MCP server with
`uvx --from git+https://github.com/grint0uc/top-op@main topop mcp`, so it needs
[uv](https://docs.astral.sh/uv/) and git on your PATH. The first start downloads Python and the
numeric packages (numpy, scipy, ...); if Claude Code gives up waiting, run that command once in a
terminal (`uvx --from git+https://github.com/grint0uc/top-op@main topop --help`) and restart.

## What you get

- The `top-op` MCP server: every top-op tool (load a mesh, loads, supports, keep-out zones, run,
  stress summary, STL export) plus the numbered viewer, rendered inline in clients that support
  MCP Apps.
- The `topology-optimization` skill, which teaches Claude the workflow: show the model, agree on
  loads and supports by label before adding them, run coarse then fine, discuss result regions,
  export.

Claude Code's terminal does not render inline views. Run `uvx --from
git+https://github.com/grint0uc/top-op@main topop serve` and open http://127.0.0.1:8000 for the
same numbered viewer in your browser.

## Licence

Free for non-commercial use under the PolyForm Noncommercial 1.0.0 licence. For commercial use, buy
a key ([PRICING.md](https://github.com/grint0uc/top-op/blob/main/PRICING.md)) and enter it in the
plugin's settings (`licence_key`), or store it with `topop license activate`. Nothing is blocked
without a key.
