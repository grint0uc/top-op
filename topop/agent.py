"""Headless top-op session: the one API behind `topop run`, `topop describe` and `topop mcp`.

No HTTP. A `Session` wraps the same `Store` as `topop serve` (same `TOPOP_DATA_DIR` default), so
meshes, projects and finished runs are shared between the viewer server and the agent interface.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from pydantic import TypeAdapter, ValidationError
from scipy import ndimage

from topop import entities as ent
from topop import licensing
from topop import materials as mat
from topop.core import solidcheck
from topop.core.export import (
    density_to_mesh,
    mesh_bodies,
    render_png,
    to_npz_bytes,
    to_stl_bytes,
    to_vti_bytes,
)
from topop.core.loads import hole_axes
from topop.core.optimize import STRESS_FEAS_TOL, optimize, resample_density
from topop.core.problem import IterationInfo
from topop.core.selection import compute_facets, facet_faces, node_xyz, resolved_preview
from topop.core.step import META_FACE_TO_FACET
from topop.core.struts import StrutResult
from topop.core.voxelize import mesh_path_problem, transform_matrix
from topop.server.build import (
    DESIGN,
    MAX_RMIN,
    MIN_RMIN,
    ProblemInvalid,
    build_problem,
    core_load,
    facets_to_faces,
    load_force_magnitudes,
    load_project_meshes,
    load_summary,
    load_summary_warnings,
    plain_load,
    project_voxel_stats,
    resolve_project_selections,
    resolve_sel,
    rmin_refusal,
)
from topop.server.jobs import density_frame, iteration_record, run_checks, solid_checks
from topop.server.routes_runs import DESIGN_RGB, PREVIEW_SMOOTH, RESULT_RGB
from topop.server.routes_struts import (
    StrutRequest,
    strut_json,
    struts_for_project,
    struts_for_run,
)
from topop.server.schemas import (
    FacetInfo,
    GridSpec,
    IterationRecord,
    LoadSpec,
    MaterialSpec,
    MeshInfo,
    ParamsSpec,
    Project,
    ProjectIn,
    RefModel,
    RunExport,
    RunInfo,
    Selection,
    SupportSpec,
    VoxelStats,
)
from topop.server.store import NotFoundError, RunRecord, Store, now_iso

RESULT_STATUS = {
    "converged": "done",
    "max_iter": "done",
    "cancelled": "cancelled",
    "error": "error",
}
ProgressFn = Callable[[IterationRecord], None]
GREY_WARN = 0.15  # grey_fraction above which run numbers are flagged as approximate
# what write_outputs writes (`topop run --out`, MCP export_files)
OUTPUT_FILES = ("result.stl", "result.png", "result.vti", "density.npz", "run.json")
_SELECTION = TypeAdapter(Selection)
_ENVELOPE = {"id", "created_at", "updated_at"}
_ARRAY_LEAF = re.compile(r"\[\n\s*([^\[\]{}]*?)\n\s*\]")  # array of scalars
_ARRAY_NEST = re.compile(r"\[\n\s*([^{}]*?)\n\s*\]")  # array of (already flat) arrays
_FLAT_OBJECT = re.compile(r"\{\n\s*([^{}]*?)\n\s*\}")


class ProjectInvalid(ValueError):
    """The project is not runnable; `issues` lists why (one sentence each)."""

    def __init__(self, issues: list[str]):
        self.issues = list(issues)
        super().__init__("project is not runnable: " + "; ".join(self.issues))


def pretty_json(obj: Any, width: int = 110) -> str:
    """`json.dumps(indent=1)` with short flat arrays/objects kept on one line (readable, compact)."""

    def squeeze(m: re.Match) -> str:
        flat = m.group(0)[0] + re.sub(r",\n\s*", ", ", m.group(1)) + m.group(0)[-1]
        return flat if len(flat) <= width else m.group(0)

    text = json.dumps(obj, indent=1)
    for pattern in (_ARRAY_LEAF, _ARRAY_NEST, _FLAT_OBJECT):
        text = pattern.sub(squeeze, text)
    return text


def explain_validation_error(exc: ValidationError) -> str:
    """One line per pydantic error: `location: message`."""
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors(include_url=False)
    )


# ---- selection shorthand ----------------------------------------------------------------------

_AXES = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}


def _colmajor(m: np.ndarray) -> list[float]:
    return np.asarray(m, dtype=np.float64).T.ravel().tolist()


def _translation(center: Any) -> np.ndarray:
    m = np.eye(4)
    m[:3, 3] = np.asarray(center, dtype=np.float64).reshape(3)
    return m


def expand_selection(sel: Mapping[str, Any]) -> dict[str, Any]:
    """Selection dict with the agent shorthands expanded to the canonical `schemas.Selection`.

    faces/facets/normal: `mesh_id` defaults to "design". Primitives accept box {min, max} or
    {center, size}, sphere {center, radius}, cylinder {center, radius, height, axis: x|y|z|vector}
    instead of `transform`/`size`; mixing the shorthand with `transform` is an error.
    """
    out = dict(sel)
    kind = out.get("kind")
    if kind in ("faces", "facets", "normal"):
        out.setdefault("mesh_id", "design")
        return out
    if kind not in ("box", "sphere", "cylinder"):
        return out
    keys = ("min", "max", "center", "radius", "height", "axis")
    short = {k: out.pop(k) for k in keys if k in out}
    if not short:
        return out
    if "transform" in out:
        raise ValueError(
            f"{kind}: use either center/min/max/radius/height/axis or transform, not both"
        )
    if kind == "box":
        if "min" in short or "max" in short:
            if "min" not in short or "max" not in short or "center" in short or "size" in out:
                raise ValueError("box: give either {min, max} or {center, size}")
            lo, hi = (np.asarray(short[k], dtype=np.float64) for k in ("min", "max"))
            out["size"] = (hi - lo).tolist()
            short["center"] = ((lo + hi) / 2).tolist()
        if "center" not in short:
            raise ValueError("box: give {min, max} or {center, size}")
        out["transform"] = _colmajor(_translation(short["center"]))
    elif kind == "sphere":
        if "center" not in short or "radius" not in short:
            raise ValueError("sphere: give {center, radius}")
        r = float(short["radius"])
        out["size"] = [r, r, r]
        out["transform"] = _colmajor(_translation(short["center"]))
    else:
        if not {"center", "radius", "height", "axis"} <= short.keys():
            raise ValueError(
                "cylinder: give {center, radius, height, axis} (axis: x|y|z or vector)"
            )
        axis = short["axis"]
        vec = _AXES.get(axis.lower()) if isinstance(axis, str) else axis
        if vec is None or np.linalg.norm(np.asarray(vec, dtype=np.float64)) == 0:
            raise ValueError(
                f"cylinder axis must be 'x', 'y', 'z' or a non-zero vector, got {axis!r}"
            )
        v = np.asarray(vec, dtype=np.float64).reshape(3)
        rot = trimesh.geometry.align_vectors([0.0, 1.0, 0.0], v / np.linalg.norm(v))
        out["size"] = [float(short["radius"]), float(short["height"]), float(short["radius"])]
        out["transform"] = _colmajor(_translation(short["center"]) @ rot)
    return out


def parse_selection(sel: Mapping[str, Any] | Any) -> Any:
    """dict (shorthand allowed) or an existing selection model -> validated selection model."""
    if isinstance(sel, Mapping):
        return _SELECTION.validate_python(expand_selection(sel))
    return _SELECTION.validate_python(sel)


def _rewrite_selection_meshes(body: ProjectIn, remap: Mapping[str, str]) -> None:
    for item in [*body.loads, *body.supports]:
        mid = getattr(item.selection, "mesh_id", None)
        if mid in remap:
            item.selection.mesh_id = remap[mid]


# ---- session ----------------------------------------------------------------------------------


@dataclass
class RunBoundaries:
    loads: list[np.ndarray]
    supports: list[np.ndarray]
    meshes: Callable[[], dict | None]
    forces: list[np.ndarray | None] | None  # |force| per node of each load


@dataclass
class _Outcome:
    status: str  # core status: converged | max_iter | cancelled | error
    message: str
    wall_seconds: float


class Session:
    def __init__(self, data_dir: str | os.PathLike | None = None):
        self.store = Store(data_dir)
        self._lock = threading.RLock()  # project read-modify-write
        self._run_lock = threading.Lock()  # one optimization at a time per session
        self._paths: dict[str, str] = {}  # mesh_id -> file it was loaded from
        self._outcomes: dict[str, _Outcome] = {}

    # ---- meshes -------------------------------------------------------------------------------

    def load_mesh(self, path: str | os.PathLike) -> MeshInfo:
        p = Path(path).expanduser()
        if (msg := mesh_path_problem(p)) is not None:
            raise FileNotFoundError(msg)
        info = self.store.add_mesh(p.read_bytes(), p.name, source=str(p.resolve()))
        self._paths[info.id] = str(p.resolve())
        return info

    def _mesh_source(self, mesh_id: str | None) -> str | None:
        """The file a mesh was loaded from: this session's, else the one in the mesh meta."""
        if not mesh_id:
            return None
        return self._paths.get(mesh_id) or self.store.mesh_source(mesh_id)

    def mesh_info(self, mesh_id: str) -> MeshInfo:
        return self.store.mesh_info(mesh_id)  # NotFoundError

    def describe_mesh(
        self, mesh_id: str, angle_deg: float = 5.0, top: int = 30, project_id: str | None = None
    ) -> dict:
        """MeshInfo + the `top` largest facets (all if top <= 0): what names faces.

        STEP meshes list their B-rep faces instead (exact; `angle_deg` is ignored). Coordinates
        are the mesh file's own (`frame` "mesh"). With `project_id` they are WORLD coordinates
        (`frame` "world"), the frame every selection is resolved in: the mesh as that project
        places it (`mesh_id` = its design mesh or "design", a reference model's mesh or
        "ref:<id>"), so normals, centroids, bboxes, axes and radii are what `direction`, `within`
        and the primitives must use. Facet ids are the same in both frames.
        """
        angle = float(angle_deg)
        if project_id is None:
            info = self.mesh_info(mesh_id)
            facets, total = self.store.mesh_facets(mesh_id, angle)
            frame: dict[str, Any] = {"frame": "mesh"}
            shown = facets[:top] if top > 0 else facets
        else:
            project = self.store.get_project(project_id)
            key, ref = self._placement(project, mesh_id)
            raw_id = ref.mesh_id
            info = self.mesh_info(raw_id)
            facets, total = self.store.mesh_facets(raw_id, angle)
            shown = facets[:top] if top > 0 else facets
            m = transform_matrix(ref.transform)
            frame = {"frame": "world", "project_id": project.id, "placed_as": key}
            if not np.allclose(m, np.eye(4)):
                world = load_project_meshes(project, self.store.get_mesh)[key]
                raw = self.store.get_mesh(raw_id)
                labels = raw.metadata.get(META_FACE_TO_FACET)
                if labels is None:
                    labels = compute_facets(raw, angle)[1]
                shown = ent.place_facets(shown, np.asarray(labels), world, m)
                volume = None if info.volume is None else abs(float(world.volume))
                info = info.model_copy(update={"bbox": world.bounds.tolist(), "volume": volume})
        # S# (viewer surface label) = facet id + 1 at the angle the entities use; STEP: always
        labelled = info.source == "step" or angle == ent.FACET_ANGLE
        return {
            "mesh": info.model_dump(),
            **frame,
            "angle_deg": angle,
            "n_facets_total": total,
            "facets": [
                {
                    **FacetInfo(**f).model_dump(),
                    **({"label": f"S{int(f['id']) + 1}"} if labelled else {}),
                }
                for f in shown
            ],
        }

    @staticmethod
    def _placement(project: Project, mesh_id: str) -> tuple[str, Any]:
        """(world mesh key, MeshRef/RefModel) for a mesh of the project: its design mesh id or
        "design", "ref:<id>", or the mesh id of a reference model."""
        design, refs = project.design_mesh, project.ref_models
        if design is not None and design.mesh_id and mesh_id in (DESIGN, design.mesh_id):
            return DESIGN, design
        for ref in refs:
            if ref.mesh_id and mesh_id in (f"ref:{ref.id}", ref.mesh_id):
                return f"ref:{ref.id}", ref
        names = [DESIGN] if design is not None else []
        names += [f"ref:{r.id}" for r in refs]
        raise ValueError(
            f"mesh {mesh_id!r} is not part of project {project.id} "
            f"(use its mesh id or one of {names or 'nothing: the project has no mesh'})"
        )

    def facet_faces(self, mesh_id: str, facet_id: int, angle_deg: float = 5.0) -> list[int]:
        """Triangle ids of one facet of `describe_mesh` (ValueError if the facet does not exist)."""
        return self.store.facet_faces(mesh_id, [int(facet_id)], float(angle_deg)).tolist()

    def preview_mesh(self, mesh_id: str, view: str = "iso") -> bytes:
        return render_png([(self.store.get_mesh(mesh_id), DESIGN_RGB, 1.0)], view)

    # ---- projects -----------------------------------------------------------------------------

    def _attach(self, ref: Any, base: Path, remap: dict[str, str]) -> None:
        """Upload `ref.path` (relative to `base`) and set `ref.mesh_id`; the path is kept absolute."""
        if ref.path:
            p = Path(ref.path).expanduser()
            written = ref.path
            p = p if p.is_absolute() else base / p
            if p.is_file():
                info = self.load_mesh(p)
                remap[written] = remap[str(p)] = info.id
                ref.mesh_id, ref.path = info.id, str(p.resolve())
                return
            if not ref.mesh_id:
                raise FileNotFoundError(
                    f"mesh file not found: {p} (paths in a case file are relative to the case file)"
                )
        if ref.mesh_id:
            self.store.get_mesh(ref.mesh_id)  # NotFoundError if it was never uploaded
            if not ref.path:  # keep where it came from: case files and run.json name it by path
                ref.path = self._mesh_source(ref.mesh_id)

    def _materialize(self, body: ProjectIn, base: Path | None = None) -> ProjectIn:
        """Upload every mesh given by `path` and rewrite selections that named a mesh by path."""
        body = body.model_copy(deep=True)
        base = base or Path.cwd()
        remap: dict[str, str] = {}
        if body.design_mesh is not None:
            self._attach(body.design_mesh, base, remap)
        for ref in body.ref_models:
            self._attach(ref, base, remap)
        _rewrite_selection_meshes(body, remap)
        return body

    def create_project(self, body: ProjectIn) -> Project:
        return self.store.create_project(self._materialize(body))

    def get_project(self, project_id: str) -> Project:
        return self.store.get_project(project_id)

    def list_projects(self) -> list[Project]:
        return self.store.list_projects()

    def update_project(self, project_id: str, body: ProjectIn) -> Project:
        return self.store.update_project(project_id, self._materialize(body))

    def _edit(self, project_id: str, fn: Callable[[ProjectIn], Any]) -> tuple[Project, Any]:
        with self._lock:
            body = ProjectIn.model_validate(
                self.store.get_project(project_id).model_dump(exclude=_ENVELOPE)
            )
            before = self._item_ids(body)
            result = fn(body)
            body = ProjectIn.model_validate(body.model_dump())  # re-validate what fn changed
            out = self.store.update_project(project_id, body)
            gone = before - self._item_ids(body)
            if gone:
                self._retire(project_id, gone)
            return out, result

    @staticmethod
    def _item_ids(body: ProjectIn) -> set[str]:
        return {x.id for x in [*body.loads, *body.supports, *body.ref_models]}

    def _retired_path(self, project_id: str) -> Path:
        return self.store.root / "retired_ids" / f"{project_id}.json"

    def retired_ids(self, project_id: str) -> set[str]:
        """Ids of loads / supports / reference bodies removed from the project: never handed out
        again, so a case file or script naming "load1" cannot end up meaning another load."""
        try:
            return set(json.loads(self._retired_path(project_id).read_text()))
        except (OSError, ValueError, TypeError):
            return set()

    def _retire(self, project_id: str, ids: set[str]) -> None:
        path = self._retired_path(project_id)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(sorted(self.retired_ids(project_id) | ids)))
            tmp.replace(path)
        except OSError:  # best effort: the edit itself has succeeded
            pass

    def _fresh_id(self, prefix: str, taken: set[str], project_id: str) -> str:
        taken = taken | self.retired_ids(project_id)
        n = 1
        while f"{prefix}{n}" in taken:
            n += 1
        return f"{prefix}{n}"

    @staticmethod
    def _boundary_ids(body: ProjectIn) -> set[str]:
        return {x.id for x in [*body.loads, *body.supports]}

    def add_load(self, project_id: str, load: LoadSpec) -> LoadSpec:
        """Append a load. An empty `id` is replaced by `loadN`."""

        def fn(body: ProjectIn) -> LoadSpec:
            taken = self._boundary_ids(body)
            spec = load.model_copy(
                update={"id": load.id or self._fresh_id("load", taken, project_id)}
            )
            if spec.id in taken:
                raise ValueError(f"id {spec.id!r} is already used by a load or support")
            body.loads.append(spec)
            return spec

        return self._edit(project_id, fn)[1]

    def add_support(self, project_id: str, support: SupportSpec) -> SupportSpec:
        """Append a support. An empty `id` is replaced by `supportN`."""

        def fn(body: ProjectIn) -> SupportSpec:
            taken = self._boundary_ids(body)
            spec = support.model_copy(
                update={"id": support.id or self._fresh_id("support", taken, project_id)}
            )
            if spec.id in taken:
                raise ValueError(f"id {spec.id!r} is already used by a load or support")
            body.supports.append(spec)
            return spec

        return self._edit(project_id, fn)[1]

    def add_ref_model(self, project_id: str, ref: RefModel) -> RefModel:
        """Append a reference body (keep_in / keep_out). An empty `id` is replaced by `refN`."""

        def fn(body: ProjectIn) -> RefModel:
            taken = {r.id for r in body.ref_models}
            spec = ref.model_copy(update={"id": ref.id or self._fresh_id("ref", taken, project_id)})
            if spec.id in taken:
                raise ValueError(f"reference model id {spec.id!r} already exists")
            self._attach(spec, Path.cwd(), {})
            body.ref_models.append(spec)
            return spec

        return self._edit(project_id, fn)[1]

    def _remove(self, project_id: str, attr: str, item_id: str, what: str) -> Project:
        def fn(body: ProjectIn) -> None:
            items = getattr(body, attr)
            keep = [x for x in items if x.id != item_id]
            if len(keep) == len(items):
                known = ", ".join(x.id for x in items) or "none"
                raise ValueError(f"no {what} with id {item_id!r} (existing: {known})")
            setattr(body, attr, keep)

        return self._edit(project_id, fn)[0]

    def remove_load(self, project_id: str, load_id: str) -> Project:
        return self._remove(project_id, "loads", load_id, "load")

    def remove_support(self, project_id: str, support_id: str) -> Project:
        return self._remove(project_id, "supports", support_id, "support")

    def remove_ref_model(self, project_id: str, ref_id: str) -> Project:
        return self._remove(project_id, "ref_models", ref_id, "reference model")

    @staticmethod
    def _merge(
        current: Any,
        spec_cls: type,
        fields: Mapping[str, Any],
        what: str,
        clear: Sequence[str] = (),
    ) -> Any:
        unknown = sorted((set(fields) | set(clear)) - set(spec_cls.model_fields))
        if unknown:
            raise ValueError(
                f"unknown {what} field(s) {unknown}; valid: {sorted(spec_cls.model_fields)}"
            )
        given = {k: v for k, v in fields.items() if v is not None}
        return spec_cls.model_validate({**current.model_dump(), **given, **dict.fromkeys(clear)})

    def set_params(
        self,
        project_id: str,
        clear: Sequence[str] = (),
        min_feature: float | None = None,
        **fields: Any,
    ) -> Project:
        """Merge the given `ParamsSpec` fields (None = leave unchanged). `clear` names optional
        fields (`stress_limit`, `overhang`, `min_feature`) to reset to None.

        `min_feature` (mesh units, kept next to the project) sets rmin = min_feature / (2 h),
        at least MIN_RMIN, now and after every set_grid; an explicit rmin drops it."""
        rmin = fields.get("rmin")
        if rmin is not None and (why := rmin_refusal(rmin)) is not None:
            raise ValueError(why)
        if min_feature is not None and rmin is not None:
            raise ValueError("give rmin (voxels) or min_feature (mesh units), not both")
        if min_feature is not None and min_feature <= 0:
            raise ValueError("min_feature must be > 0 (pass clear=['min_feature'] to drop it)")
        clear = list(clear)
        drop_feature = "min_feature" in clear or rmin is not None
        if "min_feature" in clear:
            clear.remove("min_feature")

        def fn(body: ProjectIn) -> None:
            body.params = self._merge(body.params, ParamsSpec, fields, "params", clear)

        with self._lock, self._all_or_nothing(project_id):
            project = self._edit(project_id, fn)[0]
            if drop_feature:
                self._update_extras(project_id, min_feature=None)
            if min_feature is not None:
                self._update_extras(project_id, min_feature=float(min_feature))
                project = self._apply_min_feature(project_id)
        return project

    def set_grid(self, project_id: str, **fields: Any) -> Project:
        """Merge `GridSpec` fields; a stored min_feature rescales rmin to the new voxel size."""

        def fn(body: ProjectIn) -> None:
            body.grid = self._merge(body.grid, GridSpec, fields, "grid")

        with self._lock, self._all_or_nothing(project_id):
            project = self._edit(project_id, fn)[0]
            if self._extras(project_id).get("min_feature") is not None:
                project = self._apply_min_feature(project_id)
        return project

    @contextmanager
    def _all_or_nothing(self, project_id: str) -> Iterator[None]:
        """Restore the project and its extras when the block fails half-way (e.g. the
        voxelization behind min_feature raises after the grid was already saved)."""
        before = self.store.get_project(project_id)
        extras = self._extras(project_id)
        try:
            yield
        except BaseException:
            body = ProjectIn.model_validate(before.model_dump(exclude=_ENVELOPE))
            self.store.update_project(project_id, body)
            self._write_extras(project_id, extras)
            raise

    def min_feature(self, project_id: str) -> float | None:
        """The physical minimum member size set with set_params(min_feature=...), else None."""
        return self._extras(project_id).get("min_feature")

    def _apply_min_feature(self, project_id: str) -> Project:
        feature = self._extras(project_id)["min_feature"]
        h = float(self._domain(project_id)[1].grid.h)
        rmin = max(MIN_RMIN, feature / (2.0 * h))
        if rmin > MAX_RMIN:
            raise ValueError(
                f"min_feature {feature:g} is {rmin:.4g} voxels of rmin at h = {h:.4g} (rmin = "
                f"min_feature / (2 h)), above the {MAX_RMIN:g} a run allows: give a min_feature of "
                f"at most {2 * h * MAX_RMIN:.4g} (mesh units), or a coarser grid"
            )

        def fn(body: ProjectIn) -> None:
            body.params = self._merge(body.params, ParamsSpec, {"rmin": rmin}, "params")

        return self._edit(project_id, fn)[0]

    def set_material(
        self,
        project_id: str,
        material: str | None = None,
        yield_strength: float | None = None,
        **fields: Any,
    ) -> Project:
        """Merge `MaterialSpec` fields (E, nu). `material` = a `materials.PRESETS` name (E, nu
        and yield in N/mm/MPa; explicit E/nu win) or "custom"; `yield_strength` sets the yield
        (same units as E). Name and yield are kept next to the project (`material`)."""
        if yield_strength is not None and yield_strength <= 0:
            raise ValueError("yield_strength must be > 0")
        with self._lock:
            project = self.store.get_project(project_id)
            info = self.material(project_id)
            name = info["name"]
            ys = info.get("yield")
            given = {k: v for k, v in fields.items() if v is not None}
            if material is not None:
                name, values = mat.preset(material)
                if values is not None:
                    given = {"E": values["E"], "nu": values["nu"], **given}
                    ys = values["yield"]
                elif "E" not in given and project.material.E == mat.DEFAULT_E:
                    raise ValueError('material="custom" needs E (and yield_strength)')
            elif given and name != mat.NOT_SET:
                name = mat.CUSTOM  # E or nu changed by hand: no longer the preset
            if yield_strength is not None:
                ys = float(yield_strength)

            def fn(body: ProjectIn) -> None:
                body.material = self._merge(body.material, MaterialSpec, given, "material")

            project = self._edit(project_id, fn)[0]
            # E left at the default 1 without a yield is still no material (e.g. the defaults
            # E=1, nu=0.3 passed explicitly): keep "not set" so displacements read as relative
            if name == mat.NOT_SET and (project.material.E != mat.DEFAULT_E or ys is not None):
                name = mat.CUSTOM
            stored = {"name": name, "E": project.material.E, "nu": project.material.nu}
            if ys is not None:
                stored["yield"] = ys
            if name in mat.PRESETS:
                stored["units"] = mat.UNITS
            self._update_extras(project_id, material=stored)
        return project

    def material(self, project_id: str) -> dict:
        """Material of the project: name (a preset, "custom" or "not set" while E is the default
        1), E, nu, and yield / units when known."""
        m = self.store.get_project(project_id).material
        return mat.resolve(self._extras(project_id).get("material"), m.E, m.nu)

    def run_material(self, run_id: str) -> dict:
        """`material` as it was for a run (the stored yield only while E and nu still match)."""
        project = self.store.get_run(run_id).project
        m = project.material
        return mat.resolve(self._extras(project.id).get("material"), m.E, m.nu)

    # per-project values that ProjectIn has no field for (material name/yield, min_feature)
    def _extras_path(self, project_id: str) -> Path:
        return self.store.root / "project_extras" / f"{project_id}.json"

    def _extras(self, project_id: str) -> dict:
        try:
            data = json.loads(self._extras_path(project_id).read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _update_extras(self, project_id: str, **values: Any) -> None:
        data = {**self._extras(project_id), **values}
        self._write_extras(project_id, {k: v for k, v in data.items() if v is not None})

    def _write_extras(self, project_id: str, data: dict) -> None:
        path = self._extras_path(project_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)

    # ---- voxelization and selections ------------------------------------------------------------

    def _domain(self, project_id: str):
        project = self.store.get_project(project_id)
        try:
            return project, self.store.get_domain(project)
        except ValueError as exc:  # no design mesh, degenerate geometry
            raise ProjectInvalid([str(exc)]) from exc

    def voxel_stats(self, project_id: str) -> VoxelStats:
        """Grid statistics; warnings include loads/supports that resolve to nothing."""
        project, domain = self._domain(project_id)
        stats = project_voxel_stats(project, domain)
        cover = self._zone_cover(project, domain)
        for row in cover:  # name the zone in the bearing error it causes
            if row["bearing"]:
                head = f"load {row['item'].name or row['item'].id!r}: bearing distribution"
                stats["warnings"] = [
                    f"{w}; {row['zone']} fills that bore" if w.startswith(head) else w
                    for w in stats["warnings"]
                ]
        stats["warnings"] += [row["text"] for row in cover]
        stats["warnings"] += self._zone_bore_fills(project, domain, cover)
        stats["warnings"] += resolution_warnings(project, domain)
        return VoxelStats(**stats)

    def boundaries(self, project_id: str) -> dict:
        """Per load/support: resolved node count and bbox (what the optimizer will actually use);
        loads with a moment, point or distribution also give `n_loaded` / `loaded_bbox` (the
        nodes that carry force), the weighted `centroid` and `moment_at_centroid`
        (`build.load_summary`)."""
        project, domain = self._domain(project_id)
        load_nodes, support_nodes, _, _ = resolve_project_selections(project, domain)

        def row(item: Any, nodes: np.ndarray) -> dict:
            out = {"id": item.id, "name": item.name, "n_nodes": int(nodes.size)}
            if nodes.size:
                xyz = node_xyz(domain.grid, nodes)
                out["bbox"] = [xyz.min(0).tolist(), xyz.max(0).tolist()]
            return out

        def load_row(ld: Any, nodes: np.ndarray) -> dict:
            out = {**row(ld, nodes), "force": ld.force, "case": ld.case}
            if any(ld.moment):
                out["moment"] = ld.moment
            if ld.point is not None:
                out["point"] = ld.point
            if ld.distribution != "uniform":
                out["distribution"] = ld.distribution
            if not plain_load(ld) and nodes.size:
                summary = load_summary(ld, nodes, domain)
                summary.pop("nodal_force", None)
                out.update(summary)
            return out

        return {
            "loads": [load_row(ld, n) for ld, n in zip(project.loads, load_nodes, strict=True)],
            "supports": [
                {**row(sp, n), "fix": sp.fix}
                for sp, n in zip(project.supports, support_nodes, strict=True)
            ],
        }

    def load_applied(self, project_id: str, load_id: str) -> dict:
        """How the run applies one load (`build.load_summary` without the per-node array) plus
        `warnings` about it; {} for a plain load or one that cannot be applied."""
        project, domain = self._domain(project_id)
        index = next(i for i, ld in enumerate(project.loads) if ld.id == load_id)
        ld = project.loads[index]
        if plain_load(ld):
            return {}
        nodes = resolve_sel(ld.selection.model_dump(), domain)
        out = load_summary(ld, nodes, domain)
        out.pop("nodal_force", None)
        warnings = load_summary_warnings(f"L{index + 1}", out)
        if warnings:
            out["warnings"] = warnings
        return out

    def resolve(
        self, project_id: str, selection: Mapping[str, Any] | Any, samples: int = 8
    ) -> dict:
        """What a selection picks on the project's grid: count, bbox, centroid and a few nodes."""
        sel = parse_selection(selection)
        _, domain = self._domain(project_id)
        nodes = resolve_sel(sel.model_dump(), domain)
        out: dict[str, Any] = {"count": int(nodes.size), "h": float(domain.grid.h)}
        if nodes.size:
            xyz = node_xyz(domain.grid, nodes)
            out["bbox"] = [xyz.min(0).tolist(), xyz.max(0).tolist()]
            out["centroid"] = xyz.mean(0).tolist()
            out["sample_xyz"] = resolved_preview(nodes, domain.grid, cap=samples)["xyz"]
        return out

    # ---- running ------------------------------------------------------------------------------

    def run(
        self,
        project_id: str,
        progress: ProgressFn | None = None,
        cancel: threading.Event | None = None,
        max_iter: int | None = None,
        warm_start: str | None = None,
    ) -> RunInfo:
        """Optimize synchronously; the result is stored (and persisted) like a server run.

        `max_iter` overrides params.max_iter for this run only. `warm_start`: None/"off" starts
        from uniform density; a run id starts from that run's density (resampled onto this
        grid); "auto" from the newest converged run of this project that differs only in grid
        resolution or keep-in/keep-out zones (else cold, see `warm_source`). ProjectInvalid (a
        ValueError with `.issues`) if the project is not runnable; MemoryError above the
        memory cap.
        """
        project, domain = self._domain(project_id)
        if max_iter is not None:
            params = ParamsSpec.model_validate(
                {**project.params.model_dump(), "max_iter": max_iter}
            )
            project = project.model_copy(update={"params": params})
        try:
            built = build_problem(project, domain.meshes_world, domain)
        except ProblemInvalid as exc:
            raise ProjectInvalid(exc.issues) from exc
        src = None
        if warm_start == "auto":
            src = self.warm_source(project)
        elif warm_start and warm_start != "off":
            src = self.store.get_run(warm_start)
        x0 = None
        if src is not None:
            res = self.store.run_result(src) if src.info.status in ("done", "cancelled") else None
            if res is None and warm_start != "auto":
                raise ValueError(f"run {src.info.id} has no density result to warm-start from")
            if res is None:  # auto: the chosen run's result is gone or unreadable, so start cold
                src = None
            else:
                rho, grid, active, _ = res
                x0 = resample_density(rho, grid, active, built.grid, float(project.params.volfrac))
        stats = VoxelStats(**built.stats)
        rec = self.store.new_run(project, built, stats)
        if src is not None:
            self._set_warm_origin(rec.info.id, src.info.id)
        with self._run_lock:
            if rec.cancel.is_set():  # cancelled while waiting for the previous run
                self._finish(rec, "cancelled", "cancelled while queued")
                return rec.snapshot()
            with rec.lock:
                rec.info.status = "running"

            active = built.active

            def callback(info: IterationInfo, rho: np.ndarray) -> bool:
                record = iteration_record(info)
                frame = density_frame(info.it, rho, active)  # live preview (/progress)
                with rec.lock:
                    rec.info.history.append(record)
                    rec.latest_frame, rec.latest_frame_it = frame, int(info.it)
                if progress is not None:
                    progress(record)
                return not self._cancelled(rec, cancel)

            t0 = time.perf_counter()
            try:
                result = optimize(
                    built.problem,
                    built.params,
                    callback,
                    x0=x0,
                    cancel=lambda: self._cancelled(rec, cancel),
                )
            except MemoryError as exc:
                msg = str(exc) or "out of memory; lower the resolution"
                self._finish(rec, "error", msg, time.perf_counter() - t0, outcome="error")
                raise MemoryError(msg) from exc
            except Exception as exc:
                self._finish(rec, "error", str(exc) or type(exc).__name__, outcome="error")
                raise
            except BaseException as exc:  # a second Ctrl-C: never leave the run "running"
                self._finish(rec, "error", f"run aborted ({type(exc).__name__})", outcome="error")
                raise
            rho = result.rho if result.history else None
            message = result.message
            if src is not None:
                note = f"warm-started from run {src.info.id}"
                message = f"{message}; {note}" if message else note
            self._finish(
                rec,
                RESULT_STATUS.get(result.status, "error"),
                message,
                time.perf_counter() - t0,
                rho=rho,
                outcome=result.status,
                stress=result.stress,
                mechanics=mechanics(result) if rho is not None else None,
            )
        return rec.snapshot()

    def warm_source(self, project: Project) -> RunRecord | None:
        """The start of an "auto" warm-started run of `project` (None = cold).

        A finished, converged run of this project whose set-up (design mesh, material,
        optimization params other than run control, loads, supports, grid and zones) is identical
        decides it: its own start is reused (cold, or the run it was warm-started from), so the
        same set-up gives the same result whatever ran in between. Otherwise the newest such run
        that differs only in grid or keep-in/keep-out zones (coarse-to-fine, thicken_region /
        add_zone); with a min_feature set, rmin follows the grid, so it may differ too. None if
        there is none: a changed load or support makes the old layout a bad start."""
        feature = self.min_feature(project.id)
        key = _warm_key(project, rmin=feature is None)
        zones = _zones_key(project)
        compatible: RunRecord | None = None
        for rec in reversed(self.store.list_runs()):
            if rec.info.project_id != project.id or rec.info.status != "done":
                continue
            if rec.info.outcome != "converged":
                continue
            if _warm_key(rec.project, rmin=feature is None) != key:
                continue
            if feature is not None and not _rmin_follows(rec, feature):
                continue
            if rec.project.grid != project.grid or _zones_key(rec.project) != zones:
                compatible = compatible or rec
                continue
            if rec.project.params.rmin != project.params.rmin:
                continue
            origin = self.warm_origin(rec.info.id)
            if origin is None:
                return None
            try:
                return self.store.get_run(origin)
            except NotFoundError:
                return None
        return compatible

    def warm_origin(self, run_id: str) -> str | None:
        """Id of the run `run_id` was warm-started from (runs/{id}.warm), None if it ran cold."""
        path = self.store.run_dir / f"{run_id}.warm"
        try:
            origin = path.read_text().strip()
        except OSError:
            return None
        return origin or None

    def _set_warm_origin(self, run_id: str, origin: str) -> None:
        # best effort: without it a re-run of the same set-up starts cold
        with contextlib.suppress(OSError):
            (self.store.run_dir / f"{run_id}.warm").write_text(origin)

    @staticmethod
    def _cancelled(rec: RunRecord, extra: threading.Event | None) -> bool:
        return rec.cancel.is_set() or (extra is not None and extra.is_set())

    def _finish(
        self,
        rec: RunRecord,
        status: str,
        message: str | None,
        wall: float = 0.0,
        rho: np.ndarray | None = None,
        outcome: str = "cancelled",
        stress: np.ndarray | None = None,
        mechanics: dict | None = None,
    ) -> None:
        checks = run_checks(rec, rho)
        if mechanics:  # stored with the run record (RunInfo has no field for it)
            checks = {**(checks or {}), "mechanics": mechanics}
        with rec.lock:
            final = rec.final = rec.info.model_copy(deep=True)
            final.status = status
            final.finished_at = now_iso()
            rec.message = message
            final.message = message
            final.outcome = outcome
            final.checks = checks
            if status == "error":
                final.error = message or "run failed"
            if rho is not None:
                rec.rho, rec.stress = rho, stress
        # persist, then release the arrays (exports read runs/{id}.npz back); a failure keeps
        # them in memory and is appended to the message. The status goes out only afterwards.
        try:
            self.store.finish_run(rec)
        finally:
            with rec.lock:
                rec.info, rec.final = rec.final, None
        self._outcomes[rec.info.id] = _Outcome(outcome, rec.message or "", wall)

    def cancel(self, run_id: str) -> RunInfo:
        """Stop a run after its current iteration (callable from another thread)."""
        rec = self.store.get_run(run_id)
        rec.cancel.set()
        return rec.snapshot()

    def get_run(self, run_id: str) -> RunInfo:
        return self.store.get_run(run_id).snapshot()

    def list_runs(self) -> list[RunInfo]:
        return [r.snapshot() for r in self.store.list_runs()]

    def run_project(self, run_id: str) -> Project:
        """The project as it was when the run started."""
        return self.store.get_run(run_id).project

    def run_cases(self, run_id: str) -> list[int]:
        """Project load-case numbers of a run, in the order of its per-case lists
        (`case_compliance`, `case_stress_max`): the optimizer numbers the cases in use 0..k-1."""
        return sorted({ld.case for ld in self.store.get_run(run_id).project.loads})

    def run_outcome(self, run_id: str) -> dict:
        """How a run of this session ended: converged | max_iter | cancelled | error, message, wall s."""
        o = self._outcomes.get(run_id)
        return (
            {}
            if o is None
            else {"outcome": o.status, "message": o.message, "wall_s": o.wall_seconds}
        )

    # ---- results ------------------------------------------------------------------------------

    def _result(
        self, run_id: str
    ) -> tuple[RunRecord, tuple[np.ndarray, Any, np.ndarray, np.ndarray]]:
        rec = self.store.get_run(run_id)
        with rec.lock:  # the status and the in-memory result are set together
            status = rec.info.status
        if status not in ("done", "cancelled"):
            raise ValueError(f"run {run_id} is {status}; no result to export")
        res = self.store.run_result(rec)
        if res is None:
            raise ValueError(f"run {run_id} has no density result")
        return rec, res

    def _surface(
        self,
        rec: RunRecord,
        rho: np.ndarray,
        grid: Any,
        active: np.ndarray,
        threshold: float,
        smooth: int,
        trim: bool | None,
    ) -> tuple[trimesh.Trimesh, list[str], bool]:
        """`Store.result_surface`; ValueError when no material is above `threshold`."""
        mesh, warnings, tried = self.store.result_surface(
            rec, rho, grid, active, threshold, int(smooth), trim
        )  # ValueError if threshold <= 0
        if not len(mesh.faces):
            raise ValueError(
                f"no material above threshold {threshold} (max density {float(np.max(rho)):.3f}); "
                "lower the threshold"
            )
        return mesh, list(warnings), tried

    def export_stl(
        self,
        run_id: str,
        threshold: float = 0.5,
        smooth: int = 0,
        trim: bool | None = None,
        fill_cavities: bool = False,
    ) -> tuple[bytes, list[str]]:
        """(binary STL, warnings). `trim` intersects the surface with the design mesh (plus
        keep-ins, minus keep-outs: `Store.trim_result`); None = when the design mesh is watertight.
        If that is impossible (open mesh, failed boolean) the untrimmed surface is returned plus a
        warning.
        The 80-byte header carries the licence notice (`licensing.stl_header`)."""
        data, warnings, _ = self.export_stl_report(run_id, threshold, smooth, trim, fill_cavities)
        return data, warnings

    def export_stl_report(
        self,
        run_id: str,
        threshold: float = 0.5,
        smooth: int = 0,
        trim: bool | None = None,
        fill_cavities: bool = False,
        drop_debris: bool = False,
    ) -> tuple[bytes, list[str], dict]:
        """`export_stl` plus a report of what was written: `bodies`, `cavity_shells` and
        `slivers_removed` (degenerate shells dropped) of the mesh, `filled_cavities` (sealed voids
        set solid first when `fill_cavities`), `debris_dropped` (with `drop_debris`: separate
        bodies under DEBRIS_VOXELS voxels that touch no load, support or keep-in, left out), and
        `checks` (`core.solidcheck.solid_report` of the exported density at `threshold`; None if
        the run's meshes are gone) and `trimmed` (whether the STL was trimmed)."""
        rec, (rho, grid, active, passive) = self._result(run_id)
        report: dict[str, Any] = {}
        if fill_cavities:
            rho, report["filled_cavities"] = self._fill(rho, grid, active, threshold)
        if drop_debris:
            rho, dropped = self._drop_debris(rec, rho, grid, active, passive, threshold)
            if dropped["count"]:
                report["debris_dropped"] = dropped
        checks = self._solid_checks(rec, rho, grid, active, passive, threshold)
        mesh, warnings, trim = self._surface(rec, rho, grid, active, threshold, smooth, trim)
        report["trimmed"] = trim and not any(w.startswith("not trimmed") for w in warnings)
        if not trim:
            warnings += self._outside_design(rec, mesh, grid.h)
        mesh, shells = mesh_bodies(mesh, grid.h)
        report.update(shells)
        report["checks"] = checks
        return to_stl_bytes(mesh, licensing.stl_header()), warnings, report

    def _outside_design(self, rec: RunRecord, mesh: trimesh.Trimesh, h: float) -> list[str]:
        """A warning when the untrimmed voxel surface pokes out of the bbox of the design mesh
        and its keep-in bodies (which a trim keeps)."""
        meshes = self.store.run_meshes(rec)
        design = None if meshes is None else meshes.get(DESIGN)
        if design is None or not design.is_watertight or not len(mesh.faces):
            return []  # without a watertight design trim cannot help
        lo, hi = design.bounds
        for ref in rec.project.ref_models:
            world = meshes.get(f"ref:{ref.id}")
            if ref.mode == "keep_in" and world is not None and len(world.faces):
                lo, hi = np.minimum(lo, world.bounds[0]), np.maximum(hi, world.bounds[1])
        over = float(np.max(np.maximum(lo - mesh.bounds[0], mesh.bounds[1] - hi)))
        if over <= 0.25 * h:
            return []
        msg = (
            f"the untrimmed voxel surface reaches {over:.3g} outside the design mesh (h = {h:.3g}); "
            "it also narrows holes and fills small clearances: trim=true clips it to the CAD "
            "surface (keep-ins kept, keep-outs cleared)"
        )
        return [msg]

    DEBRIS_VOXELS = 8

    def _drop_debris(
        self,
        rec: RunRecord,
        rho: np.ndarray,
        grid: Any,
        active: np.ndarray,
        passive: np.ndarray,
        threshold: float,
    ) -> tuple[np.ndarray, dict]:
        """(rho without small separate bodies that carry nothing, {"count", "voxels"})."""
        solid = np.asarray(active, dtype=bool) & (np.nan_to_num(rho) >= threshold)
        labels, n = ndimage.label(solid, structure=np.ones((3, 3, 3), dtype=bool))
        none = {"count": 0, "voxels": 0}
        if n <= 1:
            return rho, none
        sizes = np.bincount(labels.ravel(), minlength=n + 1)
        keep = np.zeros(n + 1, dtype=bool)
        keep[0] = True
        keep[int(np.argmax(sizes[1:])) + 1] = True
        keep[sizes >= self.DEBRIS_VOXELS] = True
        keep[np.unique(labels[(np.asarray(passive) == 1) & solid])] = True
        bcs = self._run_boundaries(rec, rho.shape)
        if bcs is None:
            return rho, none  # cannot tell what carries a load: keep everything
        _, loaded = solidcheck.loaded_nodes(
            dict(enumerate(bcs.loads)), dict(enumerate(bcs.forces or []))
        )
        at_bc = solidcheck.bc_element_mask([*loaded.values(), *bcs.supports], rho.shape)
        keep[np.unique(labels[at_bc & solid])] = True
        drop = ~keep[labels]
        if not drop.any():
            return rho, none
        count = int(np.count_nonzero(~keep[1:]))
        return np.where(drop, 0.0, rho), {"count": count, "voxels": int(drop.sum())}

    @staticmethod
    def _fill(rho: np.ndarray, grid: Any, active: np.ndarray, threshold: float) -> tuple:
        """(rho with sealed voids set solid, {"count", "volume"} of what was filled)."""
        solid = np.asarray(active, dtype=bool) & (np.nan_to_num(rho) >= threshold)
        labels, _ = solidcheck.enclosed_voids(solid)
        filled = (labels > 0) & np.asarray(active, dtype=bool)  # keep-out cells stay empty
        n = int(np.unique(labels[filled]).size)  # cavities wholly in keep-out are not filled
        info = {"count": n, "volume": float(filled.sum() * grid.h**3)}
        return np.where(filled, 1.0, rho), info

    def _run_boundaries(self, rec: RunRecord, shape: tuple[int, ...]) -> RunBoundaries | None:
        """Load nodes, support nodes, world meshes on demand and |force| per load node of a run,
        in project order: from the live problem, else the ones kept when it finished, else
        resolved once on the run's project and kept (None if its meshes are gone)."""
        with rec.lock:
            built, kept, forces = rec.built, rec.bc_nodes, rec.load_forces
        if built is not None:
            return RunBoundaries(
                [ld.nodes for ld in built.problem.loads],
                [sp.nodes for sp in built.problem.supports],
                lambda: built.meshes_world,
                [load_force_magnitudes(ld, built.grid) for ld in built.problem.loads],
            )

        def meshes() -> dict | None:
            try:
                return self.store.get_domain(rec.project).meshes_world
            except (NotFoundError, ValueError, MemoryError):
                return None

        if kept is None:
            try:
                domain = self.store.get_domain(rec.project)
                loads, supports, _, _ = resolve_project_selections(rec.project, domain)
            except (NotFoundError, ValueError, MemoryError):
                return None
            if tuple(domain.grid.shape) != tuple(shape):
                return None
            forces = []
            for ld, nodes in zip(rec.project.loads, loads, strict=True):
                try:
                    built_load = core_load(ld, nodes, domain, ld.case)
                except ValueError:
                    forces.append(None)
                    continue
                forces.append(load_force_magnitudes(built_load, domain.grid))
            kept = (loads, supports)
            with rec.lock:
                rec.bc_nodes, rec.load_forces = kept, forces
        return RunBoundaries(kept[0], kept[1], meshes, forces)

    def _solid_checks(
        self,
        rec: RunRecord,
        rho: np.ndarray,
        grid: Any,
        active: np.ndarray,
        passive: np.ndarray,
        threshold: float,
    ) -> dict | None:
        bcs = self._run_boundaries(rec, rho.shape)
        if bcs is None:
            return None
        return solid_checks(
            rec.project,
            grid,
            active,
            passive,
            rho,
            bcs.loads,
            bcs.supports,
            bcs.meshes,
            threshold,
            load_forces=bcs.forces,
        )

    def result_stl(
        self, run_id: str, threshold: float = 0.5, smooth: int = 0, trim: bool | None = False
    ) -> bytes:
        return self.export_stl(run_id, threshold, smooth, trim)[0]

    def render_result(
        self,
        run_id: str,
        threshold: float = 0.5,
        view: str = "iso",
        trim: bool | None = None,
        fill_cavities: bool = False,
    ) -> tuple[bytes, list[str]]:
        """(PNG, warnings): the result in orange over the ghosted design mesh (trim: as
        `export_stl`, None = when the design mesh is watertight, as the export does)."""
        rec, (rho, grid, active, _) = self._result(run_id)
        if fill_cavities:
            rho = self._fill(rho, grid, active, threshold)[0]
        design = self.store.design_world(rec)
        result, warnings, _ = self._surface(rec, rho, grid, active, threshold, PREVIEW_SMOOTH, trim)
        layers = [(design, DESIGN_RGB, 0.15), (result, RESULT_RGB, 1.0)]
        png = render_png([layer for layer in layers if layer[0] is not None], view)
        return png, warnings

    def result_png(
        self, run_id: str, threshold: float = 0.5, view: str = "iso", trim: bool | None = None
    ) -> bytes:
        return self.render_result(run_id, threshold, view, trim)[0]

    def result_vti(self, run_id: str) -> bytes:
        rec, (rho, grid, _, passive) = self._result(run_id)
        return to_vti_bytes(rho, passive, grid, self.store.run_stress(rec))

    def result_npz(self, run_id: str) -> bytes:
        rec, (rho, grid, active, passive) = self._result(run_id)
        return to_npz_bytes(rho, grid, active, passive, self.store.run_stress(rec))

    def stress_summary(self, run_id: str) -> dict:
        """Von Mises of the final design: max, mean over solid cells (rho >= 0.5) and where the max is.

        `location` is the center of the element holding the maximum, in world coordinates.
        `at_bc`: that element touches a load or support node (a boundary-condition singularity;
        `at_bc_kind` load | support | load and support);
        `max_excluding_bc` / `location_excluding_bc` / `cell_excluding_bc` are the same without
        those elements. `rho_at_max` is the density there; `max_solid` / `location_solid` /
        `cell_solid` (and `max_solid_excluding_bc` / `location_solid_excluding_bc`) take the max
        over solid cells (rho >= 0.5) only, the part an export keeps. Per load case: `case_compliance` / `case_stress_max` of the last
        iteration (when the optimizer reported them) and `cases`, the project case number of each
        entry.
        """
        rec, (rho, grid, active, _) = self._result(run_id)
        stress = self.store.run_stress(rec)
        if stress is None:
            raise ValueError(f"run {run_id} has no stress field (it produced no result)")
        stress = np.where(active, np.nan_to_num(stress), 0.0)
        cell = np.unravel_index(int(np.argmax(stress)), stress.shape)
        solid = active & (rho >= 0.5)

        def where(c: tuple) -> list[float]:
            return (np.asarray(grid.origin) + grid.h * (np.asarray(c) + 0.5)).tolist()

        out: dict[str, Any] = {
            "run_id": run_id,
            "max": float(stress[cell]),
            "mean_solid": float(stress[solid].mean()) if solid.any() else 0.0,
            "n_solid": int(solid.sum()),
            "location": where(cell),
            "cell": [int(c) for c in cell],
            "rho_at_max": float(rho[cell]),
        }
        # the max may sit in a grey cell that the exported part (rho >= 0.5) does not have
        on_solid = np.where(solid, stress, 0.0)
        c1 = np.unravel_index(int(np.argmax(on_solid)), stress.shape)
        out["max_solid"] = float(on_solid[c1])
        out["location_solid"] = where(c1)
        out["cell_solid"] = [int(c) for c in c1]
        bcs = self._run_boundaries(rec, stress.shape)
        if bcs is not None:
            _, loaded = solidcheck.loaded_nodes(
                {i: n for i, n in enumerate(bcs.loads)}, dict(enumerate(bcs.forces or []))
            )
            at_load = solidcheck.bc_element_mask([*loaded.values()], stress.shape)
            at_support = solidcheck.bc_element_mask([*bcs.supports], stress.shape)
            at_bc = at_load | at_support
            out["at_bc"] = bool(at_bc[cell])
            if at_bc[cell]:
                kinds = [k for k, m in (("load", at_load), ("support", at_support)) if m[cell]]
                out["at_bc_kind"] = " and ".join(kinds)
            rest = np.where(at_bc, 0.0, stress)
            c2 = np.unravel_index(int(np.argmax(rest)), rest.shape)
            out["max_excluding_bc"] = float(rest[c2])
            out["location_excluding_bc"] = where(c2)
            out["cell_excluding_bc"] = [int(c) for c in c2]
            rest = np.where(solid, rest, 0.0)
            c3 = np.unravel_index(int(np.argmax(rest)), rest.shape)
            out["max_solid_excluding_bc"] = float(rest[c3])
            out["location_solid_excluding_bc"] = where(c3)
        hist = rec.snapshot().history
        last = hist[-1] if hist else None
        if last is not None and last.case_compliance is not None:
            out["case_compliance"] = list(last.case_compliance)
        if last is not None and last.case_stress_max is not None:
            out["case_stress_max"] = list(last.case_stress_max)
        if "case_compliance" in out or "case_stress_max" in out:
            out["cases"] = self.run_cases(run_id)
        limit = rec.project.params.stress_limit
        if limit is not None:
            out["stress_limit"] = float(limit)
            out["max_over_limit"] = out["max"] / limit
            if "max_excluding_bc" in out:
                out["max_excluding_bc_over_limit"] = out["max_excluding_bc"] / limit
        out.update(self._strength(run_id, out))
        return out

    def _strength(self, run_id: str, summary: dict) -> dict:
        """material, max displacements and, with a known yield, safety_factor = yield /
        max_excluding_bc (max without it) and a one-line verdict."""
        rec = self.store.get_run(run_id)
        m = (rec.snapshot().checks or {}).get("mechanics") or {}
        material = self.run_material(run_id)
        out: dict[str, Any] = {"material": material}
        for key in ("max_displacement", "solid_max_displacement"):
            if key in m:
                out[key] = m[key]
        if material["name"] == mat.NOT_SET and "max_displacement" in out:
            out["displacement_note"] = "E is not set (1): displacements are only relative"
        if "yield" in material:
            peak = summary.get("max_excluding_bc", summary["max"])
            at_bc = None
            if summary.get("at_bc") and "max_excluding_bc" in summary:
                at_bc = (summary["max"], summary.get("at_bc_kind", "load or support"))
            out["safety_factor"], out["verdict"] = mat.verdict(
                material["yield"], peak, rec.project.params.stress_limit is not None, at_bc
            )
            if m.get("solid_broken"):
                out["verdict"] = (
                    "unreliable: the part cut at density 0.5 loses a load path, so these "
                    f"stresses are not the exported part's ({out['verdict']})"
                )
            elif m.get("grey_fraction", 0.0) > GREY_WARN:
                out["verdict"] += (
                    f"; approximate: {100 * m['grey_fraction']:.0f} % grey cells "
                    "(heaviside=true for a crisp part)"
                )
        else:
            out["verdict"] = (
                "unknown: no yield strength; set_material(project_id, yield_strength=...) "
                "applies to this run, a preset (material=...) changes E and needs a re-run"
            )
        return out

    # ---- struts -------------------------------------------------------------------------------

    def generate_struts(self, run_id: str, **params: Any) -> dict:
        """Explicit strut (truss) structure of a finished run (`core.struts`), verified by an FE
        solve; `params` are `StrutRequest` fields. Stored next to the run as
        runs/{id}.struts.stl / .json / .png. Returns the summary plus `files`."""
        result, paths = struts_for_run(self.store, run_id, StrutRequest(**params))
        data = strut_json(result)
        data.pop("nodes")
        data.pop("bars")
        return {"run_id": run_id, **data, "files": {k: str(v) for k, v in paths.items()}}

    def struts_from_density(
        self, project_id: str, rho: np.ndarray, grid: Any, **params: Any
    ) -> tuple[StrutResult, trimesh.Trimesh | None]:
        """(struts, world design mesh) of a density field on the project's grid (`topop struts`
        on a run directory). ProjectInvalid if the project is not runnable."""
        project, domain = self._domain(project_id)
        try:
            return struts_for_project(project, domain, rho, grid, StrutRequest(**params))
        except ProblemInvalid as exc:
            raise ProjectInvalid(exc.issues) from exc

    def export(self, run_id: str) -> RunExport:
        rec = self.store.get_run(run_id)
        return RunExport(project=rec.project, run=rec.snapshot())

    def write_outputs(
        self,
        run_id: str,
        out_dir: str | os.PathLike,
        threshold: float = 0.5,
        smooth: int = 0,
        trim: bool | None = None,
        fill_cavities: bool = False,
        drop_debris: bool = False,
    ) -> dict[str, Any]:
        """result.stl, result.png (iso), result.vti, density.npz, run.json into `out_dir`; the STL
        header and a `license` field of run.json carry the licence status. `fill_cavities` makes
        sealed voids solid in result.stl and result.png (`filled_cavities` in the result).

        Returns {"files": {name: path}, "errors": {name: why}, "warnings": [..]}; a file that
        cannot be made (e.g. a threshold above every density) is reported, the others are still
        written. `trim` intersects the STL (and the preview) with the design mesh plus keep-ins,
        minus keep-outs (None = when the design mesh is watertight; `trimmed` in the result);
        `warnings` says why that was not possible.
        """
        auto: list[str] = []
        if trim is None:
            trim, auto = self.store.auto_trim(self.store.get_run(run_id))
        out = Path(out_dir).expanduser()
        out.mkdir(parents=True, exist_ok=True)
        warnings: list[str] = list(auto)
        checks: list[str] = []
        filled: dict[str, Any] = {}
        debris: dict[str, Any] = {}
        trimmed: list[bool] = []

        def with_warnings(make: Callable[[], tuple[bytes, list[str]]]) -> bytes:
            data, ws = make()
            warnings.extend(w for w in ws if w not in warnings)
            return data

        def stl() -> tuple[bytes, list[str]]:
            data, ws, report = self.export_stl_report(
                run_id, threshold, smooth, trim, fill_cavities, drop_debris
            )
            trimmed.append(report.get("trimmed", False))
            if "debris_dropped" in report:
                debris.update(report["debris_dropped"])
            checks.extend((report.get("checks") or {}).get("warnings", []))
            if "filled_cavities" in report:
                filled.update(report["filled_cavities"])
            return data, ws

        def run_json() -> bytes:
            exp = self.export(run_id)
            project = exp.project.model_copy(deep=True)
            self._portable_paths(project, out.resolve())
            data = {
                **exp.model_copy(update={"project": project}).model_dump(mode="json"),
                "license": licensing.license_field(),
            }
            return pretty_json(data).encode()

        makers = {  # keys: OUTPUT_FILES
            "result.stl": lambda: with_warnings(stl),
            "result.png": lambda: with_warnings(
                lambda: self.render_result(run_id, threshold, "iso", trim, fill_cavities)
            ),
            "result.vti": lambda: self.result_vti(run_id),
            "density.npz": lambda: self.result_npz(run_id),
            "run.json": run_json,
        }
        files: dict[str, str] = {}
        errors: dict[str, str] = {}
        for name, make in makers.items():
            try:
                (out / name).write_bytes(make())
                files[name] = str(out / name)
            except ValueError as exc:
                errors[name] = str(exc)
        result: dict[str, Any] = {"files": files, "errors": errors, "warnings": warnings}
        result["trimmed"] = any(trimmed)
        if checks:  # solid checks of result.stl (separate bodies, cavities, unloaded loads)
            result["checks"] = checks
        if filled:
            result["filled_cavities"] = filled
        if debris:
            result["debris_dropped"] = debris
        return result

    # ---- numbered entities (S#, B#, L#, F#, R#; see topop.entities) ---------------------------

    def default_project(self) -> Project:
        """The most recently updated project (LookupError if there is none)."""
        projects = self.store.list_projects()
        if not projects:
            raise NotFoundError("there are no projects yet: load a mesh and create one first")
        return max(projects, key=lambda p: p.updated_at)

    def entities(
        self,
        project_id: str,
        run_id: str | None = None,
        anchors: bool = True,
        regions: bool = True,
    ) -> ent.EntityModel:
        return ent.build_entities(self.store, project_id, run_id, anchors=anchors, regions=regions)

    def label_selection(self, project_id: str, labels: str | Sequence[str]) -> Any:
        """Surface labels ('S3', 'S3,S5-S7') -> the facets selection they stand for."""
        model = self.entities(project_id, anchors=False, regions=False)
        return ent.surface_selection(model, labels)

    def item_id(self, project_id: str, kind: str, value: str) -> str:
        """`value` as a load/support/reference-model id: an existing id is kept, a label (L2, F1,
        B3) is translated. kind: loads | supports | ref_models."""
        project = self.store.get_project(project_id)
        items = getattr(project, kind)
        if any(x.id == value for x in items):
            return value
        prefix = {"loads": "L", "supports": "F", "ref_models": "B"}[kind]
        if re.fullmatch(rf"[{prefix}{prefix.lower()}]\d+", value.strip()):
            model = self.entities(project_id, anchors=False, regions=False)
            row = model.lookup(value, {prefix})[0]
            if prefix == "B":
                if row["role"] == "design":
                    raise ValueError(f"{row['label']} is the design part, not a reference model")
                return row["ref_id"]
            return row["id"]
        return value  # unknown: the remove call reports the existing ids

    def remove_labels(self, project_id: str, labels: str | Sequence[str]) -> dict:
        """Remove loads (L#), supports (F#) and reference bodies (B#, not B1) in one edit.
        Returns what was removed; the labels after them renumber."""
        model = self.entities(project_id, anchors=False, regions=False)
        rows = model.lookup(labels, {"L", "F", "B"})
        if any(r["label"][0] == "B" and r["role"] == "design" for r in rows):
            raise ValueError("B1 is the design part; it cannot be removed")
        loads = {r["id"] for r in rows if r["label"][0] == "L"}
        supports = {r["id"] for r in rows if r["label"][0] == "F"}
        refs = {r["ref_id"] for r in rows if r["label"][0] == "B"}

        def fn(body: ProjectIn) -> None:
            body.loads = [x for x in body.loads if x.id not in loads]
            body.supports = [x for x in body.supports if x.id not in supports]
            body.ref_models = [x for x in body.ref_models if x.id not in refs]

        project = self._edit(project_id, fn)[0]
        removed = [
            {"label": r["label"], "id": r.get("ref_id") or r.get("id"), "kind": r["label"][0]}
            for r in rows
        ]
        return {"project": project, "removed": removed}

    def thicken_region(
        self,
        project_id: str,
        labels: str | Sequence[str],
        extra: float = 0.0,
        mode: str = "keep_in",
        run_id: str | None = None,
        name: str = "",
    ) -> dict:
        """Lock result regions (R#) as a passive body: keep_in = forced solid, grown by `extra`
        (world units, >= 0) and clipped to the design domain; keep_out = forced void (e.g. to
        remove a member). The region mask is meshed (marching cubes) and added as a reference
        model, so it survives grid changes (re-voxelized like any reference body)."""
        if mode not in ("keep_in", "keep_out"):
            raise ValueError(f"mode must be keep_in or keep_out, got {mode!r}")
        if not np.isfinite(extra) or extra < 0:
            raise ValueError(f"extra must be >= 0 (world units), got {extra}")
        from topop.core.regions import region_keep_in

        model = self.entities(project_id, run_id, anchors=False)
        rows = model.lookup(labels, {"R"})
        grid, run = model.run_grid, model.run_id
        if grid is None or run is None:
            raise ValueError("no finished run with result regions; run the optimization first")
        res = self.store.run_result(self.store.get_run(run))
        if res is None:
            raise ValueError(f"run {run} has no density result")
        active = res[2]
        mask = np.zeros(grid.shape, dtype=bool)
        for row in rows:
            mask |= region_keep_in(
                model.region_objs, int(row["region_id"]), float(extra) / grid.h, active=active
            )
        if not mask.any():
            raise ValueError("the regions cover no element of the design domain")
        mesh = density_to_mesh(mask.astype(np.float32), grid, 0.5, 0)
        tag = ent.compress_labels([r["label"] for r in rows]).replace(", ", "+")
        info = self.store.add_mesh(to_stl_bytes(mesh), f"{tag}-run-{run}.stl")
        label = name or f"{tag} of run {run}" + (f" +{extra:g}" if extra else "")
        ref = self.add_ref_model(
            project_id, RefModel(id="", name=label, mesh_id=info.id, mode=mode)
        )
        project = self.store.get_project(project_id)
        index = next(i for i, r in enumerate(project.ref_models) if r.id == ref.id)
        n = int(mask.sum())
        notes = []
        if 0 < extra < grid.h:
            notes.append(
                f"extra {extra:g} is less than one voxel (h = {grid.h:g}): the region was not "
                "grown; use extra >= h to add a layer"
            )
        return {
            "notes": notes,
            "ref_model": ref,
            "body": f"B{index + 2}",
            "regions": [r["label"] for r in rows],
            "run_id": run,
            "mode": mode,
            "extra": float(extra),
            "n_voxels": n,
            "volume": n * grid.h**3,
            "mesh_id": info.id,
        }

    def add_zone(
        self,
        project_id: str,
        kind: str | None,
        center: Sequence[float] | None,
        size: Sequence[float] | None,
        mode: str | None = None,
        axis: Sequence[float] | str | None = None,
        name: str = "",
        inner_radius: float | None = None,
        target: str | None = None,
        wall: float | None = None,
    ) -> dict:
        """A box / sphere / cylinder keep_in (forced solid) or keep_out (forced void) zone, added
        as a reference body (a new B#). World coordinates. box: size = 3 side lengths (axis
        aligned); sphere: size = [radius]; cylinder: size = [radius, height] along `axis`
        (default +Y; a vector or "x"/"y"/"z"), hollow with `inner_radius` (a ring). `target` = one
        cylinder facet ("S8", a hole or boss) + `wall`: a ring of that wall thickness around it,
        as long as the facet, that leaves the bore empty (mode defaults to keep_in then, else
        keep_out). Stored as a unit primitive (CLAUDE.md conventions) + a transform. `warnings`
        name loads/supports whose surface the zone buries."""
        if target is not None or wall is not None:
            if target is None or wall is None:
                raise ValueError("target and wall go together: add_zone(target='S8', wall=3)")
            if kind not in (None, "cylinder") or center is not None or size is not None:
                raise ValueError(
                    "with target, leave kind, center and size out (the facet sets them)"
                )
            if axis is not None or inner_radius is not None:
                raise ValueError(
                    "with target, leave axis and inner_radius out (the facet sets them)"
                )
            kind = "cylinder"
            center, axis, size, inner_radius = self._ring_around(project_id, target, wall)
            name = name or f"ring around {target.strip()} (wall {float(wall):g})"
        mode = mode or ("keep_in" if target is not None else "keep_out")
        if mode not in ("keep_in", "keep_out"):
            raise ValueError(f"mode must be keep_in or keep_out, got {mode!r}")
        want = {"box": 3, "sphere": 1, "cylinder": 2}
        if kind not in want:
            raise ValueError(f"kind must be box, sphere or cylinder, got {kind!r}")
        if center is None or size is None:
            raise ValueError("center and size are required (or target + wall for a ring)")
        c = _finite_vec(center, 3, "center")
        dims = _finite_vec(size, want[kind], "size")
        if (dims <= 0).any():
            raise ValueError(f"size must be > 0, got {dims.tolist()}")
        if axis is not None and kind != "cylinder":
            raise ValueError("axis applies to cylinders only (boxes are axis aligned)")
        ratio = None
        if inner_radius is not None:
            if kind != "cylinder":
                raise ValueError("inner_radius applies to cylinders only")
            if not np.isfinite(inner_radius) or not 0 < inner_radius < dims[0]:
                raise ValueError(
                    f"inner_radius must be > 0 and below the radius {dims[0]:g}, got {inner_radius}"
                )
            ratio = float(inner_radius) / float(dims[0])
        rot = np.eye(3)
        if kind == "cylinder" and axis is not None:
            rot = _rotation_y_to(_axis_vec(axis))
        if kind == "box":
            scale = dims
        elif kind == "sphere":
            scale = np.repeat(dims[0], 3)
        else:
            scale = np.array([dims[0], dims[1], dims[0]])
        m = np.eye(4)
        m[:3, :3] = rot @ np.diag(scale)
        m[:3, 3] = c
        shown = kind if ratio is None else "ring"
        prim = _unit_primitive(kind) if ratio is None else _unit_ring(ratio)
        info = self.store.add_mesh(to_stl_bytes(prim), f"unit-{shown}.stl")
        label = name or f"{mode.replace('_', '-')} {shown}"
        ref = self.add_ref_model(
            project_id,
            RefModel(id="", name=label, mesh_id=info.id, mode=mode, transform=m.T.ravel().tolist()),
        )
        project = self.store.get_project(project_id)
        index = next(i for i, r in enumerate(project.ref_models) if r.id == ref.id)
        body = f"B{index + 2}"
        out: dict[str, Any] = {"ref_model": ref, "body": body, "kind": shown, "mode": mode}
        if ratio is not None:
            out["radius"], out["inner_radius"], out["height"] = (
                float(dims[0]),
                float(inner_radius),
                float(dims[1]),
            )
            out["center"], out["axis"] = c.tolist(), (rot @ np.array([0.0, 1.0, 0.0])).tolist()
        try:
            warnings = [w for w in self.zone_cover_warnings(project_id) if w.split(" ")[0] == body]
        except (ProjectInvalid, ValueError, MemoryError):
            warnings = []  # voxel_stats reports why the project does not build
        if warnings:
            out["warnings"] = warnings
        return out

    def _ring_around(
        self, project_id: str, target: str, wall: float
    ) -> tuple[list[float], list[float], list[float], float]:
        """(center, axis, [outer radius, height], inner radius) of a ring of `wall` around the
        cylinder facet(s) `target`, spanning the facet's length along its axis."""
        if not np.isfinite(wall) or wall <= 0:
            raise ValueError(f"wall must be > 0 (world units), got {wall}")
        sel = self.label_selection(project_id, target).model_dump()
        _, domain = self._domain(project_id)
        found = _selection_faces(sel, domain)
        if found is None:
            raise ValueError(f"{target} has no surface triangles")
        mesh, ids = found
        try:
            axes = hole_axes(mesh, ids)
        except ValueError as exc:
            raise ValueError(f"{target} is not a cylinder (a hole or boss wall): {exc}") from exc
        if len(axes) != 1:
            raise ValueError(f"{target} is {len(axes)} separate holes: one ring per add_zone call")
        ax = axes[0]
        verts = np.asarray(mesh.vertices)[np.unique(np.asarray(mesh.faces)[ids])]
        t = (verts - ax.point) @ ax.direction
        lo, hi = float(t.min()), float(t.max())
        if not hi - lo > 0:
            raise ValueError(f"{target} has no length along its axis")
        center = ax.point + 0.5 * (lo + hi) * ax.direction
        r = float(ax.radius)
        # a hair shorter than the facet: an end face on element centres must not add a layer
        length = (hi - lo) * (1 - 1e-6)
        return center.tolist(), ax.direction.tolist(), [r + float(wall), length], r

    def zone_cover_warnings(self, project_id: str) -> list[str]:
        """Keep-in zones (B#) that bury the surface a load or support is on (`_zone_cover`)."""
        project, domain = self._domain(project_id)
        cover = self._zone_cover(project, domain)
        return [row["text"] for row in cover] + self._zone_bore_fills(project, domain, cover)

    def _zone_bore_fills(self, project: Any, domain: Any, cover: list[dict]) -> list[str]:
        """Keep-in zones that fill a hole of the design no load or support already reports
        (`_zone_cover`): the optimizer then treats the bore as solid, the export trim reopens it."""
        world = domain.meshes_world.get(DESIGN)
        if domain.zone is None or world is None:
            return []
        reported = {
            (row["zone"], int(f))
            for row in cover
            for f in row["item"].selection.model_dump().get("facet_ids", [])
            if row["item"].selection.model_dump().get("mesh_id") == DESIGN
        }
        out: list[str] = []
        for facets, ids, bore in self.store.design_bores(project.design_mesh.mesh_id, world):
            names = "S" + ",S".join(str(f + 1) for f in facets)
            for z, frac in _zones_beyond(world, ids, domain).items():
                zone = domain.zone_labels[z]
                if domain.zone_modes[z] != "keep_in" or any((zone, f) in reported for f in facets):
                    continue
                out.append(
                    f"{zone} fills the hole {names} (radius {bore.axis.radius:.3g}, {frac:.0%} of "
                    "its wall buried): the optimizer treats the bore as solid material, the "
                    "exported part reopens it to the CAD wall (on through the zone past an open "
                    "end); to keep material round the hole "
                    'and the hole open use a ring, add_zone(target="S#", wall=...), or a '
                    "cylinder with inner_radius"
                )
        return out

    @staticmethod
    def _zone_cover(project: Any, domain: Any) -> list[dict]:
        """Keep-in zones that bury a load's or support's S# faces: the cells just outside the
        faces are forced solid, so those nodes become interior and drop out (a bearing load on a
        filled bore fails). One row per (item, zone) covering >= 20 % of the faces' area."""
        if domain.zone is None:
            return []
        out: list[dict] = []
        items = [("L", i, x) for i, x in enumerate(project.loads)]
        items += [("F", i, x) for i, x in enumerate(project.supports)]
        for prefix, i, item in items:
            sel = item.selection.model_dump()
            found = _selection_faces(sel, domain)
            if found is None:
                continue
            fracs = _zones_beyond(*found, domain)
            surface = (
                "S" + ",S".join(str(int(f) + 1) for f in sel["facet_ids"])
                if sel.get("kind") == "facets" and sel.get("mesh_id") == DESIGN
                else "its surface"
            )
            for z, frac in fracs.items():
                if domain.zone_modes[z] != "keep_in":
                    continue
                lab = f"{prefix}{i + 1}"
                bearing = prefix == "L" and getattr(item, "distribution", "") == "bearing"
                what = "its bearing load fails" if bearing else f"{lab} loses those nodes"
                zone = domain.zone_labels[z]
                text = (
                    f"{zone} buries {frac:.0%} of {lab}'s surface ({surface}): the zone fills "
                    f"the space beyond the face, so its nodes become interior and {what}; to "
                    'keep a hole open use a ring, add_zone(target="S#", wall=...), or a '
                    "cylinder with inner_radius"
                )
                out.append(
                    {"item": item, "label": lab, "zone": zone, "bearing": bearing, "text": text}
                )
        return out

    def selection(self, project_id: str) -> dict:
        """What the viewer has selected: current labels + entity rows; `stale` = picks whose
        entity is gone, `renamed` = {old: new} for picks whose label shifted after a removal."""
        return ent.selection_details(self.store, project_id)

    # ---- case files ---------------------------------------------------------------------------

    def load_case(self, path: str | os.PathLike) -> Project:
        """Read a case file (a `ProjectIn`, or a run.json), upload its meshes, store the project.

        `design_mesh.path` / `ref_models[].path` are relative to the case file. Selection
        shorthands (see `expand_selection`) are accepted.
        """
        p = Path(path).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"case file not found: {p}")
        raw = json.loads(p.read_text())
        if isinstance(raw, dict) and isinstance(raw.get("project"), dict) and "run" in raw:
            raw = raw["project"]  # a run.json written by `topop run`
        if not isinstance(raw, dict):
            raise ValueError("a case file must be a JSON object (ProjectIn)")  # noqa: TRY004
        for key in _ENVELOPE:  # a saved Project document is also accepted as a case
            raw.pop(key, None)
        for key in ("loads", "supports"):
            for item in raw.get(key) or []:
                if isinstance(item, dict) and isinstance(item.get("selection"), dict):
                    item["selection"] = expand_selection(item["selection"])
        body = ProjectIn.model_validate(raw)
        return self.store.create_project(self._materialize(body, p.resolve().parent))

    EMBED_DIR = "topop_meshes"

    def _embed_mesh(self, mesh_id: str | None, base: Path) -> str | None:
        """Copy a stored mesh that has no source file (add_zone / thicken_region bodies, REST
        uploads) to `base`/topop_meshes/<id>.<type>, so the case file does not depend on this data
        dir; the same bytes, so loading it gives the same mesh id. Returns the copy's path."""
        if not mesh_id:
            return None
        try:
            file_type = self.store._mesh_meta(mesh_id).get("file_type")
            data = (self.store.mesh_dir / f"{mesh_id}.{file_type}").read_bytes()
        except (NotFoundError, OSError):
            return None
        dest = base / self.EMBED_DIR / f"{mesh_id}.{file_type}"
        try:
            if not (dest.is_file() and dest.read_bytes() == data):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
        except OSError:
            return None
        return str(dest)

    def _portable_paths(self, body: Any, base: Path) -> None:
        """Set every mesh `path` of a project (in place) to its source file, relative to `base`
        when it lies below it (absolute otherwise); a mesh without a source file is copied next
        to `base` (`_embed_mesh`)."""
        for ref in [r for r in (body.design_mesh, *body.ref_models) if r is not None]:
            src = ref.path or self._mesh_source(ref.mesh_id) or self._embed_mesh(ref.mesh_id, base)
            if src:
                try:
                    rel = os.path.relpath(src, base)
                except ValueError:  # different drive
                    rel = str(src)
                ref.path = str(src) if rel.startswith("..") else rel

    def save_case(self, project_id: str, path: str | os.PathLike) -> str:
        """Write the project as a case file; mesh `path`s are relative to the case file."""
        project = self.store.get_project(project_id)
        body = ProjectIn.model_validate(project.model_dump(exclude=_ENVELOPE))
        out = Path(path).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        self._portable_paths(body, out.parent)
        body_json = body.model_dump(mode="json", exclude_none=True)
        out.write_text(pretty_json(body_json) + "\n")
        return str(out)


