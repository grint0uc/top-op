Sample projects shipped in the package (served by `GET /api/examples`, opened by
`POST /api/examples/{id}/project`). The meshes and `bracket.json` / `cantilever.json` are copies of
`examples/` (tests/test_examples_route.py checks they stay identical); `beam.json` reuses `cantilever.stl`.
Paths in the JSON files are relative to this directory.
