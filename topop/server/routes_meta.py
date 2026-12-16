"""About / licence / diagnostics endpoints (licence keys are soft: nothing is ever blocked)."""

from __future__ import annotations

import datetime as dt
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from topop import RELEASE_DATE, __version__, licensing
from topop.server.schemas import StrictModel

router = APIRouter(prefix="/api", tags=["meta"])

RELEASES_API = "https://api.github.com/repos/grint0uc/top-op/releases/latest"
UPDATE_TIMEOUT_S = 3.0
UPDATE_TTL_S = 24 * 3600.0
UPDATE_RETRY_S = 3600.0  # after a failed check
PACKAGES = ("numpy", "scipy", "trimesh", "scikit-image", "fastapi", "uvicorn", "pydantic", "mcp")
THREAD_ENV = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "TOPOP_THREADS")


class LicenseStatus(BaseModel):
    status: Literal["noncommercial", "valid", "expired", "not_covered", "invalid"]
    license_id: str | None = None
    plan: Literal["indie", "pro", "enterprise"] | None = None
    licensee: str | None = None
    seats: int | None = None
    kind: Literal["subscription", "perpetual"] | None = None
    issued: str | None = None
    expires: str | None = None
    updates_until: str | None = None
    message: str
    source: Literal["env", "file"] | None = None


class UpdateInfo(BaseModel):
    latest: str
    url: str
    available: bool


class About(BaseModel):
    version: str
    release_date: str
    license: LicenseStatus
    update: UpdateInfo | None
    pricing_url: str


class LicenseIn(StrictModel):
    key: str


class Diagnostics(BaseModel):
    generated_at: str
    top_op: dict[str, Any]
    python: dict[str, Any]
    platform: dict[str, Any]
    packages: dict[str, str | None]
    threads: dict[str, Any]
    license: LicenseStatus
    step_support: bool
    data_dir: str
    config_dir: str


# ---- update check --------------------------------------------------------------------------------

_update_lock = threading.Lock()
_update_cache: dict[str, Any] = {"at": None, "ttl": 0.0, "value": None}


def _version_tuple(v: str) -> tuple[int, ...]:
    """Leading numeric release parts: "v1.10.2rc1" -> (1, 10, 2)."""
    out = []
    for part in v.strip().lstrip("vV").split("."):
        m = re.match(r"\d+", part)
        if not m:
            break
        out.append(int(m.group()))
        if m.end() < len(part):  # pre-release / local suffix ends the release number
            break
    return tuple(out)


def _fetch_latest() -> UpdateInfo | None:
    req = urllib.request.Request(
        RELEASES_API,
        headers={"Accept": "application/vnd.github+json", "User-Agent": f"top-op/{__version__}"},
    )
    with urllib.request.urlopen(req, timeout=UPDATE_TIMEOUT_S) as resp:
        data = json.loads(resp.read(1_000_000))
    tag, url = data.get("tag_name"), data.get("html_url")
    if not isinstance(tag, str) or not isinstance(url, str) or not url.startswith("https://"):
        return None
    latest = tag.lstrip("vV")
    have, new = _version_tuple(__version__), _version_tuple(latest)
    return UpdateInfo(latest=latest, url=url, available=bool(new) and new > have)


def check_update() -> UpdateInfo | None:
    """Latest GitHub release, only when TOPOP_UPDATE_CHECK=1 (the desktop app sets it).
    Cached in memory (24 h; 1 h after a failure). Any failure -> None, silently."""
    if os.environ.get("TOPOP_UPDATE_CHECK") != "1":
        return None
    with _update_lock:
        at = _update_cache["at"]
        if at is not None and time.monotonic() - at < _update_cache["ttl"]:
            return _update_cache["value"]
        try:
            value, ttl = _fetch_latest(), UPDATE_TTL_S
        except Exception:  # noqa: BLE001 - offline, proxy, rate limit, bad JSON: no update info
            value, ttl = None, UPDATE_RETRY_S
        _update_cache.update(at=time.monotonic(), ttl=ttl, value=value)
        return value


def _reset_update_cache() -> None:
    with _update_lock:
        _update_cache.update(at=None, ttl=0.0, value=None)


# ---- diagnostics ---------------------------------------------------------------------------------