__all__ = [
    "OUTPUT_FILES",
    "NotFoundError",
    "ProjectInvalid",
    "Session",
    "expand_selection",
    "explain_validation_error",
    "parse_selection",
    "pretty_json",
]


# params that change how a run is computed or stopped, not the optimum it heads for
_RUN_CONTROL = {"max_iter", "tol", "solver", "dtype", "density_every"}


def _warm_key(p: Project, rmin: bool = True) -> str:
    """What must match for a run's density to be a good start for another (`warm_source`);
    rmin=False leaves rmin out (it follows the grid when a min_feature is set)."""
    items = {"id", "name"}
    params = _RUN_CONTROL if rmin else _RUN_CONTROL | {"rmin"}
    return json.dumps(
        {
            "design": p.design_mesh.model_dump() if p.design_mesh is not None else None,
            "material": p.material.model_dump(),
            "params": p.params.model_dump(exclude=params),
            "loads": [ld.model_dump(exclude=items) for ld in p.loads],
            "supports": [sp.model_dump(exclude=items) for sp in p.supports],
        },
        sort_keys=True,
    )


def _rmin_follows(rec: RunRecord, feature: float) -> bool:
    """Whether run `rec` had the rmin that min_feature `feature` gives on its grid."""
    if rec.info.stats is None:
        return False
    rmin = max(MIN_RMIN, feature / (2.0 * rec.info.stats.h))
    return abs(rec.project.params.rmin - rmin) <= 1e-9 * rmin


