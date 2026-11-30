# PyInstaller spec for the top-op desktop app (onedir). Build with `make desktop` or
#   uv run --group build python packaging/build.py
# which runs: pyinstaller packaging/topop.spec --distpath dist/desktop --workpath build/desktop
#
# Output: dist/desktop/top-op/ (Linux, Windows) or dist/desktop/top-op.app (macOS).
# STEP import (cadquery-ocp) is bundled when it is installed, unless TOPOP_BUNDLE_STEP=0: it adds
# roughly 250 MB unpacked (the OCC kernel plus the VTK libraries it links against).
# ruff: noqa
import importlib.util
import os
import re
import shutil
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

HERE = Path(SPECPATH).resolve()
ROOT = HERE.parent
NAME = "top-op"
VERSION = re.search(
    r'^__version__ = "([^"]+)"', (ROOT / "topop" / "__init__.py").read_text(), re.M
).group(1)
# Apple wants a purely numeric bundle version: "0.4.0.dev0" -> "0.4.0"
NUMERIC_VERSION = ".".join(re.findall(r"\d+", VERSION)[:3])
MAC = sys.platform == "darwin"
WIN = sys.platform == "win32"
BUNDLE_ID = "io.github.grint0uc.topop"

static = ROOT / "topop" / "server" / "static"
if not (static / "index.html").is_file():
    raise SystemExit("topop/server/static/index.html missing: run `make build` first")

# top-level legal texts: PyInstaller puts "." datas in _internal/ (Contents/Resources on macOS);
# packaging/build.py also copies them next to the executable / onto the .dmg
LEGAL = ["LICENSE", "COMMERCIAL-LICENSE.md", "PRICING.md"]

datas = [(str(static), "topop/server/static")]
datas += [(str(ROOT / "topop" / "samples"), "topop/samples")]  # welcome-window sample projects
datas += [(str(ROOT / name), ".") for name in LEGAL]
datas += collect_data_files("trimesh")  # resources/ (units, templates, schemas)
datas += collect_data_files("pyamg")
datas += collect_data_files("webview")  # js/ and lib/ (WebView2 loader DLLs on Windows)

hiddenimports = [
    *collect_submodules("topop"),
    *collect_submodules("pyamg"),
    *collect_submodules("uvicorn"),
    "scipy.sparse.linalg",
    "scipy.sparse.csgraph",
    "scipy.ndimage",
    "scipy.spatial",
    "skimage.measure",
    "manifold3d",
    "rtree",
    "lxml.etree",
    "cryptography.hazmat.primitives.asymmetric.ed25519",
    "cryptography.hazmat.primitives.serialization",
    "websockets.legacy",
    "websockets.asyncio.server",
    "multipart",
    "python_multipart",
]

excludes = [
    "tkinter",
    "_tkinter",
    "IPython",
    "jupyter",
    "notebook",
    "pytest",
    "ruff",
    "cadquery",  # the full CAD library (examples extra); STEP import needs only OCP
    "vtk",
    "vtkmodules",  # OCP links the VTK *libraries*; the Python package is not needed
    "trame",
    "wslink",
    "PyInstaller",
    "embreex",  # accel extra: only speeds up voxelize method='contains' (~40 MB)
]
if WIN or MAC:  # native backends are WebView2 / WKWebView; never pull a Qt binding in
    excludes += ["PyQt5", "PyQt6", "PySide2", "PySide6", "qtpy", "gi"]

# dist-info folders: importlib.metadata versions for /api/diagnostics, and the licence files
METADATA = [
    "numpy", "scipy", "scikit-image", "trimesh", "pyamg", "fastapi", "starlette", "uvicorn",
    "pydantic", "mcp", "cryptography", "pywebview", "manifold3d",
]  # fmt: skip

step_wanted = os.environ.get("TOPOP_BUNDLE_STEP", "1") != "0"
step_bundled = step_wanted and importlib.util.find_spec("OCP") is not None
if step_bundled:
    # the OCP.<Package> stubs topop/core/step.py imports are found by the module graph; the
    # extension module OCP.OCP and its shared libraries follow from them
    hiddenimports += ["OCP", "OCP.OCP"]
    print("top-op spec: bundling STEP support (cadquery-ocp)")
