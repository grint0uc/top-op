"""REST API of the numbered-entity viewer (`GET /viewer`, opened in the user's browser by
show_model or `topop serve`): entities, the selection shared with the AI, the viewer payload and
run progress."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict

from topop import entities as ent
from topop.server.schemas import ErrorResponse
from topop.server.store import NotFoundError, Store, get_store
from topop.server.ui_resource import viewer_html

router = APIRouter(tags=["entities"])
StoreDep = Annotated[Store, Depends(get_store)]
ERRORS = {404: {"model": ErrorResponse}, 422: {"model": ErrorResponse}}
EntityKind = Literal["surfaces", "bodies", "loads", "supports", "regions"]


class SelectionIn(BaseModel):
    """Labels such as ["S3", "S5-S7"] or "S3,L1"; [] clears the selection."""

    model_config = ConfigDict(extra="forbid")
    labels: list[str] | str
    run_id: str | None = None


async def _call(fn, *args, **kwargs) -> Any:
    """Run `fn` off the event loop; unknown ids -> 404, bad labels / arguments -> 422."""
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except NotFoundError as exc:
        raise HTTPException(404, str(exc.args[0]) if exc.args else str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get(
    "/api/projects/{id}/entities",
    responses=ERRORS,
    summary="Numbered entities (S#, B#, L#, F#, R#) of a project",
)
async def get_entities(
    id: str,
    store: StoreDep,
    run_id: str | None = None,
    kind: EntityKind | None = None,
) -> dict[str, Any]:
    def work() -> dict:
        model = ent.build_entities(store, id, run_id, regions=kind in (None, "regions"))
        return model.to_json(kind)

    return await _call(work)


@router.get(
    "/api/projects/{id}/selection",
    responses=ERRORS,
    summary="The viewer selection (labels + entity rows) shared with the AI",
)
async def get_selection(id: str, store: StoreDep) -> dict[str, Any]:
    return await _call(ent.selection_details, store, id)


@router.put(
    "/api/projects/{id}/selection",
    responses=ERRORS,
    summary="Replace the viewer selection",
)
async def put_selection(id: str, body: SelectionIn, store: StoreDep) -> dict[str, Any]:
    def work() -> dict:
        ent.write_selection(store, id, body.labels, body.run_id, source="viewer")
        return ent.selection_details(store, id)

    return await _call(work)


@router.get(
    "/api/projects/{id}/revision",
    responses=ERRORS,
    summary="Cheap change stamp of a project (the viewer polls it and reloads when it changes)",
)
async def get_revision(id: str, store: StoreDep) -> dict[str, Any]:
    def work() -> dict:
        project = store.get_project(id)
        sel = ent.read_selection(store, id)
        return {
            "project_id": id,
            "revision": project.updated_at,
            "selection_updated_at": sel["updated_at"],
        }

    return await _call(work)


@router.get(
    "/api/projects/{id}/viewer-state",
    responses=ERRORS,
    summary="Everything the viewer draws (geometry as base64 arrays, entities, selection)",
)
async def get_viewer_state(
    id: str,
    store: StoreDep,
    run_id: str | None = None,
    max_bytes: Annotated[int, Query(ge=ent.MIN_MAX_BYTES, le=ent.MAX_MAX_BYTES)] = (
        ent.DEFAULT_MAX_BYTES
    ),
) -> dict[str, Any]:
    return await _call(ent.viewer_state, store, id, run_id, max_bytes)


@router.get(
    "/api/runs/{id}/progress",
    responses=ERRORS,
    summary="Iteration info and a coarse density preview of a run",
)
async def get_run_progress(
    id: str,
    store: StoreDep,
    max_cells: Annotated[int, Query(ge=1_000, le=2_000_000)] = ent.DEFAULT_PREVIEW_CELLS,
) -> dict[str, Any]:
    return await _call(ent.run_progress, store, id, max_cells)


@router.get("/viewer", response_class=HTMLResponse, include_in_schema=False)
async def viewer_page() -> HTMLResponse:
    """The single-file viewer; it talks to this REST API."""
    page = await asyncio.to_thread(viewer_html)
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})