def _zones_key(p: Project) -> list[dict]:
    """Keep-in/keep-out zones and reference models as far as they shape the problem (not their
    id, name or viewer visibility)."""
    return [m.model_dump(exclude={"id", "name", "visible"}) for m in p.ref_models]


def part_numbers(mech: dict, with_cases: bool = False) -> tuple[dict, list[str]]:
    """({"grey", "solid", "grey_fraction", "solid_case_compliance"}, warnings) of the part cut at
    density 0.5 (RunInfo.checks["mechanics"]): grey = the SIMP compliance of the returned design,
    solid = the cut's (None when it loses a load path or its solve did not converge)."""
    out: dict[str, Any] = {}
    warnings: list[str] = []
    if "grey_fraction" in mech:
        out["grey_fraction"] = mech["grey_fraction"]
    if "compliance" in mech:
        # the returned design (history[-1] is the design at the start of the last iteration)
        out["grey"] = mech["compliance"]
    if "solid_compliance" in mech:
        out["solid"] = mech["solid_compliance"]
        if "solid_case_compliance" in mech and with_cases:
            out["solid_case_compliance"] = mech["solid_case_compliance"]
    elif mech.get("solid_broken"):
        out["solid"] = None
        warnings.append(
            "the part cut at density 0.5 loses a load path (a load or support on void, or a "
            "member below 0.5): its compliance is unbounded; see checks and result_preview"
        )
    elif mech.get("solid_unconverged"):
        out["solid"] = None
        warnings.append(
            "the solve of the part cut at density 0.5 did not converge, so compliance.solid is "
            "unknown; compare by compliance.grey, or re-run with dtype='float64' / solver='direct'"
        )
    if mech.get("grey_fraction", 0.0) > GREY_WARN:
        warnings.append(
            f"{100 * mech['grey_fraction']:.0f} % of the free cells are grey (0.1-0.9): "
            "compliance.grey is the SIMP value, compare runs by compliance.solid; "
            "heaviside=true gives a crisper part"
        )
    return out, warnings


