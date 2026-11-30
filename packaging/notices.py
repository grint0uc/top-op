"""THIRD_PARTY_LICENSES.txt for the desktop bundle: name, version, licence and the licence files of
every distribution whose code or libraries PyInstaller collected. Imported by topop.spec."""

from __future__ import annotations

import importlib.metadata as md
import re
from collections.abc import Iterable
from pathlib import Path

LICENSE_FILE = re.compile(r"(^|/)(LICEN[CS]E|COPYING|NOTICE|AUTHORS)[^/]*$", re.IGNORECASE)
TEXT_SUFFIXES = {"", ".txt", ".md", ".rst"}
BUILD_ONLY = {
    "pyinstaller", "pyinstaller-hooks-contrib", "altgraph", "macholib", "pefile",
    "pywin32-ctypes", "setuptools", "pip", "wheel",
}  # fmt: skip
RULE = "=" * 78


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _top_level(name: str) -> str:
    """Top-level name: "scipy.sparse" -> "scipy", "cadquery_ocp.libs/libTKBO.so" -> "cadquery_ocp"."""
    return re.split(r"[\\/]", name, maxsplit=1)[0].split(".")[0]


def bundled_distributions(names: Iterable[str]) -> list[md.Distribution]:
    """Distributions owning the given module names or bundle paths (sorted, build tools out)."""
    owners = md.packages_distributions()
    seen: dict[str, md.Distribution] = {}
    for name in names:
        for dist_name in owners.get(_top_level(name), ()):
            key = _canonical(dist_name)
            if key in seen or key in BUILD_ONLY or key == "topop":
                continue
            try:
                seen[key] = md.distribution(dist_name)
            except md.PackageNotFoundError:
                continue
    return [seen[k] for k in sorted(seen)]


def license_files(dist: md.Distribution) -> list[tuple[str, str]]:
    """(relative path, text) of the licence/notice files a distribution installed."""
    out = []
    for f in dist.files or ():
        rel = str(f).replace("\\", "/")
        if not LICENSE_FILE.search(rel) or Path(rel).suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = Path(dist.locate_file(f)).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        out.append((rel, text.strip()))
    return out


def _license_name(dist: md.Distribution) -> str:
    meta = dist.metadata
    expr = meta.get("License-Expression")
    if expr:
        return expr
    lic = (meta.get("License") or "").strip()
    if lic and "\n" not in lic and len(lic) < 80:
        return lic
    classifiers = [
        c.split("::")[-1].strip()
        for c in meta.get_all("Classifier") or ()
        if c.startswith("License")
    ]
    return ", ".join(classifiers) or "see the licence text below"


def render(dists: Iterable[md.Distribution], extra: Iterable[Path] = ()) -> str:
    dists = list(dists)
    lines = [
        "top-op desktop bundle: third-party software",
        "",
        "top-op itself is licensed under PolyForm Noncommercial 1.0.0 (LICENSE); commercial use",
        "needs a commercial licence (COMMERCIAL-LICENSE.md, PRICING.md). The bundle also contains",
        "the following open-source software, each under its own licence, reproduced below.",
        "",
    ]
    lines += [f"  {d.metadata['Name']} {d.version}: {_license_name(d)}" for d in dists]
    for path in extra:
        lines += ["", RULE, path.name, RULE, "", path.read_text(encoding="utf-8").strip()]
    for d in dists:
        lines += ["", RULE, f"{d.metadata['Name']} {d.version}: {_license_name(d)}", RULE]
        files = license_files(d)
        if not files:
            lines += ["", "(no licence file installed with this package; see its project page)"]
        for rel, text in files:
            lines += ["", f"--- {rel} ---", "", text]
    return "\n".join(lines) + "\n"
