"""Built-in sample projects (topop/samples/): list them, or open one as a ready-to-run project."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from topop.server.schemas import ErrorResponse, Project, ProjectIn
from topop.server.store import Store, get_store

router = APIRouter(prefix="/api", tags=["examples"])

SAMPLES_DIR = Path(__file__).resolve().parent.parent / "samples"
StoreDep = Annotated[Store, Depends(get_store)]


@dataclass(frozen=True)
class _Sample:
    id: str
    title: str
    description: str
    file: str


SAMPLES: tuple[_Sample, ...] = (
    _Sample(
        "bracket",
        "L-bracket",
        "Wall bracket bolted down by its plate and pushed sideways at the top of the wall; "
        "a cable slot through the plate is kept free, the fixed and loaded faces are kept solid.",
        "bracket.json",
    ),
    _Sample(
        "cantilever",
        "Cantilever beam",
        "The classic benchmark: a 60 x 20 x 20 block clamped at one end, loaded down at the tip.",
        "cantilever.json",
    ),
    _Sample(
        "beam",
        "Simply supported beam",
        "The same block on a fixed end and a roller, loaded at mid-span: a bridge-like truss.",
        "beam.json",
    ),
)


class ExampleInfo(BaseModel):
    id: str
    title: str
    description: str
    n_loads: int
    n_supports: int
    n_ref_models: int
    elements_along_longest: int
    max_iter: int


def _sample(sample_id: str) -> _Sample:
    for s in SAMPLES:
        if s.id == sample_id:
            return s
    known = ", ".join(s.id for s in SAMPLES)
    raise HTTPException(404, f"sample {sample_id!r} not found (available: {known})")


def _case(s: _Sample) -> dict[str, Any]:
    return json.loads((SAMPLES_DIR / s.file).read_text(encoding="utf-8"))


def _info(s: _Sample) -> ExampleInfo:
    body = ProjectIn.model_validate(_case(s))
    return ExampleInfo(
        id=s.id,
        title=s.title,
        description=s.description,
        n_loads=len(body.loads),
        n_supports=len(body.supports),
        n_ref_models=len(body.ref_models),
        elements_along_longest=body.grid.elements_along_longest,
        max_iter=body.params.max_iter,
    )


def _open(store: Store, s: _Sample) -> Project:
    """Upload the sample's meshes (ids are content hashes: opening twice reuses them) and store
    the project with mesh ids in place of paths; selections naming "design" get the real id."""
    body = ProjectIn.model_validate(_case(s))
    for ref in [r for r in (body.design_mesh, *body.ref_models) if r is not None]:
        if ref.path:
            path = SAMPLES_DIR / ref.path
            ref.mesh_id, ref.path = store.add_mesh(path.read_bytes(), path.name).id, None
    design = body.design_mesh.mesh_id if body.design_mesh else None
    for item in [*body.loads, *body.supports]:
        if design and getattr(item.selection, "mesh_id", None) == "design":
            item.selection.mesh_id = design
    body.name = s.title
    return store.create_project(body)


@router.get("/examples", response_model=list[ExampleInfo], summary="List the sample projects")
async def list_examples() -> list[ExampleInfo]:
    return await asyncio.to_thread(lambda: [_info(s) for s in SAMPLES])


@router.post(
    "/examples/{example_id}/project",
    response_model=Project,
    responses={404: {"model": ErrorResponse}},
    summary="Open a sample as a new, ready-to-run project",
)
async def open_example(example_id: str, store: StoreDep) -> Project:
    return await asyncio.to_thread(_open, store, _sample(example_id))