def strength_of(ss: dict) -> dict:
    """Will it hold, from `Session.stress_summary`: material, peak_stress (boundary-condition
    singularities left out), max_displacement, yield, safety_factor and verdict when known."""
    strength = {
        "material": ss["material"]["name"],
        "peak_stress": ss.get("max_excluding_bc", ss["max"]),
        **{
            k: ss[k]
            for k in ("max_displacement", "solid_max_displacement", "safety_factor", "verdict")
            if k in ss
        },
    }
    if "yield" in ss["material"]:
        strength["yield"] = ss["material"]["yield"]
    if "displacement_note" in ss:
        strength["displacement_note"] = ss["displacement_note"]
    return strength


def stress_limit_miss(ss: dict, g: float | None) -> str | None:
    """The warning of a run that missed its stress_limit (constraint g > STRESS_FEAS_TOL): how
    far, where (next to a load or support, or in the free design) and what to change."""
    limit = ss.get("stress_limit")
    if g is None or limit is None or g <= STRESS_FEAS_TOL:
        return None
    msg = (
        f"stress limit NOT met (constraint {g:.3g} > {STRESS_FEAS_TOL:g}): max {ss['max']:.4g} = "
        f"{ss['max_over_limit']:.2f} x the limit {limit:g} at {[round(v, 3) for v in ss['location']]}"
    )
    rest = ss.get("max_excluding_bc_over_limit")
    if ss.get("at_bc") and rest is not None:
        kind = ss.get("at_bc_kind", "load or support")
        spread = {
            "load": "spread the load (larger patch, distribution='bearing')",
            "support": "a larger support patch",
        }.get(kind, "a larger load/support patch (distribution='bearing' for a load)")
        msg += f", next to a {kind}: a boundary-condition singularity"
        if rest <= 1.0:
            msg += (
                f" that no volfrac removes; away from it the part meets the limit "
                f"(max_excluding_bc {rest:.2f} x the limit). Judge max_excluding_bc or try {spread}"
            )
        else:
            msg += (
                f", but away from it the part misses the limit too (max_excluding_bc {rest:.2f} "
                f"x the limit). The volume is capped at volfrac, so more iterations rarely help: "
                f"raise volfrac or the limit; {spread} only lowers the peak at the boundary"
            )
    elif "at_bc" in ss:
        msg += (
            " in the free design. The volume is capped at volfrac, so more iterations rarely "
            "help: raise volfrac or the limit"
        )
    else:  # the run's meshes are gone: where the peak is relative to loads/supports is unknown
        msg += (
            ". The volume is capped at volfrac, so more iterations rarely help: raise volfrac or "
            "the limit"
        )
    return msg + "."


