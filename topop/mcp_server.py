"""MCP server (stdio) over `topop.agent.Session`: drive the whole workflow without the GUI.

Every tool returns plain JSON-able dicts (or an `Image`); failures raise `ToolError` so the model
sees the real message. Tool docstrings are the agent's manual.
"""

import contextlib
import functools
import inspect
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import anyio
import anyio.to_thread
from mcp.server.mcpserver import Context, Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent
from pydantic import ValidationError

from topop import __version__, materials
from topop import entities as ent
from topop.agent import (
    GREY_WARN,
    OUTPUT_FILES,
    ProjectInvalid,
    Session,
    explain_validation_error,
    parse_selection,
    pretty_json,
    rmin_warning,
)
from topop.core.optimize import STRESS_FEAS_TOL
from topop.server.build import (
    TYPICAL_STOP,
    TYPICAL_STOP_PROJECTION,
    core_load,
    resolve_sel,
    rmin_refusal,
    rmin_warning,
    typical_total_seconds,
)
from topop.server.schemas import (
    IDENTITY,
    LoadSpec,
    MeshRef,
    Project,
    ProjectIn,
    RefModel,
    RunInfo,
    SupportSpec,
    SymmetrySpec,
)
from topop.server.ui_resource import open_standalone, standalone_hint

INSTRUCTIONS = """\
top-op: 3D topology optimization (voxel SIMP compliance minimisation). You do all the work through
these tools; the user sees a viewer in their browser (show_model) with NUMBERED entities that both of you use
to talk about the part:
  S1, S2.. surfaces of the design mesh (planes, cylinders/holes, other; S<n> = facet id n-1 of
           describe_mesh, largest first, the same numbers every session)
  B1, B2.. bodies: B1 the design part, B2.. reference bodies (keep_in solid / keep_out void zones,
           also those from add_zone and thicken_region); warnings name zones by B#
  L1.. loads and F1.. supports (fixtures) you created, drawn as arrows / pins, one per connected
           patch (they renumber after a removal)
  R1, R2.. result regions of a finished run: members (length, thickness), plates (length x width,
           wall thickness, normal), nodes, blobs; keep-in cells belong to their B#, not to an R#
WORKFLOW
1. load_mesh (or open_sample / load_case) -> create_project -> show_model(project_id). Always show
   the model before setting up loads, and again after every change worth seeing.
2. Ask the user which surfaces carry the loads and which are fixed: they click them in the viewer
   or name them ("S3 is bolted, push down on S7"). Call get_selection to read what they clicked
   (labels plus geometry); never guess a surface the user can point at.
3. add_support(project_id, target="S3") / add_load(project_id, target="S7,S8", force=[0,0,-100]).
   Confirm back by label ("F1 clamps S3; L1 pushes S7 down with 100 N") and check the node counts.
   A lever, pole or pin off the part is ONE load: add_load(..., point=[x,y,z]) (and moment=[..]);
   distribution="area" for a pressure on a face, "bearing" for a pin in a hole. If add_load
   returns an "error", the load cannot be applied: remove it and add it differently.
   Raw selections (normal / plane / box ...) remain for things no surface covers.
4. voxel_stats (size, est_total_s, warnings) -> run (coarse first: 30-40 elements, or max_iter 4 as
   a smoke test) -> read the run's message, checks and warnings (separate bodies, floating keep-ins,
   loads on void, sealed cavities) -> show_model(run_id=...) to show the result and its R# regions.
5. Discuss the result by R#: lengths, thicknesses, which members join (list_entities kind="regions",
   describe_entity). To keep or reinforce a member: thicken_region(project_id, "R2", extra=...)
   locks it as solid (a new keep_in body B#); mode="keep_out" forbids material there. Then re-run.
   Clearance or must-keep volumes of your own: add_zone (box / sphere / cylinder, keep_in|keep_out);
   material around a bolt/pin hole: add_zone(target="S#", wall=...) (a ring; the bore stays open).
6. export_stl (trims to the CAD surface by default; fill_cavities=true fills sealed voids) /
   export_files. Quote result_stress_summary's max_excluding_bc when at_bc is true.
Remove loads, supports or reference bodies by label with remove_entities (or remove_load "L1").
Optional design rules via set_params: symmetry (mirror planes), stress_limit (von Mises, forces the
mma optimizer; check it with result_stress_summary) and overhang (additive-manufacturing build
direction). STEP files load like meshes (surfaces = exact B-rep faces) only with the optional step
extra, which the Claude plugin and extension lack: if load_mesh says so, ask for an STL export.
Units: whatever the mesh is in; E, forces and lengths must be consistent (compliance is in those units).
Will it hold: set_material (PLA, PETG, ABS, Al6061, steel in N/mm/MPa: confirm the units with the user)
and the run's `strength` gives max_displacement, safety_factor and a verdict.
Size: keep active elements <= ~150k on a 16 GB machine (voxel_stats shows n_active, memory and time
estimates); 30-40 elements along the longest side to debug a setup, 60-100 for a real result. rmin is
in voxels: set_params(min_feature=...) (mesh units) keeps the member size, and the design, the same
when you change the resolution.
The viewer runs in the user's browser: show_model serves it from this process and opens it (once
per project); its text lists every entity and gives the URL. preview_mesh / result_preview render
PNGs.
Licence: top-op is free for non-commercial use (PolyForm Noncommercial); commercial use needs a
licence key (see the about tool). Nothing is ever blocked.
"""

SELECTION_HELP = """\
SELECTION: a JSON object; "kind" picks the shape. Coordinates are in the mesh's own units, in WORLD
space: the mesh as the project places it (design_transform applied). describe_mesh(mesh_id,
project_id=...) lists the facets in that frame; without project_id its normals/centroids/bboxes are the
raw file's, which only agree while the design_transform is the identity. Facet ids agree in both frames.
 facets   {"kind":"facets","facet_ids":[0,3]}   facet ids from describe_mesh: coplanar groups and cylinders
          (same angle_deg, default 5); for STEP meshes the ids are exact B-rep faces. A hole = the facet
          with kind "cylinder" and the radius you want; facet_faces(mesh_id, facet_id) lists its triangles
 normal   {"kind":"normal","direction":[0,0,1],"angle_deg":10,"within":[[xmin,ymin,zmin],[xmax,ymax,zmax]]}
          surface faces pointing within angle_deg of direction ("within" optionally clips to a box)
 plane    {"kind":"plane","point":[0,0,0],"normal":[1,0,0],"tol":0}   surface nodes on the plane x=0
          (tol 0 = the one node layer nearest the plane, +-h/2); needs no mesh
 box      {"kind":"box","min":[x,y,z],"max":[x,y,z]}   or "center":[..] with "size":[sx,sy,sz]
 sphere   {"kind":"sphere","center":[x,y,z],"radius":r}
 cylinder {"kind":"cylinder","center":[x,y,z],"radius":r,"height":h,"axis":"z"}   axis is x|y|z or a
          vector; the height runs along the axis, centred on `center`
 faces    {"kind":"faces","face_ids":[...]}   raw triangle ids (what the GUI produces); avoid
mesh_id (faces/facets/normal) defaults to "design", the project's design mesh ("ref:<id>" = a reference model).
Primitives pick the SURFACE grid nodes inside them ("surface_only": false adds interior nodes).
Canonical primitive form (what is stored): "transform" = 16 floats COLUMN-MAJOR (three.js
Matrix4.toArray(); translation = elements 12,13,14) plus "size": box = unit cube centred at the origin
scaled by size; sphere radius = size[0]; cylinder axis = local Y, radius size[0], height size[1].
PITFALL (within): grid nodes lie up to h/2 outside the true surface and `within` clips strictly on node
coordinates, so pad every box derived from the mesh bbox by one voxel h on each side (h is in voxel_stats;
about longest_side / elements_along_longest) and re-check after changing the resolution.
Check the returned node count/bbox: 0 nodes means the selection missed."""


def _round(obj: Any, sig: int = 6) -> Any:
    """Floats to `sig` significant digits (keeps tool output short); containers recursed."""
    if isinstance(obj, float):
        return float(f"{obj:.{sig}g}")
    if isinstance(obj, dict):
        return {k: _round(v, sig) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_round(v, sig) for v in obj]
    return obj


def _dump(model: Any) -> dict:
    return model.model_dump(mode="json")