else:
    excludes += ["OCP"]
    print("top-op spec: STEP support NOT bundled (cadquery-ocp missing or TOPOP_BUNDLE_STEP=0)")
if step_bundled:
    METADATA.append("cadquery-ocp")
for dist in METADATA:
    try:
        datas += copy_metadata(dist)
    except Exception:  # noqa: BLE001 - not installed (e.g. pywebview without the desktop extra)
        print(f"top-op spec: no metadata for {dist} (not installed)")

a = Analysis(
    [str(HERE / "entry.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={"matplotlib": {"backends": ["Agg"]}},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

# THIRD_PARTY_LICENSES.txt: every distribution whose modules or libraries were collected
sys.path.insert(0, str(HERE))
import notices  # packaging/notices.py

bundled = notices.bundled_distributions(
    [name for name, *_ in a.pure] + [dest for dest, *_ in a.binaries]
)
extra = [HERE / "licenses" / "OCCT-NOTICE.txt", HERE / "licenses" / "LGPL-2.1.txt"]
third_party = Path(workpath) / "THIRD_PARTY_LICENSES.txt"
third_party.write_text(notices.render(bundled, extra if step_bundled else ()), encoding="utf-8")
a.datas += [("THIRD_PARTY_LICENSES.txt", str(third_party), "DATA")]
print(f"top-op spec: THIRD_PARTY_LICENSES.txt lists {len(bundled)} distributions")

pyz = PYZ(a.pure)

version_file = None
if WIN:
    from PyInstaller.utils.win32 import versioninfo as vi

    parts = [int(p) for p in re.findall(r"\d+", VERSION)][:3]
    ver = tuple(parts + [0] * (4 - len(parts)))
    info = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=ver, prodvers=ver),
        kids=[
            vi.StringFileInfo(
                [
                    vi.StringTable(
                        "040904B0",
                        [
                            vi.StringStruct("CompanyName", "top-op"),
                            vi.StringStruct("FileDescription", "top-op topology optimization"),
                            vi.StringStruct("FileVersion", VERSION),
                            vi.StringStruct("InternalName", NAME),
                            vi.StringStruct("OriginalFilename", f"{NAME}.exe"),
                            vi.StringStruct("ProductName", "top-op"),
                            vi.StringStruct("ProductVersion", VERSION),
                            vi.StringStruct(
                                "LegalCopyright",
                                "PolyForm Noncommercial 1.0.0; see LICENSE and "
                                "THIRD_PARTY_LICENSES.txt",
                            ),
                        ],
                    )
                ]
            ),
            vi.VarFileInfo([vi.VarStruct("Translation", [1033, 1200])]),
        ],
    )
    version_file = str(Path(workpath) / "version_info.txt")
    Path(version_file).write_text(str(info), encoding="utf-8")

# strip debug symbols on Linux (VTK ships them: ~40% of its size); never on macOS (signatures)
# or Windows (no strip tool)
STRIP = not (WIN or MAC) and shutil.which("strip") is not None

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=STRIP,
    upx=False,
    # a terminal on Linux keeps the Ctrl+C browser fallback usable; Windows/macOS get no console
    console=not (WIN or MAC),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,  # signed afterwards by packaging/sign_macos.sh when secrets exist
    entitlements_file=None,
    icon=str(HERE / ("icon.icns" if MAC else "icon.ico")),
    version=version_file,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=STRIP,
    upx=False,
    upx_exclude=[],
    name=NAME,
)

if MAC:
    app = BUNDLE(
        coll,
        name=f"{NAME}.app",
        icon=str(HERE / "icon.icns"),
        bundle_identifier=BUNDLE_ID,
        version=NUMERIC_VERSION,
        info_plist={
            "CFBundleName": NAME,
            "CFBundleDisplayName": NAME,
            "CFBundleShortVersionString": NUMERIC_VERSION,
            "CFBundleVersion": NUMERIC_VERSION,
            "LSMinimumSystemVersion": "11.0",
            "LSApplicationCategoryType": "public.app-category.graphics-design",
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,
            "NSHumanReadableCopyright": "PolyForm Noncommercial 1.0.0; commercial licences: see COMMERCIAL-LICENSE.md",
            # the window loads the bundled server over http://127.0.0.1:<port>
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        },
    )