_MECHANICS = (
    "compliance",
    "max_displacement",
    "solid_compliance",
    "solid_case_compliance",
    "solid_max_displacement",
    "solid_broken",
    "solid_unconverged",
    "grey_fraction",
)


def mechanics(result: Any) -> dict:
    """`OptimizeResult` end-of-run numbers (RunInfo.checks["mechanics"]); {} if it has none."""
    out = {}
    for key in _MECHANICS:
        v = getattr(result, key, None)
        if v is not None and v is not False:
            out[key] = list(v) if isinstance(v, tuple) else v
    return out


def _finite_vec(v: Sequence[float], n: int, what: str) -> np.ndarray:
    a = np.asarray(v, dtype=float).ravel()
    if a.shape != (n,) or not np.isfinite(a).all():
        raise ValueError(f"{what} must be {n} finite numbers, got {list(v)!r}")
    return a


THIN_LAYERS = 3  # fewer element layers than this through the part: warn
HOLE_VOXELS = 1.4  # loaded/supported hole radius under this many h (< ~3 voxels across): warn


def resolution_warnings(project: Any, domain: Any) -> list[str]:
    """Under-resolution: most of the part only 1-2 element layers thick (a thin plate, whatever
    bosses or ribs it carries), or a hole a load or support sits on with a radius under 1.4 h (it
    lands on a few node lines)."""
    h = float(domain.grid.h)
    eal = int(project.grid.elements_along_longest)
    out: list[str] = []
    active = np.pad(np.asarray(domain.active, dtype=bool), 1)
    if active.any():
        # taxicab depth d of each element; the deepest one within 1 cell is the local wall
        # (2d-1 or 2d layers there); the median over the elements is the typical wall
        depth = ndimage.distance_transform_cdt(active, metric="taxicab")
        local = ndimage.maximum_filter(depth, size=3)[active]
        layers = 2 * int(np.median(local))
        if layers < THIN_LAYERS:
            need = int(np.ceil(eal * (THIN_LAYERS + 1) / layers))
            out.append(
                f"most of the part is at most {layers} element layers thick at h = {h:.3g} (a "
                "thin plate): bending and hole bearing are poorly resolved; use "
                f"elements_along_longest >= {need} (check est_bytes)"
            )
    seen: set[str] = set()
    for prefix, items in (("L", project.loads), ("F", project.supports)):
        for i, item in enumerate(items):
            sel = item.selection.model_dump()
            found = _selection_faces(sel, domain)
            if found is None:
                continue
            try:
                axes = hole_axes(*found)
            except ValueError:
                continue  # not a cylinder
            for ax in axes:
                r = float(ax.radius)
                key = f"{r:.6g}"
                if r >= HOLE_VOXELS * h or key in seen:
                    continue
                seen.add(key)
                need = int(np.ceil(eal * 1.5 * h / r))
                out.append(
                    f"{prefix}{i + 1} is on a hole of radius {r:.3g}, only {r / h:.2g} voxels at "
                    f"h = {h:.3g}: the hole is a few voxels wide and its load or support lands on "
                    f"a few node lines; use elements_along_longest >= {need} (check est_bytes)"
                )
    return out


