# Desktop bundles

`top-op` as a one-click app: PyInstaller (onedir) freezes Python and every dependency; `topop/desktop.py`
starts the FastAPI server on `127.0.0.1:8737` (any free port when 8737 is busy; a fixed port keeps the
GUI's localStorage between launches) in a thread and shows the GUI in a native
[pywebview](https://pywebview.flowrl.com) window (WKWebView on macOS, WebView2 on Windows, GTK/Qt on
Linux). Closing the window stops the server. Without a native backend it opens the default browser
and serves until Ctrl+C; the windowed Windows/macOS builds (no console) show a "top-op is running"
dialog instead, and clicking OK stops the server. `pip`/`uvx` installs keep working as before (`topop serve`, `topop app`).

| file | what |
|---|---|
| `topop.spec` | PyInstaller spec (static GUI, samples, licence texts and package metadata, scipy/pyamg/trimesh/manifold3d/skimage, cadquery-ocp if installed, icon, macOS Info.plist) |
| `notices.py` | writes `THIRD_PARTY_LICENSES.txt` at build time: every bundled distribution with its licence files |
| `licenses/` | texts no wheel ships: the OCCT notice and the LGPL 2.1 (added to STEP builds) |
| `entry.py` | frozen entry point, calls `topop.desktop.cli()` |
| `build.py` | `build` / `smoke` / `archive` (all three by default) into `dist/desktop/`; puts LICENSE, COMMERCIAL-LICENSE.md, PRICING.md and THIRD_PARTY_LICENSES.txt next to the executable (on the .dmg for macOS); `smoke` also checks the samples, the package metadata and those files |
| `make_icon.py`, `icon.svg` | the icon design; writes `icon.png`, `icon.ico`, `icon.icns` (Pillow only) |
| `entitlements.plist` | hardened-runtime entitlements for macOS signing |
| `sign_macos.sh`, `notarize_macos.sh` | Developer ID signing (app inside-out, then dmg) and notarisation |
| `sign_windows.ps1` | Authenticode signing of `top-op.exe` |

## Build locally

```sh
make desktop      # = uv run --group build --extra desktop --extra step python packaging/build.py
dist/desktop/top-op/top-op --smoke        # Linux; macOS: dist/desktop/top-op.app/Contents/MacOS/top-op
```

`TOPOP_BUNDLE_STEP=0` leaves STEP import (cadquery-ocp) out. Measured on Linux x86-64:

| variant | unpacked | .tar.gz | `--smoke` wall time |
|---|---|---|---|
| with STEP (default) | 677 MB | 214 MB | 2.1-2.4 s |
| without STEP | 234 MB | 100 MB | 2.2 s |

The OCC kernel links about 57 VTK libraries, which is most of the STEP cost. On Linux the bundle opens
the browser: pywebview there needs GTK (PyGObject) or Qt (qtpy + PyQt6-WebEngine), which are not
installed by default. If they are in the build environment, the spec bundles them and the app gets a
window (Qt WebEngine adds a few hundred MB; not measured). Linux binaries built on Ubuntu 24.04 need glibc 2.39 or newer.

## CI

`.github/workflows/desktop.yml` builds macOS arm64 (.dmg), Windows x64 (.zip) and Linux x64 (.tar.gz),
runs the frozen app with `--smoke` and uploads the archives. `release.yml` calls it on a tag and attaches
the archives to the GitHub release. Signing steps run only when these repository secrets exist:

| secret | for |
|---|---|
| `APPLE_DEVELOPER_ID_P12` | base64 of the "Developer ID Application" certificate + key (.p12) |
| `APPLE_DEVELOPER_ID_PASSWORD` | the .p12 export password |
| `APPLE_ID`, `APPLE_TEAM_ID`, `APPLE_APP_PASSWORD` | notarisation (`xcrun notarytool`); app-specific password |
| `WINDOWS_CERT_PFX` | base64 of the code-signing certificate (.pfx) |
| `WINDOWS_CERT_PASSWORD` | its password |

Unsigned builds work, but: macOS Gatekeeper refuses to open an unsigned or un-notarised app downloaded
from the web ("cannot be opened because Apple cannot check it for malicious software"). Right-click >
Open, or System Settings > Privacy & Security > Open Anyway, or `xattr -dr com.apple.quarantine top-op.app`.
Windows SmartScreen shows "Windows protected your PC" for an unsigned exe (More info > Run anyway); a
signed exe still shows it until the certificate builds reputation, unless it is an EV certificate.
