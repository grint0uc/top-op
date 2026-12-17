"""Generate examples/cantilever.stl, bracket.stl, bracket_bosses.stl, bracket_eye.stl and bracket.step
(units: mm, min corner at origin).

bracket_bosses.stl (rings around the two bolt holes next to the wall) and bracket_eye.stl (ring around the wall's pin
hole) are the keep-in zones of the bracket case: the interfaces that must stay solid.

bracket.step is the same part as bracket.stl plus a 3 mm fillet on the inner plate-wall edge; it
needs cadquery (`uv sync --extra examples`) and is skipped without it.

Run: uv run python examples/make_examples.py
"""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import trimesh

try:
    import cadquery as cq
except ImportError:  # optional extra
    cq = None

OUT = Path(__file__).parent
SECTIONS = 64  # cylinder facets


def box(size: tuple[float, float, float], origin: tuple[float, float, float]) -> trimesh.Trimesh:
    """Axis-aligned box whose min corner is `origin`."""
    m = trimesh.creation.box(extents=size)
    m.apply_translation(np.asarray(origin) + np.asarray(size) / 2)
    return m


def cylinder(
    radius: float, height: float, center: tuple[float, float, float], axis: str
) -> trimesh.Trimesh:
    m = trimesh.creation.cylinder(radius=radius, height=height, sections=SECTIONS)  # axis = Z
    if axis == "x":
        m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0]))
    elif axis == "y":
        m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
    m.apply_translation(center)
    return m


def make_cantilever() -> trimesh.Trimesh:
    return box((60, 20, 20), (0, 0, 0))


BOLTS = [(x, y) for x in (20, 72) for y in (8, 52)]
NEAR_BOLTS = [
    b for b in BOLTS if b[0] == 20
]  # the pair next to the wall: the bracket case bolts these


def make_bracket() -> trimesh.Trimesh:
    plate = box((80, 60, 10), (0, 0, 0))
    wall = box((10, 60, 60), (0, 0, 0))  # rises 50 mm above the plate along the x=0 edge
    body = trimesh.boolean.union([plate, wall], engine="manifold")

    cutters = [
        # Ø6 through the plate (along Z), clear of the wall
        cylinder(3, 30, (x, y, 5), "z")
        for x, y in BOLTS
    ]
    # Ø12 through the wall (along X), centered on the wall face
    cutters.append(cylinder(6, 30, (5, 30, 35), "x"))
    return trimesh.boolean.difference([body, *cutters], engine="manifold")


def ring(r_in: float, r_out: float, height: float, center: tuple, axis: str) -> trimesh.Trimesh:
    m = trimesh.creation.annulus(r_min=r_in, r_max=r_out, height=height, sections=SECTIONS)
    if axis == "x":
        m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0]))
    m.apply_translation(center)
    return m


def make_bracket_bosses() -> trimesh.Trimesh:
    """Ø14 bolt bosses through the plate around the two Ø6 holes next to the wall."""
    return trimesh.util.concatenate([ring(3, 7, 10, (x, y, 5), "z") for x, y in NEAR_BOLTS])


def make_bracket_eye() -> trimesh.Trimesh:
    """Ø20 eye through the wall around the Ø12 pin hole."""
    return ring(6, 10, 10, (5, 30, 35), "x")


def make_bracket_step() -> cq.Workplane:
    plate = cq.Workplane("XY").box(80, 60, 10, centered=False)
    wall = cq.Workplane("XY").box(10, 60, 60, centered=False)
    # 3 mm blend on the inner plate-wall edge (x=10, z=10, along Y): the one curved non-hole face
    body = plate.union(wall).edges(cq.selectors.BoxSelector((9, -1, 9), (11, 61, 11))).fillet(3)
    cutters = [
        cq.Solid.makeCylinder(3, 30, cq.Vector(x, y, -10), cq.Vector(0, 0, 1)) for x, y in BOLTS
    ]
    cutters.append(cq.Solid.makeCylinder(6, 30, cq.Vector(-10, 30, 35), cq.Vector(1, 0, 0)))
    return body.cut(cq.Compound.makeCompound(cutters))


def write_step(shape: cq.Workplane, name: str) -> None:
    solid = shape.val()
    assert solid.isValid(), f"{name} is not a valid solid"
    path = OUT / name
    cq.exporters.export(shape, str(path))
    # pin the header timestamp so regenerating the file does not change it
    text = re.sub(r"(FILE_NAME\('[^']*',')[^']*'", r"\g<1>2000-01-01T00:00:00'", path.read_text())
    path.write_text(text)
    print(f"{name}: {len(solid.Faces())} B-rep faces, volume {solid.Volume():.1f}")


def write(mesh: trimesh.Trimesh, name: str) -> None:
    assert mesh.is_watertight, f"{name} is not watertight"
    assert mesh.is_winding_consistent and mesh.volume > 0, f"{name} has bad winding"
    mesh.export(OUT / name)
    print(
        f"{name}: {len(mesh.faces)} faces, volume {mesh.volume:.1f}, bounds {mesh.bounds.tolist()}"
    )


if __name__ == "__main__":
    write(make_cantilever(), "cantilever.stl")
    write(make_bracket(), "bracket.stl")
    write(make_bracket_bosses(), "bracket_bosses.stl")
    write(make_bracket_eye(), "bracket_eye.stl")
    if cq is None:
        print("bracket.step skipped: cadquery is not installed (uv sync --extra examples)")
    else:
        write_step(make_bracket_step(), "bracket.step")