def _axis_vec(axis: Sequence[float] | str) -> np.ndarray:
    if isinstance(axis, str):
        named = {"x": [1.0, 0, 0], "y": [0, 1.0, 0], "z": [0, 0, 1.0]}
        key = axis.strip().lower()
        sign = -1.0 if key.startswith("-") else 1.0
        if key.lstrip("+-") not in named:
            raise ValueError(f"axis must be x, y, z or 3 numbers, got {axis!r}")
        return sign * np.asarray(named[key.lstrip("+-")])
    return _finite_vec(axis, 3, "axis")


def _zones_beyond(mesh: trimesh.Trimesh, ids: np.ndarray, domain: Any) -> dict[int, float]:
    """{zone index: area fraction} of the triangles `ids` whose cell half a voxel beyond the face
    (along its outward normal) is forced solid by that zone; fractions under 20 % are left out."""
    if domain.zone is None or not len(ids):
        return {}
    grid, h = domain.grid, float(domain.grid.h)
    shape = np.asarray(grid.shape)
    solid = np.asarray(domain.active, dtype=bool) & (np.asarray(domain.passive) == 1)
    normals = np.asarray(mesh.face_normals)[ids]
    pts = np.asarray(mesh.triangles_center)[ids] + 0.5 * h * normals
    area = np.asarray(mesh.area_faces)[ids]
    if not area.sum() > 0:
        return {}
    cell = np.floor((pts - np.asarray(grid.origin)) / h).astype(np.int64)
    ok = ((cell >= 0) & (cell < shape)).all(axis=1)
    owner = np.full(len(ids), -1, dtype=np.int64)
    idx = tuple(cell[ok].T)
    owner[ok] = np.where(solid[idx], domain.zone[idx], -1)
    out = {}
    for z in np.unique(owner[owner >= 0]):
        frac = float(area[owner == z].sum() / area.sum())
        if frac >= 0.2:
            out[int(z)] = frac
    return out