def _absolute(path: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute():
        raise ValueError(
            f"path must be absolute: {path!r} would be resolved against the MCP server's working "
            f"directory ({Path.cwd()}), not yours"
        )
    return p


def _output_path(path: str, suffix: str, overwrite: bool) -> Path:
    """An absolute `path` ending in `suffix` that is new, or an existing regular file of that type
    when `overwrite` is set. Anything else is refused (ValueError)."""
    p = _absolute(path)
    if p.suffix.lower() != suffix:
        raise ValueError(f"{p}: the file name must end in {suffix}")
    if p.is_symlink():
        raise ValueError(f"{p} is a symbolic link; refusing to write through it")
    if p.exists():
        if not p.is_file():
            raise ValueError(f"{p} exists and is not a regular file")
        if not overwrite:
            raise ValueError(f"{p} already exists; pass overwrite=true to replace it")
    return p


def _extras(session: Session, p: Project) -> dict:
    """Per-project state outside ProjectIn: the material with name / yield, min_feature."""
    out: dict[str, Any] = {"material": session.material(p.id)}
    feature = session.min_feature(p.id)
    if feature is not None:
        out["min_feature"] = feature
    return out


def _brief(p: Project, session: Session | None = None) -> dict:
    """Project summary without the (possibly long) selections."""
    out = {
        "project_id": p.id,
        "name": p.name,
        "design_mesh": _dump(p.design_mesh) if p.design_mesh else None,
        "ref_models": [
            {"id": r.id, "name": r.name, "mesh_id": r.mesh_id, "mode": r.mode} for r in p.ref_models
        ],
        "grid": _dump(p.grid),
        "material": _dump(p.material),
        "params": _dump(p.params),
        "loads": [
            {"id": x.id, "name": x.name, "case": x.case, "force": x.force, "kind": x.selection.kind}
            for x in p.loads
        ],
        "supports": [
            {"id": x.id, "name": x.name, "fix": x.fix, "kind": x.selection.kind} for x in p.supports
        ],
    }
    return {**out, **_extras(session, p)} if session is not None else out


def _render(result: Any) -> Any:
    """dict results become compact JSON text (the SDK's default puts every number on its own line)."""
    return pretty_json(_round(result), width=220) if isinstance(result, dict) else result


def _guard(fn: Callable) -> Callable:
    """Expected failures become ToolError (the model sees the message); crashes stay crashes."""

    def explain(exc: BaseException) -> ToolError:
        if isinstance(exc, ProjectInvalid):
            return ToolError(
                "project is not runnable: "
                + "; ".join(exc.issues)
                + ". Fix with add_load/add_support/remove_*; voxel_stats shows what each resolves to."
            )
        if isinstance(exc, ValidationError):
            return ToolError(f"invalid input: {explain_validation_error(exc)}")
        if isinstance(exc, MemoryError):
            return ToolError(f"out of memory: {exc}. Lower elements_along_longest (set_grid).")
        text = str(exc.args[0]) if isinstance(exc, LookupError) and exc.args else str(exc)
        return ToolError(text or type(exc).__name__)

    expected = (ValueError, LookupError, OSError, MemoryError)
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def awrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return _render(await fn(*args, **kwargs))
            except ToolError:
                raise
            except expected as exc:
                raise explain(exc) from exc

        return awrapper

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return _render(fn(*args, **kwargs))
        except ToolError:
            raise
        except expected as exc:
            raise explain(exc) from exc

    return wrapper


def _stored_outcome(info: RunInfo) -> dict:
    """outcome / message / wall_s from the run record (a run of another process or session)."""
    out: dict[str, Any] = {}
    if info.outcome is not None:
        out["outcome"] = info.outcome
    if info.message:
        out["message"] = info.message
    if info.finished_at:
        try:
            wall = datetime.fromisoformat(info.finished_at) - datetime.fromisoformat(
                info.created_at
            )
            out["wall_s"] = wall.total_seconds()
        except ValueError:
            pass
    return out


def _typical_stop(params: Any) -> float:
    return TYPICAL_STOP_PROJECTION if params.heaviside else TYPICAL_STOP


def progress_message(r: Any, total: int, typical: int, elapsed: float, t_iters: list) -> str:
    """Text of the per-iteration progress notification: the iterate, then elapsed time, s/it
    (median of the last 3) and the time left to a typical plateau stop (`typical` iterations)
    and to max_iter."""
    msg = f"it {r.it}/{total}: compliance {r.compliance:.4g}, volume {r.volume:.3f}"
    if r.stress_max is not None:
        msg += f", stress_max {r.stress_max:.4g}"
    recent = sorted(t_iters[-3:])
    spi = recent[len(recent) // 2] if recent else 0.0
    left = max(0, total - r.it) * spi
    msg += f"; {_duration(elapsed)} elapsed, {spi:.2g} s/it"
    if r.it < typical:
        msg += f", ~{_duration((typical - r.it) * spi)} left (at most {_duration(left)})"
    else:
        msg += f", at most {_duration(left)} left"
    return msg


def _duration(s: float) -> str:
    return f"{s:.0f} s" if s < 120 else f"{s / 60:.1f} min"


def summarize_run(session: Session, info: RunInfo) -> dict:
    """Run result for the model: outcome, convergence numbers, thinned history (<= 12 its: all)."""
    hist = info.history
    keep = [r for i, r in enumerate(hist) if i == 0 or r.it % 10 == 0 or i == len(hist) - 1]
    if len(hist) <= 12:  # short runs: every iteration
        keep = hist
    out: dict[str, Any] = {
        "run_id": info.id,
        "project_id": info.project_id,
        "status": info.status,
        **_stored_outcome(info),
        **session.run_outcome(info.id),
        "iterations": len(hist),
        "history": [_dump(r) for r in keep],
    }
    origin = session.warm_origin(info.id)
    if origin is not None:
        out["warm_started_from"] = origin
    if hist:
        out["compliance"] = {"first": hist[0].compliance, "last": hist[-1].compliance}
        out["volume"] = hist[-1].volume
        out["change"] = hist[-1].change
        out["stress_max"] = hist[-1].stress_max  # von Mises of the last evaluated design
        out["constraint"] = hist[
            -1
        ].constraint  # stress constraint g (<= 0 satisfied), null if none
        if hist[-1].case_compliance is not None:
            out["case_compliance"] = hist[-1].case_compliance
        if hist[-1].case_stress_max is not None:
            out["case_stress_max"] = hist[-1].case_stress_max
        if "case_compliance" in out or "case_stress_max" in out:
            out["cases"] = session.run_cases(info.id)  # project case number of each entry
    if info.stats:
        s = info.stats
        params = session.run_project(info.id).params
        out["grid"] = {
            "shape": [s.nx, s.ny, s.nz],
            "h": s.h,
            "n_active": s.n_active,
            "min_member": 2 * params.rmin * s.h,  # about the thinnest feature the filter allows
        }
        out["warnings"] = s.warnings
    c = info.checks or {}
    if "n_bodies" in c:  # the part thresholded at 0.5: separate bodies, cavities, bare loads
        cav = c.get("cavities") or {}
        out["checks"] = {
            "threshold": c.get("threshold"),
            "n_bodies": c.get("n_bodies"),
            "face_pieces": c.get("face_pieces"),
            "cavities": cav.get("count", 0),
            "cavity_volume": cav.get("volume", 0.0),
        }
        out["warnings"] = [*out.get("warnings", []), *c.get("warnings", [])]
    _part_numbers(out, c.get("mechanics") or {})
    if info.error:
        out["error"] = info.error
    if info.status == "done":
        _strength(session, info, out)
        out["next"] = (
            "show_model(run_id=...) to show the result and its numbered regions (R#) to the "
            "user; result_preview(run_id) for a PNG; result_stress_summary(run_id) for the "
            "stress field; export_stl(run_id, path) to save it."
        )
    return _round(out)


def _part_numbers(out: dict, mech: dict) -> None:
    """solid_compliance / grey_fraction of the thresholded part (RunInfo.checks["mechanics"])."""
    if "grey_fraction" in mech:
        out["grey_fraction"] = mech["grey_fraction"]
    if "compliance" in out and "compliance" in mech:
        # the returned design (history[-1] is the design at the start of the last iteration)
        out["compliance"]["grey"] = mech["compliance"]
    if "solid_compliance" in mech and "compliance" in out:
        out["compliance"]["solid"] = mech["solid_compliance"]
        if "solid_case_compliance" in mech and "case_compliance" in out:
            out["solid_case_compliance"] = mech["solid_case_compliance"]
    elif mech.get("solid_broken"):
        if "compliance" in out:
            out["compliance"]["solid"] = None
        _warn(
            out,
            "the part cut at density 0.5 loses a load path (a load or support on void, or a "
            "member below 0.5): its compliance is unbounded; see checks and result_preview",
        )
    elif mech.get("solid_unconverged"):
        if "compliance" in out:
            out["compliance"]["solid"] = None
        _warn(
            out,
            "the solve of the part cut at density 0.5 did not converge, so compliance.solid is "
            "unknown; compare by compliance.grey, or re-run with dtype='float64' / solver='direct'",
        )
    if mech.get("grey_fraction", 0.0) > GREY_WARN:
        _warn(
            out,
            f"{100 * mech['grey_fraction']:.0f} % of the free cells are grey (0.1-0.9): "
            "compliance.grey is the SIMP value, compare runs by compliance.solid; "
            "heaviside=true gives a crisper part",
        )


def _strength(session: Session, info: RunInfo, out: dict) -> None:
    """`strength` (will it hold) and the stress-limit-missed warning of a finished run."""
    try:
        ss = session.stress_summary(info.id)
    except (ValueError, OSError, LookupError):
        return
    peak = ss.get("max_excluding_bc", ss["max"])
    strength = {
        "material": ss["material"]["name"],
        "peak_stress": peak,  # max_excluding_bc: boundary-condition singularities left out
        **{k: ss[k] for k in ("max_displacement", "safety_factor", "verdict") if k in ss},
    }
    if "yield" in ss["material"]:
        strength["yield"] = ss["material"]["yield"]
    if "displacement_note" in ss:
        strength["displacement_note"] = ss["displacement_note"]
    out["strength"] = strength
    g = out.get("constraint")
    limit = ss.get("stress_limit")
    if g is None or limit is None or g <= STRESS_FEAS_TOL:
        return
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
    _warn(out, msg + ".")


def _warn(out: dict, msg: str) -> None:
    out["warnings"] = [*out.get("warnings", []), msg]


def _log(msg: str) -> None:
    # stderr only: stdout is the stdio transport. Hosts (e.g. Claude Desktop) keep it in their log.
    print(f"top-op: {msg}", file=sys.stderr, flush=True)


def create_server(session: Session | None = None) -> MCPServer:
    """The MCP server; one `Session` (default store, `TOPOP_DATA_DIR` respected) per process."""
    session = session or Session()

    server = MCPServer("top-op", instructions=INSTRUCTIONS, version=__version__)

    def tool(extra: str = ""):
        def deco(fn: Callable) -> Callable:
            doc = inspect.cleandoc(fn.__doc__ or "")
            server.add_tool(
                _guard(fn),
                name=fn.__name__,
                description=f"{doc}\n\n{extra}" if extra else doc,
                structured_output=False,
            )
            return fn

        return deco

    # ---- meshes ---------------------------------------------------------------------------------

    @tool()
    def load_mesh(path: str) -> dict:
        """Load an STL/OBJ/3MF/PLY file, or a STEP file (.step/.stp, needs the optional STEP extra), from
        disk. Returns its mesh_id plus faces, bbox, volume and whether it is watertight (a
        non-watertight design voxelizes poorly); STEP meshes also report source "step" and
        n_brep_faces. The id is a content hash, so loading the same file again returns the same id.
        Units are whatever the file is in (STEP: as OpenCascade reports them, usually mm)."""
        return _round(_dump(session.load_mesh(path)))

    @tool()
    def describe_mesh(
        mesh_id: str, angle_deg: float = 5.0, top: int = 30, project_id: str | None = None
    ) -> dict:
        """Mesh info plus the facet table that lets you name faces without seeing them. Each row has
        id, n_faces, area, kind, unit normal, centroid and bbox [[min],[max]]. kind is "plane" (a group
        of coplanar triangles, neighbours within angle_deg of each other; has a normal), "cylinder"
        (a hole, boss or round fillet: has `axis` (unit vector) and `radius`; normal [0,0,0]) or
        "other" (curved, normal [0,0,0]). To select a hole, take the cylinder facet with the right
        radius and axis. Ids are ranks by area, largest first, stable for a given angle_deg. STEP
        meshes list their exact B-rep faces instead (angle_deg is ignored, each row also has
        `brep_face`, the face index in the file, and ids never renumber). `top` rows are returned
        (0 = all). Select a facet with {"kind":"facets","facet_ids":[id],"angle_deg":<same>}. Combine
        with preview_mesh to check what you picked.
        FRAME: selections (`direction`, `within`, plane `point`, primitives) are WORLD coordinates,
        the mesh as the project places it (design_transform / reference-model transform applied).
        Without project_id the geometry here is the raw file's ("frame": "mesh"); pass project_id
        to get it in world coordinates ("frame": "world"; mesh_id may then also be "design" or
        "ref:<id>"). Use the world table whenever the project has a design_transform. Facet ids are
        the same in both frames."""
        data = session.describe_mesh(mesh_id, angle_deg, top, project_id)
        optional = ("axis", "radius", "brep_face")
        data["facets"] = [
            {k: v for k, v in f.items() if k not in optional or v is not None}
            for f in data["facets"]
        ]
        return _round(data)

    @tool()
    def facet_faces(mesh_id: str, facet_id: int, angle_deg: float = 5.0) -> dict:
        """Triangle ids (the mesh's face indices, as drawn by preview_mesh and used by the raw
        {"kind":"faces"} selection) that make up one facet of describe_mesh. facet_id is the `id`
        column; use the same angle_deg as for describe_mesh (STEP meshes ignore it: the facet is the
        B-rep face). Returns n_faces and face_ids. You rarely need this: selecting
        {"kind":"facets","facet_ids":[facet_id]} does the same server-side. Unknown ids raise."""
        faces = session.facet_faces(mesh_id, facet_id, angle_deg)
        return {
            "mesh_id": mesh_id,
            "facet_id": facet_id,
            "angle_deg": angle_deg,
            "n_faces": len(faces),
            "face_ids": faces,
        }

    @tool()
    def preview_mesh(mesh_id: str, view: str = "iso") -> Image:
        """PNG render of a mesh so you can look at it. view: iso, +x, -x, +y, -y, +z, -z. The image
        shows the bbox frame and an X(red) Y(green) Z(blue) axis triad; the bbox size and min corner
        are printed in the top-left corner."""
        return Image(data=session.preview_mesh(mesh_id, view), format="png")

    # ---- projects -------------------------------------------------------------------------------

    @tool()
    def create_project(
        name: str,
        design_mesh_id: str,
        elements_along_longest: int = 60,
        volfrac: float = 0.3,
        penal: float = 3.0,
        rmin: float = 2.0,
        max_iter: int = 100,
        E: float | None = None,
        nu: float | None = None,
        design_transform: list[float] | None = None,
        material: str | None = None,
        yield_strength: float | None = None,
    ) -> dict:
        """Create a project around a loaded design mesh. The design volume is voxelized into cubes;
        elements_along_longest sets the resolution (4..600; 30-40 to debug, 60-100 for results; keep
        n_active <= ~150k on 16 GB, see voxel_stats). volfrac = target material fraction of the free
        volume, penal = SIMP penalty (3), rmin = density-filter radius in VOXELS (1 < rmin <= 50;
        1.5-3; features thinner than about 2*rmin voxels cannot appear), max_iter. material: a
        preset (PLA, PETG, ABS, Al6061, steel: E, nu and yield in N, mm, MPa, so the mesh must be
        in mm and forces in N; confirm the units with the user) or "custom" with E and
        yield_strength; E / nu (Young's modulus, Poisson ratio) override the preset. Without them E is 1 ("not set"):
        stresses are still right (they do not depend on E) but displacements are only relative.
        See set_material. design_transform (optional, 16 floats column-major, default identity)
        moves/rotates/scales the mesh. Returns the project summary; add supports and loads next."""
        if (why := rmin_refusal(rmin)) is not None:
            raise ValueError(why)
        # validate the whole material before anything is stored (no orphan project on an error)
        mat_fields: dict[str, float] = {}
        if material is not None:
            values = materials.preset(material)[1]
            if values is None and E is None:
                raise ValueError('material="custom" needs E (and yield_strength)')
            if values is not None:
                mat_fields = {"E": values["E"], "nu": values["nu"]}
        mat_fields.update({k: v for k, v in (("E", E), ("nu", nu)) if v is not None})
        if yield_strength is not None and yield_strength <= 0:
            raise ValueError("yield_strength must be > 0")
        spec = ProjectIn.model_validate(
            {
                "name": name,
                "design_mesh": MeshRef(
                    mesh_id=design_mesh_id, transform=design_transform or list(IDENTITY)
                ),
                "grid": {"elements_along_longest": elements_along_longest},
                "material": mat_fields,
                "params": {
                    "volfrac": volfrac,
                    "penal": penal,
                    "rmin": rmin,
                    "max_iter": max_iter,
                },
            }
        )
        project = session.create_project(spec)
        if material is not None or yield_strength is not None or E is not None or nu is not None:
            project = session.set_material(
                project.id, material=material, yield_strength=yield_strength, E=E, nu=nu
            )
        out = _brief(project, session)
        note = rmin_warning(project.params.rmin)
        if note:
            out["warning"] = note
        return out

    @tool()
    def get_project(project_id: str) -> dict:
        """The full project document: design mesh, reference models, grid, material (with its
        preset name and yield, see set_material), params, min_feature when set, and every
        load/support with its selection JSON."""
        p = session.get_project(project_id)
        return {**_dump(p), **_extras(session, p)}

    @tool()
    def list_projects() -> dict:
        """Projects in the store (shared with `topop serve`): id, name, counts. Use to resume work."""
        return {
            "projects": [
                {
                    "project_id": p.id,
                    "name": p.name,
                    "updated_at": p.updated_at,
                    "n_loads": len(p.loads),
                    "n_supports": len(p.supports),
                    "n_ref_models": len(p.ref_models),
                }
                for p in session.list_projects()
            ]
        }

    @tool()
    def set_params(
        project_id: str,
        volfrac: float | None = None,
        penal: float | None = None,
        rmin: float | None = None,
        max_iter: int | None = None,
        tol: float | None = None,
        move: float | None = None,
        heaviside: bool | None = None,
        continuation: bool | None = None,
        solver: Literal["auto", "amg", "direct"] | None = None,
        dtype: Literal["float64", "float32"] | None = None,
        optimizer: Literal["oc", "mma"] | None = None,
        symmetry: list[SymmetrySpec] | None = None,
        stress_limit: float | None = None,
        stress_pnorm: float | None = None,
        overhang: Literal["+x", "-x", "+y", "-y", "+z", "-z", "none"] | None = None,
        min_feature: float | None = None,
    ) -> dict:
        """Change optimizer parameters; omitted ones keep their value. volfrac (0..1) target volume
        fraction of free elements; penal (1..6) SIMP penalty; rmin (1 < rmin <= 50, 1.5-3) filter
        radius in voxels: the thinnest member is about 2*rmin*h, so at a fixed rmin a finer grid gives
        thinner members and another topology than the coarse preview. min_feature (mesh units,
        0 removes it): minimum member size instead of rmin; sets rmin = min_feature / (2 h)
        (>= 1.5) and keeps it after set_grid, so coarse and fine runs match; an explicit rmin
        replaces it;
        max_iter (1..2000); tol (0.01): a run converges when the largest density change of an
        iteration is below tol, or on the objective plateau (compliance within 0.1 % over the last
        10 iterations with no downward trend worth 0.1 % in 20 more, all at the final penal /
        projection / p-norm, volume met, stress feasible; the run message then says how many cells
        still change by more than tol, and how many of those flip-flop or drift). move = OC move
        limit (0.2; cells that flip-flop at it get their own move halved). heaviside = projection
        for crisper edges: beta doubles 1 -> 64 on a schedule fitted to max_iter (done by about
        70 % of it, at iteration 61 at the earliest; a shorter run ends with "projection
        unfinished (beta=N of 64)" in its message); continuation = ramp penal 1 -> penal over 20
        iterations (helps avoid local minima); solver auto|amg|direct; dtype float32 halves memory.
        optimizer: "oc" (default, volume constraint only, fastest) or "mma" (handles the stress
        constraint; slower per iteration).
        symmetry: mirror planes, e.g. [{"axis":"y","position":null}]; position is a world coordinate
        (null = centre of the design's bbox, snapped to the nearest voxel boundary or centre). The
        design variables are tied across each plane, so the result is exactly mirror-symmetric. Use it
        only when loads, supports and domain are symmetric too, or when the part must take each
        load case and its mirror image (the design is then a compromise): voxel_stats and run warn
        per plane about a load case whose mirror image is neither +F nor -F of a case, supports
        (node sets or fix flags) without a mirror image, an asymmetric domain and keep_in/keep_out
        bodies (B#) that are not mirror-symmetric. Keep-in cells are mirrored (their mirror images,
        about every plane, are made solid too) for the run. Pass [] to remove all planes.
        stress_limit: von Mises limit, force/length^2 in the mesh's units (MPa for N and mm;
        independent of E); pass 0 to remove it. Sets a p-norm aggregated stress constraint on the
        design and forces optimizer mma; material moves to where stress concentrates, at the same
        volume (usually at some cost in stiffness). The volume stays capped at volfrac, so a limit
        the volume cannot carry is missed: run then warns "stress limit NOT met"; raise volfrac
        or the limit. Check it afterwards: run reports `stress_max` and `constraint` (g <= 0 means
        satisfied, within 0.01) and result_stress_summary gives the field's max and where it is.
        Stresses are voxel stresses: sharp corners and point-like loads/supports overshoot, so
        give some margin.
        stress_pnorm (4..256, default 64): FINAL exponent of the p-norm continuation, which starts
        at min(8, stress_pnorm) and doubles up to it as the run settles. The move limit is capped
        at 0.1 (0.05 once g > -0.1); while the constraint stays far from active (g < -0.3 for 5
        iterations) the stress row is dropped (no adjoint solve, the full move) until g > -0.2, and
        it is always on for the last 5 iterations and before a stop. Rarely needs changing.
        overhang: additive-manufacturing build direction ("+z" = printed upward): a 45-degree
        overhang filter keeps every material voxel supported from below. The base plate is the
        domain's min face along that axis for "+x/+y/+z" and its max face for "-x/-y/-z" (the part
        must be able to grow from there; no support structures are generated, so keep the supports
        or loads sensible); pass "none" to remove it. voxel_stats and run echo these as warnings.
        Returns the new params."""
        clear = [
            name
            for name, off in (
                ("stress_limit", stress_limit == 0),
                ("overhang", overhang == "none"),
                ("min_feature", min_feature == 0),
            )
            if off
        ]
        p = session.set_params(
            project_id,
            clear=clear,
            stress_limit=None if stress_limit == 0 else stress_limit,
            stress_pnorm=stress_pnorm,
            overhang=None if overhang == "none" else overhang,
            min_feature=min_feature or None,
            optimizer=optimizer,
            symmetry=None if symmetry is None else [s.model_dump() for s in symmetry],
            volfrac=volfrac,
            penal=penal,
            rmin=rmin,
            max_iter=max_iter,
            tol=tol,
            move=move,
            heaviside=heaviside,
            continuation=continuation,
            solver=solver,
            dtype=dtype,
        )
        out = {"project_id": p.id, "params": _dump(p.params)}
        feature = session.min_feature(p.id)
        if feature is not None:
            out["min_feature"] = feature
        note = rmin_warning(p.params.rmin)
        if note:
            out["warning"] = note
        return _round(out)

    @tool()
    def set_grid(
        project_id: str, elements_along_longest: int | None = None, padding: int | None = None
    ) -> dict:
        """Change the voxel resolution: elements_along_longest (4..600) cubes along the longest
        bbox side (h = side / that), padding = empty voxels around the model (default 1). Selections
        that use `within` boxes must be re-checked afterwards (h changed): see voxel_stats.
        Cost grows with the cube of the resolution; check n_active, est_bytes and est_sec_per_iter
        in voxel_stats (<= ~150k active elements on 16 GB). With a min_feature set (set_params)
        rmin is rescaled to the new voxel size; the result then also gives min_feature and rmin."""
        p = session.set_grid(
            project_id, elements_along_longest=elements_along_longest, padding=padding
        )
        out = {"project_id": p.id, "grid": _dump(p.grid)}
        feature = session.min_feature(p.id)
        if feature is not None:
            out["min_feature"] = feature
            out["rmin"] = p.params.rmin
        return _round(out)

    @tool()
    def set_material(
        project_id: str,
        material: str | None = None,
        yield_strength: float | None = None,
        E: float | None = None,
        nu: float | None = None,
    ) -> dict:
        """Isotropic material, so a run can say whether the part holds. material: a preset in N,
        mm, MPa (PLA E 3500 yield 50, PETG 2100/45, ABS 2200/40, Al6061 (T6) 68900/276, steel
        (mild) 210000/250; nu included); this assumes the mesh is in mm and forces in N, so
        confirm the units with the user, and the user's own datasheet values beat these typical
        ones (printed parts are weaker across layers). "custom" = your own E plus yield_strength.
        E (> 0) and nu (0..0.5) override the preset; yield_strength alone sets the yield (same
        units as E). Stress does not depend on E; displacement and compliance scale with 1/E.
        Runs then report max_displacement and safety_factor = yield / peak stress (boundary
        singularities excluded) with a verdict; a yield_strength change applies to finished
        runs, an E/nu change needs a re-run. Returns the material."""
        p = session.set_material(
            project_id, material=material, yield_strength=yield_strength, E=E, nu=nu
        )
        return {"project_id": p.id, "material": session.material(p.id)}

    def _target_or_selection(project_id: str, target: str | None, selection: dict | None) -> Any:
        if (target is None) == (selection is None):
            raise ValueError(
                "give exactly one of target (surface labels such as 'S3' or 'S3,S5-S7', see "
                "show_model / list_entities) or selection (a JSON selection)"
            )
        if target is not None:
            return session.label_selection(project_id, target)
        return parse_selection(selection)

    @tool(SELECTION_HELP)
    def add_load(
        project_id: str,
        force: list[float],
        target: str | None = None,
        selection: dict | None = None,
        case: int = 0,
        name: str = "",
        moment: list[float] | None = None,
        point: list[float] | None = None,
        distribution: Literal["uniform", "area", "bearing"] = "uniform",
    ) -> dict:
        """Apply a force (and optionally a moment) to the surface nodes of `target` or of a
        `selection`. target = surface labels from show_model / list_entities / get_selection, e.g.
        "S7" or "S7,S9-S11" (stored as a facets selection on the design mesh); selection = a JSON
        selection (below) for regions no surface covers. Give exactly one.
        force = TOTAL force vector [fx,fy,fz] on the part, in your unit system (e.g. N).
        moment = TOTAL moment vector [mx,my,mz] (force x length, e.g. N*mm when lengths are mm),
        right-hand rule: [0,0,5] turns counter-clockwise about +z seen from +z. Without `point` it
        acts about the (weighted) centroid of the selected nodes (a bearing load: about the hole
        axis, so a pin force has no moment about the pin). A pure torque (force [0,0,0]
        with a moment) is allowed.
        point = [x,y,z] world point where force AND moment act: a remote load, e.g. a lever, pole,
        tyre patch or pin centre off the part. It is moved onto the selection exactly (adds
        (point - centroid) x force to the moment), so a force at a point far away needs no hand
        built couples, and it is recomputed on every resolution.
        Nodal split (RBE3-like spider): node i gets w_i*force + w_i*(theta x r_i) with r_i the arm
        from the centroid, so the nodes carry exactly the total force and moment. A moment needs
        nodes that are not all on one line (or the moment must not be about that line). The
        spider spreads a moment along the rigid rotation (shear along the surface included), like
        a bonded or press-fit part; a loose pin or pole that only pushes on the wall where it
        touches loads the part more locally and less stiffly (bearing, or separate contact
        patches), so for a slip fit check both.
        distribution = how the weights w_i are taken: "uniform" (default) = equal per node;
        "area" = per node tributary surface area, i.e. a uniform pressure/traction (use it for
        distributed loads on a face: deck, floor, pressure; uniform over-loads the face edges);
        "bearing" = pin/bolt bearing on a HOLE: only the half of the bore wall the force pushes
        into is loaded, cosine-weighted (max where the wall faces the force), times the area.
        For bearing target the hole's surface (S# of kind cylinder, several holes allowed) or a
        cylinder selection on the bore's axis (only the wall facing the axis is loaded: end faces
        and outer surfaces inside the cylinder carry nothing); needs a non-zero force that is
        not along the hole axis.
        EXAMPLE lever (mm, N): a camera on a pole in a socket whose wall is S8 (socket axis
        x=-40, y=0, top at z=50); the camera sits 1.14 m above the socket top. A 3.5 N sideways
        sway at the camera = add_load(target="S8", force=[0,3.5,0], point=[-40,0,1190]): the
        socket wall carries 3.5 N plus the ~4.0e3 N*mm lever moment, no hand-built couples. That
        spider is a BONDED (glued, press-fit) pole; a pole that slips into the socket only pushes
        on the walls it touches, so for a slip fit use distribution="bearing" with the same point
        (or run both and keep the design that is stiff under both: the spider design was ~30 %
        softer under contact loads in a trial). Check "applied".moment_at_centroid in the reply.
        EXAMPLE pin: a clevis pin in bore S16 pulling 35.6 kN along +z =
        add_load(target="S16", force=[0,0,35600], distribution="bearing").
        Loads with the same `case` act together; compliance is summed over cases (use different
        cases for load scenarios that never occur at the same time). Returns the stored load with
        its id and label (L#) and what it resolved to; confirm it to the user by label. If the
        load cannot be applied (bearing on a surface that is not a hole, a moment on one node,
        ...) the reply has an "error": the load is stored but run refuses it, so fix it
        (remove_load, add again) before running. With a moment, point or distribution the reply
        has "applied": n_loaded (nodes that carry force: about half the bore for bearing),
        loaded_bbox, the weighted centroid and moment_at_centroid (the total moment the part
        gets there, the lever moment of `point` included: check it), and warnings (e.g. a
        bearing force largely along the hole axis)."""
        sel = _target_or_selection(project_id, target, selection)
        stored = session.add_load(
            project_id,
            LoadSpec(
                id="",
                name=name,
                selection=sel,
                force=force,
                case=case,
                moment=moment or [0.0, 0.0, 0.0],
                point=point,
                distribution=distribution,
            ),
        )
        project = session.get_project(project_id)
        index = next(i for i, x in enumerate(project.loads) if x.id == stored.id)
        out = {
            "label": f"L{index + 1}",
            "load": _dump(stored),
            "resolved": _resolved(project_id, stored.selection),
        }
        problem = _load_problem(project_id, stored)
        if not problem:
            try:
                applied = session.load_applied(project_id, stored.id)
            except (ValueError, LookupError):
                applied = {}
            if applied:
                out["applied"] = _round(applied)
        if problem:
            out["error"] = (
                f"{problem}. L{index + 1} is stored but run refuses it: remove_load it and add "
                "it again with another target or distribution"
            )
        return out

    @tool(SELECTION_HELP)
    def add_support(
        project_id: str,
        target: str | None = None,
        selection: dict | None = None,
        fix: list[bool] | None = None,
        name: str = "",
    ) -> dict:
        """Fix the surface nodes of `target` (surface labels such as "S3" or "S3,S4") or of a JSON
        `selection`; give exactly one. fix = [x,y,z] flags for the constrained translations
        (default [true,true,true] = fully clamped; [false,false,true] = only z is held, a roller).
        A project needs at least one support and one load, and the supports must stop all
        rigid-body motion. Returns the stored support with its id and label (F#)."""
        sel = _target_or_selection(project_id, target, selection)
        stored = session.add_support(
            project_id,
            SupportSpec(id="", name=name, selection=sel, fix=fix or [True, True, True]),
        )
        project = session.get_project(project_id)
        index = next(i for i, x in enumerate(project.supports) if x.id == stored.id)
        return {
            "label": f"F{index + 1}",
            "support": _dump(stored),
            "resolved": _resolved(project_id, stored.selection),
        }

    def _load_problem(project_id: str, ld: LoadSpec) -> str | None:
        """Why build would refuse this load (moment, point or distribution), else None."""
        if ld.distribution == "uniform" and ld.point is None and not any(ld.moment):
            return None
        try:
            _, domain = session._domain(project_id)
            nodes = resolve_sel(ld.selection.model_dump(), domain)
        except (ValueError, LookupError):
            return None  # reported by `resolved` / voxel_stats
        if not nodes.size:
            return None
        try:
            core_load(ld, nodes, domain, 0)
        except ValueError as exc:
            loads = session.get_project(project_id).loads
            index = next((i for i, x in enumerate(loads) if x.id == ld.id), -1)
            zones = [
                w.split(" buries ")[0]
                for w in session.zone_cover_warnings(project_id)
                if f" of L{index + 1}'s " in w
            ]
            return f"{exc}; {', '.join(zones)} fills that bore" if zones else str(exc)
        return None

    def _resolved(project_id: str, selection: Any) -> dict:
        try:
            out = _round(session.resolve(project_id, selection))
        except (ValueError, LookupError) as exc:
            return {"error": str(exc.args[0]) if isinstance(exc, LookupError) else str(exc)}
        if out["count"] == 0:
            out["hint"] = (
                "selects 0 nodes: check the coordinates, and pad `within` boxes by one voxel h"
            )
        return out

    @tool()
    def add_ref_model(
        project_id: str,
        mesh_id: str,
        mode: Literal["keep_in", "keep_out"],
        transform: list[float] | None = None,
        name: str = "",
    ) -> dict:
        """Add a reference body (a loaded mesh) as a passive region. keep_in = forced solid (e.g. a
        bolt boss that must exist; it also extends the domain); keep_out = forced void (clearance
        for another part; it never extends the domain). transform = 16 floats COLUMN-MAJOR (three.js
        Matrix4.toArray(): translation in elements 12,13,14, e.g. [1,0,0,0, 0,1,0,0, 0,0,1,0, tx,ty,tz,1];
        a uniform scale s puts s,s,s on the diagonal); default identity. Reference bodies are
        voxelized like the design, so thin ones need a fine enough grid; voxel_stats warns when one
        covers/removes nothing. Returns the reference model with its id."""
        stored = session.add_ref_model(
            project_id,
            RefModel(
                id="", name=name, mesh_id=mesh_id, mode=mode, transform=transform or list(IDENTITY)
            ),
        )
        return {
            "ref_model": _dump(stored),
            "selection_mesh_id": f"ref:{stored.id}",
        }

    @tool()
    def add_zone(
        project_id: str,
        kind: Literal["box", "sphere", "cylinder"] | None = None,
        center: list[float] | None = None,
        size: list[float] | None = None,
        mode: Literal["keep_in", "keep_out"] | None = None,
        axis: list[float] | Literal["x", "y", "z"] | None = None,
        name: str = "",
        inner_radius: float | None = None,
        target: str | None = None,
        wall: float | None = None,
    ) -> dict:
        """Add a keep_in (forced solid) or keep_out (forced void) zone as a new body B#, in WORLD
        coordinates (the frame of list_entities / describe_mesh with project_id). kind box: size =
        [sx, sy, sz] side lengths, axis aligned, centred on center; sphere: size = [radius];
        cylinder: size = [radius, height], centred on center, along axis ([x,y,z] or "x"/"y"/"z",
        default "y"); inner_radius makes it a ring (hollow cylinder). RING AROUND A HOLE (bolt,
        pin): add_zone(target="S8", wall=3) = a keep_in ring of wall thickness 3 around the
        cylinder facet S8, as long as the facet, leaving the bore empty (no kind/center/size).
        Use keep_out for clearance (a bolt head, a shaft, a mating part) and keep_in for material
        that must exist (a boss, a pad, a ring). keep_in also extends the design domain, so a
        SOLID keep_in over a hole fills the bore for the optimizer: loads/supports on it lose
        their nodes (bearing fails) and the part is optimized as if the hole were solid (the
        trimmed export reopens it); "warnings" names the load/support or hole a zone buries. mode
        defaults to keep_out (keep_in with target). Zones are voxelized like the design (an
        element is in when its centre is), so make them at least two elements thick; a face
        exactly on element centres counts on one side only (with a symmetry plane the run mirrors
        keep_in cells, and voxel_stats names the B#). Remove with remove_entities("B#"). Then
        show_model so the user sees the new B#."""
        out = session.add_zone(
            project_id, kind, center, size, mode, axis, name, inner_radius, target, wall
        )
        return _round({**out, "ref_model": _dump(out["ref_model"])})

    @tool()
    def remove_load(project_id: str, load_id: str) -> dict:
        """Remove a load by id or by label ("load1" or "L1"; see get_project / list_entities).
        The loads after it renumber (L3 becomes L2)."""
        return _brief(
            session.remove_load(project_id, session.item_id(project_id, "loads", load_id)), session
        )

    @tool()
    def remove_support(project_id: str, support_id: str) -> dict:
        """Remove a support by id or by label ("support1" or "F1"). The supports after it
        renumber."""
        sid = session.item_id(project_id, "supports", support_id)
        return _brief(session.remove_support(project_id, sid), session)

    @tool()
    def remove_ref_model(project_id: str, ref_id: str) -> dict:
        """Remove a reference model by id or by body label ("ref1" or "B2"; B1 is the design)."""
        rid = session.item_id(project_id, "ref_models", ref_id)
        return _brief(session.remove_ref_model(project_id, rid), session)

    @tool()
    def remove_entities(project_id: str, labels: str) -> dict:
        """Remove loads (L#), supports (F#) and reference bodies (B2.., not the design B1) named by
        label in one go, e.g. "L1,F2" or "L1-L3". Labels after the removed ones renumber, so call
        list_entities or show_model before using labels again. Returns what was removed and the
        project summary."""
        out = session.remove_labels(project_id, labels)
        return {"removed": out["removed"], "project": _brief(out["project"], session)}

    # ---- checking -------------------------------------------------------------------------------

    @tool()
    def voxel_stats(project_id: str) -> dict:
        """Voxelize the project (cached) and report: grid shape nx,ny,nz and voxel size h, n_active
        elements (free / passive solid / passive void), nodes, dofs, estimated memory (bytes),
        est_sec_per_iter, est_total_s (max_iter iterations plus set-up: an upper bound) and
        est_typical_s (a run that stops on the objective plateau, at about 70 % of max_iter, 85 %
        with heaviside: quote this one as the expected time), plus warnings (non-watertight mesh, disconnected parts, keep_in/keep_out
        bodies B# that cover nothing, too many elements, loads/supports that resolve to nothing,
        symmetry planes the loads/supports/keep-ins do not respect, and notes on parameters such
        as the mma optimizer being forced by a stress_limit or where the overhang base plate is).
        The time estimate counts the load cases, stress_limit (about x2), mma, overhang,
        heaviside, slender domains and low volfrac, for an otherwise idle 4-core machine: other
        jobs on the machine slow it down proportionally. Halving elements_along_longest cuts the
        time about 6x (more on slender parts); call voxel_stats again after set_grid to read the
        new est_total_s. `boundaries` lists, per load and support, the number of grid nodes it
        resolved to and their bbox, and for loads with a moment, point or distribution also
        moment / point / distribution, n_loaded and loaded_bbox (the nodes that carry force),
        the weighted centroid and moment_at_centroid: check these before running."""
        stats = session.voxel_stats(project_id)
        params = session.get_project(project_id).params
        typical = typical_total_seconds(params, stats.est_sec_per_iter)
        out = {**_dump(stats), "est_typical_s": typical}
        return _round({**out, "boundaries": session.boundaries(project_id)})

    @tool(SELECTION_HELP)
    def resolve_selection(project_id: str, selection: dict) -> dict:
        """Dry-run a selection on the project's grid without storing it: returns the number of
        grid nodes it picks, their bbox, centroid, a few sample coordinates and the voxel size h."""
        return _round(session.resolve(project_id, selection))

    # ---- running --------------------------------------------------------------------------------

    @tool()
    async def run(
        project_id: str,
        max_iter: int | None = None,
        warm_start: str = "auto",
        ctx: Context | None = None,
    ) -> dict:
        """Run the optimization and wait for it (minutes for large grids; a progress notification
        per iteration with elapsed time, s/it and the time left to a typical stop, which a
        warm-started run usually beats). max_iter overrides params.max_iter for this run only
        (e.g. 4 for a quick smoke test). warm_start: "auto" (default) starts from the density of
        this project's newest converged run when only the grid or keep-in/keep-out zones changed
        since (coarse-to-fine, thicken_region/add_zone: fewer iterations), else from uniform
        density; re-running an unchanged set-up repeats that run's start, so it gives the same
        result; "off" always starts uniform; a run_id starts from that run's density. A warm run
        names its source in warm_started_from and in the message ("warm-started from run <id>").
        Returns status (done | cancelled | error), outcome (converged | max_iter) and
        message (how it stopped: max change below tol, or the objective plateau with the number of
        cells still moving; "projection unfinished" when heaviside had no time to reach beta 64;
        stress and symmetry notes), compliance first/last (should fall and flatten; a warm start
        begins near the final value, so expect a small fall), volume
        (should sit at volfrac), change (largest density change of the last iteration; below tol,
        or above it after a plateau stop), compliance.grey (the SIMP value of the returned design)
        and compliance.solid (the part cut at density 0.5, as exported; null when that cut loses
        a load path or its solve did not converge) and grey_fraction (free cells at 0.1-0.9):
        compare runs by compliance.solid, the grey SIMP value misranks them; stress_max (max von
        Mises of the last evaluated design; force/length^2, MPa for N and mm, independent of E) and
        constraint (the stress constraint value when a stress_limit is set: <= 0 satisfied, null
        otherwise; above 0.01 a warning says where the peak is and what to change), `strength`
        (material, peak_stress = max without boundary-condition cells, max_displacement in mesh
        units, and with a yield from set_material: safety_factor = yield / peak_stress and a
        one-line verdict), grid.min_member (about 2*rmin*h), wall seconds, and the history every 10th iteration
        plus the last (with stress_max and constraint per iteration). With symmetry/overhang/
        stress_limit set the run is slower and may need 100+ iterations to settle. With several
        load cases, case_compliance / case_stress_max give the last iteration per case, in the
        order of `cases` (the project case numbers; compliance is their sum). `checks`
        describes the part thresholded at density 0.5 (n_bodies, face_pieces, sealed cavities)
        and `warnings` then also says when the result falls apart: a keep-in body or a piece not
        connected to the part, a load with nodes that touch no solid element, a support that no
        solid touches at all, sealed cavities (resin/powder traps). Act on those before
        exporting. A support face the part uses only in part is normal and not a warning.
        Raises with the issue list if the project is not runnable (no loads/supports, a
        selection that resolves to 0 nodes, ...)."""
        cancel = threading.Event()
        params = session.get_project(project_id).params
        total = max_iter or params.max_iter
        typical = round(_typical_stop(params) * total)
        t0 = time.monotonic()
        t_iters: list[float] = []

        def progress(r) -> None:
            if ctx is None:
                return
            t_iters.append(r.t_iter)
            msg = progress_message(r, total, typical, time.monotonic() - t0, t_iters)
            # best effort: never fail a run because a notification could not be sent
            with contextlib.suppress(Exception):
                anyio.from_thread.run(ctx.report_progress, r.it, total, msg)

        def work() -> RunInfo:
            return session.run(project_id, progress, cancel, max_iter, warm_start=warm_start)

        try:
            info = await anyio.to_thread.run_sync(work, abandon_on_cancel=True)
        except anyio.get_cancelled_exc_class():
            cancel.set()  # the client gave up: stop after the current iteration
            raise
        return summarize_run(session, info)

    @tool()
    def get_run(run_id: str) -> dict:
        """Status and history summary of a run (also works while another call is still running it)."""
        return summarize_run(session, session.get_run(run_id))

    @tool()
    def cancel_run(run_id: str) -> dict:
        """Ask a running optimization to stop after its current iteration; the result so far is kept."""
        return summarize_run(session, session.cancel(run_id))

    # ---- results --------------------------------------------------------------------------------

    @tool()
    def result_preview(
        run_id: str, threshold: float = 0.5, view: str = "iso", trim: bool | None = None
    ) -> list[Image | str]:
        """PNG render of a finished run: the optimized material in ORANGE over the original design
        ghosted in light grey. threshold (0..1) is the density cut (0.5 default; raise it to see
        only the dense core). view: iso, +x, -x, +y, -y, +z, -z. Look from several views to judge
        the load paths. trim is as in export_stl (default: on when the design mesh is watertight),
        so the render shows the part export_stl writes; trim=false shows the raw voxel surface."""
        png, warnings = session.render_result(run_id, threshold, view, trim)
        caption = (
            f"run {run_id}, view {view}, density threshold {threshold}: orange = optimized material, "
            "grey = original design"
        )
        notes = [f"warning: {w}" for w in warnings]
        return [Image(data=png, format="png"), "\n".join([caption, *notes])]

    @tool()
    def export_stl(
        run_id: str,
        path: str,
        threshold: float = 0.5,
        smooth: int = 0,
        trim: bool | None = None,
        overwrite: bool = False,
        fill_cavities: bool = False,
        drop_debris: bool = True,
    ) -> dict:
        """Write the result as a binary STL (marching-cubes iso-surface of the density at
        threshold; smooth = Laplacian smoothing iterations, 0-10, more shrinks thin members).
        trim (default: on when the design mesh is watertight) intersects the surface with the
        design mesh plus its keep-in bodies and subtracts the keep-out bodies (booleans in world
        space): the part never pokes outside the CAD surface, keeps its exact faces (flat mounting
        faces, hole walls) wherever material reaches them instead of the stair-stepped voxel skin,
        and keeps bosses/pads that keep-ins add outside the design (never filling a hole of the
        design, and keep-ins within a voxel of the design, e.g. thicken_region bodies, add no
        voxel steps). If a mesh is open or a boolean
        fails, the untrimmed STL is written (or that zone skipped) and the reason is returned
        under "warnings"; trim=false gives the raw voxel surface (narrower holes).
        path: ABSOLUTE (this server's working directory is not yours), ending in .stl; parent
        directories are created. An existing file is only replaced with overwrite=true (and only
        a regular .stl file). fill_cavities=true makes sealed internal voids solid before meshing
        (no trapped resin/powder, no inner cavity shells). drop_debris (default true) leaves out
        separate specks under 8 voxels that touch no load, support or keep-in (reported as
        debris_dropped). Returns path, byte size, triangle count, bodies (separate shells of the
        STL), cavity_shells, slivers_removed (degenerate shells dropped), filled_cavities,
        trimmed, and "warnings": why a trim was skipped plus the solid checks at this threshold
        (separate bodies, floating keep-ins, loads/supports with nodes on no solid element, sealed
        cavities)."""
        out = _output_path(path, ".stl", overwrite)
        data, warnings, report = session.export_stl_report(
            run_id, threshold, smooth, trim, fill_cavities, drop_debris
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        result: dict[str, Any] = {
            "path": str(out),
            "bytes": len(data),
            "triangles": (len(data) - 84) // 50,
            "bodies": report["bodies"],
            "cavity_shells": report["cavity_shells"],
            "trimmed": report["trimmed"],
        }
        if report.get("slivers_removed"):
            result["slivers_removed"] = report["slivers_removed"]
        if "filled_cavities" in report:
            result["filled_cavities"] = report["filled_cavities"]
        if "debris_dropped" in report:
            result["debris_dropped"] = report["debris_dropped"]
        warnings = [*warnings, *((report.get("checks") or {}).get("warnings") or [])]
        if report["bodies"] > 1:
            warnings.append(f"the STL has {report['bodies']} separate shells (bodies)")
        return _round({**result, "warnings": warnings} if warnings else result)

    @tool()
    def export_files(
        run_id: str,
        directory: str,
        threshold: float = 0.5,
        smooth: int = 0,
        trim: bool | None = None,
        overwrite: bool = False,
        fill_cavities: bool = False,
        drop_debris: bool = True,
    ) -> dict:
        """Write everything into a directory: result.stl, result.png (iso), result.vti (ParaView
        density + passive mask + von Mises "stress" cell data), density.npz (numpy arrays, with a
        "stress" key) and run.json (project + run record; `topop run run.json` re-runs it
        headlessly, from uniform density: a warm-started run comes out slightly different).
        trim (default on for a watertight design) clips result.stl (and the png) to the design
        surface, see export_stl; fill_cavities=true makes sealed internal voids solid in
        result.stl and the png (as export_stl does; result.vti / density.npz keep the optimizer's
        field); drop_debris as
        in export_stl. directory: ABSOLUTE (this server's working directory is not yours), created
        if missing; if any of those five files already exists nothing is written unless
        overwrite=true. Returns the written paths and, under "errors", any file that could not be
        made, under "warnings", why a trim was skipped and, under "checks", what the solid
        checks of result.stl found (separate bodies, cavities, loads on no solid element)."""
        out = _absolute(directory)
        if out.exists() and not out.is_dir():
            raise ValueError(f"{out} exists and is not a directory")
        for name in OUTPUT_FILES:
            _output_path(str(out / name), Path(name).suffix, overwrite)
        return session.write_outputs(
            run_id, out, threshold, smooth, trim, fill_cavities, drop_debris
        )

    @tool()
    def result_stress_summary(run_id: str) -> dict:
        """Von Mises stress of a finished run's final design (force/length^2 in the mesh's units,
        MPa for N and mm; it does not depend on E): `max`, `mean_solid` (mean
        over solid voxels, density >= 0.5), `location` = [x, y, z] of the element centre holding the
        max (world coordinates, mesh units) with its grid `cell`, and, when the project has a
        stress_limit, `stress_limit` and `max_over_limit`. The field is the density-weighted voxel
        stress, so grey voxels count less and sharp inner corners overshoot; use it to see whether
        a stress_limit held and where the hot spot is, then look at that place with result_preview.
        `at_bc` = true when the max sits on an element touching a load or support node: that peak
        is set by the point-like boundary condition (a singularity), not by the design; quote
        `max_excluding_bc` (with `location_excluding_bc`) against yield instead. `rho_at_max` is
        the density at the max: when it is below 0.5 that cell is void in the exported part, so
        quote `max_solid` / `location_solid` (solid cells only; `max_solid_excluding_bc` without
        the boundary-condition cells). With several load cases, `case_compliance` and
        `case_stress_max` give the values per case (boundary-condition peaks included), in the
        order of `cases` (the project case numbers). `material` (name, E, nu, yield),
        `max_displacement` (grey design) / `solid_max_displacement` (the part cut at 0.5), mesh
        units, and with a yield: `safety_factor` = yield / max_excluding_bc and a one-line
        `verdict` (holds >= 2, marginal 1-2, does NOT hold < 1).
        The full field is in result.vti ("stress") and density.npz."""
        return session.stress_summary(run_id)

    @tool()
    def generate_struts(
        run_id: str,
        mode: Literal["layout", "skeleton"] = "layout",
        sigma_allow: float = 20.0,
        target_volume: float | None = None,
        node_spacing: float | None = None,
        min_radius: float | None = None,
        max_bar_length: float | None = None,
        sample: Literal["solid", "active"] = "solid",
        path: str | None = None,
        overwrite: bool = False,
    ) -> dict:
        """Turn a finished run into an explicit strut (truss) structure: round bars with spherical
        joints, unioned with the keep-in bodies, clipped to the design, then voxelized and FE-solved.
        mode "layout" (default): minimum-volume truss over a ground structure of nodes at the
        loads, supports, keep-in boundaries and sampled from the SIMP solid (sample "active": the
        whole domain), every node pair within max_bar_length (default 0.4 x domain diagonal),
        node_spacing default 4 voxels (coarsened automatically while min-radius bars would exceed
        the volume). mode "skeleton": the medial axis of the SIMP solid, for results that already
        look like beams. Radii are scaled to target_volume (default: the SIMP material volume;
        <= 0 keeps the sigma_allow sizing), never below min_radius (default max(1, 0.8 h)).
        Returns n_bars, radii, volume vs simp_volume, compliance per load case vs simp_compliance
        (compliance_ratio < 1 = stiffer than SIMP), stress_max, watertight, n_bodies, warnings, and
        `files` (struts.stl / .json / .png in the data dir; GET /api/runs/{id}/struts.stl serves
        the same STL). path: optional ABSOLUTE .stl to also write the mesh to (overwrite=true to
        replace)."""
        out = _output_path(path, ".stl", overwrite) if path else None
        data = session.generate_struts(
            run_id,
            mode=mode,
            sigma_allow=sigma_allow,
            target_volume=target_volume,
            node_spacing=node_spacing,
            min_radius=min_radius,
            max_bar_length=max_bar_length,
            sample=sample,
        )
        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(Path(data["files"]["stl"]).read_bytes())
            data["path"] = str(out)
        return data

    @tool()
    def export_case(project_id: str, path: str, overwrite: bool = False) -> dict:
        """Save the project as a case file (JSON) that `topop run` and load_case read. Mesh files
        are referenced by the path they were loaded from: relative to the case file when they lie
        below its folder, absolute otherwise; meshes with no file of their own (bodies made by
        add_zone or thicken_region) are copied into a topop_meshes/ folder next to the case file
        (export_files does the same next to run.json), so the folder works on another machine.
        path: ABSOLUTE (this server's working directory is not yours), ending in .json; an
        existing file is only replaced with overwrite=true (and only a regular .json file).
        `topop run` starts from uniform density, so it does not repeat a warm-started run
        exactly."""
        out = _output_path(path, ".json", overwrite)
        return {"path": session.save_case(project_id, out)}

    @tool()
    def load_case(path: str) -> dict:
        """Load a case file (a ProjectIn JSON, or a run.json) as a new project. Mesh `path`s
        (absolute, or relative to the case file) are uploaded; selection shorthands are accepted. Returns the
        project summary."""
        return _brief(session.load_case(path), session)

    # ---- numbered entities and the viewer -------------------------------------------------------

    def _project_for(project_id: str | None, run_id: str | None) -> str:
        if project_id:
            return project_id
        if run_id:
            return session.get_run(run_id).project_id
        return session.default_project().id

    @tool()
    def show_model(
        project_id: str | None = None, run_id: str | None = None, select: str | None = None
    ) -> CallToolResult:
        """Open the project in the viewer in the user's browser (served from this process, opened
        once per project) and list its numbered entities: surfaces S#, bodies
        B#, loads L#, supports F#, and the result regions R# of the latest finished run (or of
        run_id). The user clicks entities to select them; read that with get_selection. Call it
        right after create_project, after adding loads/supports, and after a run. project_id
        defaults to the run's project, else the most recently changed project. select = labels
        to highlight for the user (e.g. "S3,S7"; replaces the current selection). The text result
        lists every entity and gives the viewer URL."""
        pid = _project_for(project_id, run_id)
        if select:
            ent.write_selection(session.store, pid, select, run_id, source="ai")
        model = session.entities(pid, run_id)
        sel = ent.selection_details(session.store, pid, model)
        browser = open_standalone(pid, model.live_run_id or model.run_id)
        # the port the browser uses, and why the viewer is not served if it is not
        hint = standalone_hint(pid, model.live_run_id or model.run_id, browser.get("error"))
        project = session.get_project(pid)
        head = f"project {pid} ({project.name})"
        if model.run_id:
            head += f", result regions from run {model.run_id}"
        if model.live_run_id:
            head += f"; run {model.live_run_id} is still going (the viewer follows it)"
        lines = [head, ent.entities_text(model)]
        labels = sel["labels"]
        lines.append(
            f"selected in the viewer: {ent.compress_labels(labels)}" if labels else
            "nothing selected yet: ask the user to click entities in the viewer or name them"
        )  # fmt: skip
        if sel["stale"]:
            lines.append(f"selection labels that no longer exist: {', '.join(sel['stale'])}")
        _log(f"viewer {browser}")
        if browser["opened"]:
            lines.append(f"viewer opened in the user's browser: {browser['url']}")
        elif browser["served"]:
            lines.append(f"viewer (already opened once, or no browser here; give the user the "
                         f"link): {browser['url']}")  # fmt: skip
        else:
            lines.append(f"viewer could not be started: {hint['how']}: "
                         f"{hint['standalone_url']}")  # fmt: skip
        structured = {
            "project_id": pid,
            # a live run: the viewer shows the part now and follows the run
            "run_id": model.live_run_id or model.run_id,
            "project_name": project.name,
            "counts": model.counts(),
            "selection": labels,
            "standalone": hint,
            "browser": browser,
        }
        return CallToolResult(
            content=[TextContent(type="text", text="\n".join(lines))],
            structured_content=structured,
        )

    @tool()
    def list_entities(
        project_id: str,
        kind: Literal["surfaces", "bodies", "loads", "supports", "regions"] | None = None,
        run_id: str | None = None,
        polylines: bool = False,
    ) -> dict:
        """The numbered entities of a project as JSON (all kinds, or one). surfaces: label S#,
        facet_id, kind plane|cylinder|sphere|other, area, centroid, bbox, normal (planes), axis +
        radius (cylinders: holes, bosses, fillets), n_triangles; all in WORLD coordinates. bodies:
        B1 design + reference bodies with role keep_in|keep_out and ref_id. loads: L#, id, force,
        direction, magnitude, case, targets (S# it acts on), moment / point / distribution when
        set, n_nodes, bbox, anchors (one grid node per connected patch of resolved nodes, nearest
        its centroid, so always on the part) and anchor (the largest patch's). supports: F#, id,
        fix, targets, normal, n_nodes, bbox, anchors, anchor. regions (latest finished run, or
        run_id): R#, kind member|plate|node|blob, length, thickness_mean, thickness_p10 (10th
        percentile: a robust minimum), thickness_min (world units), volume, centroid, n_voxels,
        neighbors (touching R#); plates also width and normal (outward), their thickness is the
        wall thickness and length x width their size. Keep-in cells are not in any region (they
        are their B#); mirror twins of a symmetric run report the same numbers. polylines=true
        adds each region's centre line (a plate's outline)."""
        regions = kind in (None, "regions")
        model = session.entities(project_id, run_id, regions=regions)
        return model.to_json(kind, polylines=polylines)

    @tool()
    def describe_entity(project_id: str, label: str, run_id: str | None = None) -> dict:
        """Details of one or more entities by label ("S3", "R2", "L1", "S3,S5-S7"): the
        list_entities row plus, for surfaces, the selection JSON a load/support on it stores and
        its triangle ids (first 500); for loads/supports, their stored selection; for regions, the
        full centre line (a plate's closed outline) and the volume share of the result."""
        model = session.entities(project_id, run_id)
        rows = model.lookup(label)
        project = session.get_project(project_id)
        out = []
        for row in rows:
            row = dict(row)
            prefix = row["label"][0]
            if prefix == "S":
                tris = model.surface_triangles(row["label"])
                row["selection"] = ent.surface_selection(model, row["label"]).model_dump()
                row["triangles"] = tris[:500].tolist()
                row["triangles_truncated"] = bool(tris.size > 500)
            elif prefix == "L":
                row["stored_selection"] = _dump(project.loads[int(row["label"][1:]) - 1].selection)
            elif prefix == "F":
                spec = project.supports[int(row["label"][1:]) - 1]
                row["stored_selection"] = _dump(spec.selection)
            elif prefix == "R":
                reg = next(r for r in model.region_objs if r.id == row["region_id"])
                row["polyline"] = reg.polyline.tolist()
                total = sum(r.volume for r in model.region_objs) or 1.0
                row["volume_share"] = reg.volume / total
            out.append(row)
        return {"project_id": project_id, "run_id": model.run_id, "entities": out}

    @tool()
    def get_selection(project_id: str | None = None) -> dict:
        """What the user has selected in the viewer: labels in click order,
        each with its entity row (geometry, ids), when it was set and by whom (viewer | ai), and
        `stale` labels that no longer exist (a load was removed, a new run renumbered R#). Call it
        whenever the user says "this", "these", "the one I clicked". project_id defaults to the
        most recently changed project."""
        pid = project_id or session.default_project().id
        out = session.selection(pid)
        if not out["labels"]:
            out["hint"] = (
                "nothing selected: ask the user to click entities in the viewer (show_model) "
                "or to name them (S#, B#, L#, F#, R#)"
            )
        return out

    @tool()
    def thicken_region(
        project_id: str,
        regions: str,
        extra: float = 0.0,
        mode: Literal["keep_in", "keep_out"] = "keep_in",
        run_id: str | None = None,
        name: str = "",
    ) -> dict:
        """Lock result regions as a passive body for the next run. regions = labels such as "R2"
        or "R1,R4" (latest finished run of the project, or run_id). keep_in (default): forced
        solid, grown by `extra` world units (mesh units, e.g. mm; 0 = as it is) and clipped to the
        design domain: use it to keep or reinforce a member the user likes. keep_out: forced
        void: use it to forbid material where a member was. The region is meshed and added as a
        reference body (a new B#), so it can be removed with remove_entities("B#") and survives
        grid changes. Returns the body label, ref_model, n_voxels and volume; re-run afterwards."""
        out = session.thicken_region(project_id, regions, extra, mode, run_id, name)
        return {**out, "ref_model": _dump(out["ref_model"])}

    # ---- meta -----------------------------------------------------------------------------------

    @tool()
    def about() -> dict:
        """top-op version, release date and commercial licence status of this installation
        (status: noncommercial | valid | expired | not_covered | invalid, with plan, licensee,
        seats, expiry and a message). Without a valid key top-op is for non-commercial use only
        (PolyForm Noncommercial); nothing is ever blocked. The key itself is never returned."""
        from topop import RELEASE_DATE, __version__, licensing

        return {
            "version": __version__,
            "release_date": RELEASE_DATE,
            "license": licensing.status(),
            "pricing_url": licensing.PRICING_URL,
        }

    @tool()
    def diagnostics() -> dict:
        """Support bundle for a bug report, the same JSON as `topop diagnostics --json`: top-op
        version, Python, OS, package versions, thread settings,
        licence plan and status (never the key, the licensee name or the licence id), STEP
        support, data and config folders (home folder shown as ~)."""
        from topop.server.routes_meta import diagnostics as support_bundle

        return support_bundle()

    @tool()
    def list_samples() -> dict:
        """The built-in sample projects (cantilever, L-bracket, ...): id, title, description and
        the path of the case file. Open one with open_sample(sample_id), or read
        its case file to learn the case format."""
        from topop.server.routes_examples import SAMPLES, SAMPLES_DIR

        return {
            "samples": [
                {"id": s.id, "title": s.title, "description": s.description,
                 "path": str(SAMPLES_DIR / s.file)}
                for s in SAMPLES
            ]
        }  # fmt: skip

    @tool()
    def open_sample(sample_id: str) -> dict:
        """Open a built-in sample (list_samples) as a new, ready-to-run project. Returns the
        project summary; then run(project_id)."""
        from topop.server.routes_examples import SAMPLES, _open

        for s in SAMPLES:
            if s.id == sample_id:
                return _brief(_open(session.store, s), session)
        known = ", ".join(s.id for s in SAMPLES)
        raise ValueError(f"sample {sample_id!r} not found (available: {known})")

    return server


def main() -> None:
    create_server().run("stdio")


if __name__ == "__main__":
    main()
