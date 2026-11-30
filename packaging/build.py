"""Build, smoke-test and archive the top-op desktop bundle on the current OS.

    uv sync --group build --extra desktop --extra step
    uv run python packaging/build.py            # build + smoke + archive
    uv run python packaging/build.py build      # PyInstaller only
    uv run python packaging/build.py smoke      # run the frozen app with --smoke
    uv run python packaging/build.py archive    # .tar.gz (Linux) / .zip (Windows) / .dmg (macOS)

Outputs land in dist/desktop/ (git-ignored). Code signing is separate (sign_macos.sh,
sign_windows.ps1) and runs between `build` and `archive` when the CI secrets exist.
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DIST = ROOT / "dist" / "desktop"
WORK = ROOT / "build" / "desktop"
NAME = "top-op"
# licence texts that travel with every bundle and archive (topop.spec puts them in the bundle's
# data folder; build() copies them next to the executable, archive() onto the .dmg)
LEGAL = ("LICENSE", "COMMERCIAL-LICENSE.md", "PRICING.md", "THIRD_PARTY_LICENSES.txt")


def version() -> str:
    text = (ROOT / "topop" / "__init__.py").read_text()
    match = re.search(r'^__version__ = "([^"]+)"', text, re.MULTILINE)
    assert match, "no __version__ in topop/__init__.py"
    return match.group(1)


def os_tag() -> str:
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")


def arch_tag() -> str:
    m = platform.machine().lower()
    return {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64"}.get(m, m)


def bundle_dir() -> Path:
    return DIST / (f"{NAME}.app" if sys.platform == "darwin" else NAME)


def executable() -> Path:
    if sys.platform == "darwin":
        return bundle_dir() / "Contents" / "MacOS" / NAME
    return bundle_dir() / (f"{NAME}.exe" if sys.platform == "win32" else NAME)


def data_dir() -> Path:
    """Where PyInstaller put the "." datas."""
    if sys.platform == "darwin":
        return bundle_dir() / "Contents" / "Resources"
    return bundle_dir() / "_internal"


def check_legal(folder: Path) -> None:
    missing = [n for n in LEGAL if not (folder / n).is_file() or not (folder / n).stat().st_size]
    if missing:
        raise SystemExit(f"licence files missing in {folder}: {', '.join(missing)}")
    notices = (folder / "THIRD_PARTY_LICENSES.txt").read_text(encoding="utf-8")
    for dist in ("numpy", "scipy", "scikit-image", "fastapi", "uvicorn"):
        if f"\n  {dist} " not in notices:
            raise SystemExit(f"THIRD_PARTY_LICENSES.txt does not list {dist}")


def dir_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink())


def build() -> None:
    t0 = time.perf_counter()
    cmd = [
        sys.executable, "-m", "PyInstaller", str(HERE / "topop.spec"), "--noconfirm", "--clean",
        "--distpath", str(DIST), "--workpath", str(WORK), "--log-level", "WARN",
    ]  # fmt: skip
    subprocess.run(cmd, check=True, cwd=ROOT)
    check_legal(data_dir())
    if sys.platform != "darwin":  # next to top-op(.exe), where people look; never inside a .app
        for name in LEGAL:
            shutil.copy2(data_dir() / name, bundle_dir() / name)
    size = dir_size(bundle_dir()) / 2**20
    print(f"built {bundle_dir()} ({size:.0f} MB unpacked) in {time.perf_counter() - t0:.0f} s")


def smoke(runs: int = 1) -> None:
    exe = executable()
    if not exe.is_file():
        raise SystemExit(f"{exe} missing: run `build` first")
    check_legal(data_dir())
    if sys.platform != "darwin":
        check_legal(bundle_dir())
    data = WORK / "smoke-data"
    shutil.rmtree(data, ignore_errors=True)
    env = {**os.environ, "TOPOP_UPDATE_CHECK": "0", "TOPOP_DATA_DIR": str(data)}
    for i in range(runs):
        t0 = time.perf_counter()
        proc = subprocess.run(
            [str(exe), "--smoke"], env=env, capture_output=True, text=True, timeout=300, check=False
        )
        dt = time.perf_counter() - t0
        out = (proc.stdout + proc.stderr).strip()
        log = data / "desktop.log"  # a windowed build has no stdout and logs here instead
        if not out and log.is_file():
            out = log.read_text(encoding="utf-8").strip()
        print(out)
        if proc.returncode != 0 or "OK top-op" not in out:
            raise SystemExit(f"smoke test failed (exit {proc.returncode})")
        print(f"smoke run {i + 1}: {dt:.2f} s wall (process start to exit)")
        log.unlink(missing_ok=True)


def archive() -> Path:
    stem = f"{NAME}-{version()}-{os_tag()}-{arch_tag()}"
    src = bundle_dir()
    if sys.platform == "darwin":
        out = DIST / f"{stem}.dmg"
        out.unlink(missing_ok=True)
        stage = WORK / "dmg"
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
        # ditto keeps the code signature and symlinks intact
        subprocess.run(["ditto", str(src), str(stage / src.name)], check=True)
        (stage / "Applications").symlink_to("/Applications")
        for name in LEGAL:
            shutil.copy2(data_dir() / name, stage / name)
        subprocess.run(
            ["hdiutil", "create", "-volname", NAME, "-srcfolder", str(stage), "-ov",
             "-format", "UDZO", str(out)],
            check=True,
        )  # fmt: skip
    elif sys.platform == "win32":
        out = DIST / f"{stem}.zip"
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for f in sorted(src.rglob("*")):
                zf.write(f, Path(NAME) / f.relative_to(src))
    else:
        out = DIST / f"{stem}.tar.gz"
        with tarfile.open(out, "w:gz", compresslevel=6) as tf:
            tf.add(src, arcname=NAME)
    print(f"archived {out} ({out.stat().st_size / 2**20:.0f} MB)")
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("step", nargs="?", default="all", choices=["all", "build", "smoke", "archive"])
    p.add_argument("--runs", type=int, default=1, help="smoke runs (to time warm starts)")
    args = p.parse_args(argv)
    if args.step in ("all", "build"):
        build()
    if args.step in ("all", "smoke"):
        smoke(args.runs)
    if args.step in ("all", "archive"):
        archive()
    return 0


if __name__ == "__main__":
    sys.exit(main())