def _selection_faces(
    sel: Mapping[str, Any], domain: Any
) -> tuple[trimesh.Trimesh, np.ndarray] | None:
    """(world mesh, triangle ids) of a facets/faces selection; None for other kinds and for ids
    the mesh does not have (voxel_stats reports those)."""
    if sel.get("kind") not in ("facets", "faces"):
        return None
    try:
        sel = facets_to_faces(sel, domain.meshes_world, domain.meshes_raw)
    except (ValueError, LookupError):
        return None
    mesh = domain.meshes_world.get(sel.get("mesh_id"))
    if mesh is None:
        return None
    if sel.get("kind") == "facets":
        try:
            ids = facet_faces(mesh, float(sel.get("angle_deg", 5.0)), sel.get("facet_ids", []))
        except (ValueError, LookupError):
            return None
    else:
        ids = np.asarray(sel.get("face_ids", []), dtype=np.int64)
    ids = np.asarray(ids, dtype=np.int64)
    ids = ids[(ids >= 0) & (ids < len(mesh.faces))]
    return (mesh, ids) if ids.size else None


def _rotation_y_to(axis: np.ndarray) -> np.ndarray:
    """Rotation taking +Y to `axis` (Rodrigues)."""
    n = float(np.linalg.norm(axis))
    if n == 0:
        raise ValueError("axis must not be zero")
    a, y = axis / n, np.array([0.0, 1.0, 0.0])
    v, c = np.cross(y, a), float(y @ a)
    if c < -1 + 1e-12:  # -Y: half turn about X
        return np.diag([1.0, -1.0, -1.0])
    k = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + k + k @ k / (1 + c)


def _unit_primitive(kind: str) -> trimesh.Trimesh:
    """Unit box (side 1, centred), sphere (radius 1), cylinder (radius 1, height 1, axis Y)."""
    if kind == "box":
        return trimesh.creation.box(extents=(1.0, 1.0, 1.0))
    if kind == "sphere":
        return trimesh.creation.icosphere(subdivisions=3, radius=1.0)
    cyl = trimesh.creation.cylinder(radius=1.0, height=1.0, sections=48)  # axis Z
    cyl.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
    return cyl


def _unit_ring(inner: float, sections: int = 48) -> trimesh.Trimesh:
    """Unit cylinder (radius 1, height 1, axis Y) with a bore of radius `inner`: the bore polygon
    is circumscribed, so the ring never reaches inside that radius."""
    r_min = min(inner / np.cos(np.pi / sections), 0.999)
    ring = trimesh.creation.annulus(r_min=r_min, r_max=1.0, height=1.0, sections=sections)
    ring.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
    return ring