def redact(obj: Any, home: str | None = None) -> Any:
    """Replace the user's home directory with "~" in every string (support bundles get posted)."""
    home = home if home is not None else str(Path.home())
    if isinstance(obj, str):
        if len(home) > 1:
            obj = obj.replace(home, "~")
            if os.sep != "/":
                obj = obj.replace(home.replace(os.sep, "/"), "~")
        return obj
    if isinstance(obj, dict):
        return {k: redact(v, home) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [redact(v, home) for v in obj]
    return obj


def _pkg_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def support_license(st: dict[str, Any] | None = None) -> dict[str, Any]:
    """Licence status for support bundles: no licensee name and no licence id (diagnostics get
    pasted into public issues, and a freelancer's licensee is their own name)."""
    st = st or licensing.status()
    out = {**st, "licensee": None, "license_id": None}
    if not st.get("plan"):  # noncommercial / invalid: the message names nobody
        return out
    seats = st.get("seats") or 0
    parts = [f"{st['plan']} {st.get('kind')} licence", f"{seats} seat{'s' if seats != 1 else ''}"]
    if st.get("expires"):
        parts.append(f"expires {st['expires']}")
    if st.get("updates_until"):
        parts.append(f"updates until {st['updates_until']}")
    out["message"] = f"{st['status']}: " + ", ".join(parts) + " (licensee withheld)"
    return out


def diagnostics() -> dict[str, Any]:
    from topop.server.store import default_data_dir

    process_cpus = getattr(os, "process_cpu_count", os.cpu_count)()
    data = {
        "generated_at": dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat(),
        "top_op": {
            "version": __version__,
            "release_date": RELEASE_DATE,
            "frozen": bool(getattr(sys, "frozen", False)),  # PyInstaller-style desktop build
            "install_path": str(Path(__file__).resolve().parent.parent),
        },
        "python": {
            "version": platform.python_version(),
            "implementation": platform.python_implementation(),
            "executable": sys.executable,
        },
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "platform": platform.platform(),
        },
        "packages": {name: _pkg_version(name) for name in PACKAGES},
        "threads": {
            "cpu_count": os.cpu_count(),
            "process_cpu_count": process_cpus,
            **{k.lower(): os.environ.get(k) for k in THREAD_ENV},
        },
        "license": support_license(),  # never the key, the licensee or the licence id
        "step_support": importlib.util.find_spec("OCP") is not None,
        "data_dir": str(default_data_dir()),
        "config_dir": str(licensing.config_dir()),
    }
    return redact(data)


# ---- routes --------------------------------------------------------------------------------------


@router.get("/about", response_model=About)
def about() -> About:
    """Version, release date, licence status and (desktop app only) whether an update exists."""
    return About(
        version=__version__,
        release_date=RELEASE_DATE,
        license=LicenseStatus(**licensing.status()),
        update=check_update(),
        pricing_url=licensing.PRICING_URL,
    )


@router.post("/license", response_model=LicenseStatus, responses={422: {"description": "invalid"}})
def activate_license(body: LicenseIn) -> LicenseStatus:
    """Verify and store a licence key. 422 with a readable `detail` if the key is not usable."""
    try:
        return LicenseStatus(**licensing.activate(body.key))
    except licensing.LicenseError as exc:
        raise HTTPException(422, f"invalid licence key: {exc}") from exc
    except OSError as exc:
        where = redact(str(licensing.key_file()))
        raise HTTPException(
            500, f"could not save the licence key to {where}: {exc.strerror}"
        ) from exc


@router.delete("/license", response_model=LicenseStatus)
def deactivate_license() -> LicenseStatus:
    """Remove the stored key; returns the status afterwards (TOPOP_LICENSE_KEY still applies)."""
    try:
        licensing.deactivate()
    except OSError as exc:
        raise HTTPException(500, f"could not remove the licence file: {exc.strerror}") from exc
    return LicenseStatus(**licensing.status())


@router.get("/diagnostics", response_model=Diagnostics)
def get_diagnostics() -> Diagnostics:
    """Support bundle: versions, OS, threads, licence status (without the key, the licensee and
    the licence id), STEP support.
    The home directory is replaced by "~" everywhere."""
    return Diagnostics(**diagnostics())
