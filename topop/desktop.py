"""Desktop launcher: the FastAPI app on a private loopback port, shown in a native window.

`topop app` / `topop-app` / the frozen bundle (packaging/) all end up in `main()`. The window is
pywebview (WKWebView on macOS, WebView2 on Windows, GTK or Qt on Linux); without it, or when its
GUI backend cannot start, the default browser opens instead and the server runs until Ctrl+C (or,
in a windowed build without a console, until the user dismisses a "top-op is running" dialog).

The server prefers the fixed port PREFERRED_PORT: the GUI keeps its settings and the current project
in the browser's localStorage, which is scoped to scheme + host + port, so a new random port on
every launch would forget them. Only when that port is busy does it take any free port.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, Self

HOST = "127.0.0.1"
PREFERRED_PORT = 8737  # stable origin for localStorage; never 8000 (`topop serve`, `npm run dev`)
TITLE = "top-op"
WINDOW_SIZE = (1280, 800)
MIN_SIZE = (900, 600)
STARTUP_TIMEOUT = 60.0
EXIT_FAILED = 1
EXIT_USAGE = 2


def _say(*parts: object) -> None:
    print(*parts, flush=True)


def _bind(port: int = 0, host: str = HOST) -> socket.socket:
    """A listening-ready TCP socket on `host:port` (port 0 = any free port), handed to uvicorn so
    nothing can grab the port between picking it and serving on it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform != "win32":  # on Windows SO_REUSEADDR would let two servers share a port
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError:
        sock.close()
        raise
    return sock


def free_port(host: str = HOST) -> int:
    """A port on `host` that was free a moment ago."""
    with contextlib.closing(_bind(0, host)) as sock:
        return int(sock.getsockname()[1])


def data_dir() -> Path:
    from topop.server.store import default_data_dir

    return default_data_dir()


def _redirect_missing_streams() -> Path | None:
    """A windowed bundle (Windows, macOS .app) has no stdout/stderr; send them to a log file."""
    if sys.stdout is not None and sys.stderr is not None:
        return None
    log = data_dir() / "desktop.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        stream = open(log, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 (lives with the process)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    sys.stdout = sys.stdout or stream
    sys.stderr = sys.stderr or stream
    return log


def _get(url: str, timeout: float = 5.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "top-op-desktop"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _preferred_port() -> int:
    """PREFERRED_PORT, or TOPOP_APP_PORT when set to a valid port."""
    try:
        port = int(os.environ.get("TOPOP_APP_PORT") or PREFERRED_PORT)
    except ValueError:
        return PREFERRED_PORT
    return port if 0 < port < 65536 else PREFERRED_PORT


def _bind_preferred(host: str = HOST) -> socket.socket:
    """The preferred port when it is free, else any free port."""
    try:
        return _bind(_preferred_port(), host)
    except OSError:
        return _bind(0, host)


class LocalServer:
    """The top-op FastAPI app served by uvicorn in a daemon thread on 127.0.0.1.

    port None: PREFERRED_PORT, or any free port when it is busy; 0: any free port; else exactly
    that port (OSError when busy)."""

    def __init__(self, port: int | None = None, host: str = HOST):
        self.host = host
        self._sock = _bind_preferred(host) if port is None else _bind(port, host)
        self.port = int(self._sock.getsockname()[1])
        self.preferred = port is None and self.port == _preferred_port()
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._error: BaseException | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self, timeout: float = STARTUP_TIMEOUT) -> None:
        import uvicorn

        from topop.server.app import app

        config = uvicorn.Config(
            app,
            host=self.host,
            port=self.port,
            log_level=os.environ.get("TOPOP_LOG_LEVEL", "warning"),
            lifespan="on",
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._run, name="topop-server", daemon=True)
        self._thread.start()
        self.wait_healthy(timeout)

    def _run(self) -> None:
        try:
            self._server.run(sockets=[self._sock])
        except BaseException as exc:  # noqa: BLE001 - surfaced by wait_healthy
            self._error = exc

    def wait_healthy(self, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            if self._thread is not None and not self._thread.is_alive():
                raise RuntimeError(f"server stopped during startup: {self._error!r}")
            if self._server is not None and self._server.started:
                with contextlib.suppress(OSError):
                    status, body = _get(f"{self.url}/api/health", timeout=2.0)
                    if status == 200:
                        return json.loads(body)
            if time.monotonic() > deadline:
                raise TimeoutError(f"server did not answer on {self.url} within {timeout:g} s")
            time.sleep(0.05)

    def stop(self, timeout: float = 15.0) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout)
        with contextlib.suppress(OSError):
            self._sock.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


def _smoke_extras(server: LocalServer) -> str | None:
    """The data files a bundle can lose (built-in samples, package metadata); None when fine."""
    from topop.server.routes_examples import SAMPLES

    status, body = _get(f"{server.url}/api/examples")
    if status != 200:
        return f"/api/examples: HTTP {status} (are topop/samples bundled?)"
    if len(json.loads(body)) != len(SAMPLES):
        return f"/api/examples: {len(json.loads(body))} samples, expected {len(SAMPLES)}"
    status, body = _get(f"{server.url}/api/diagnostics")
    if status != 200:
        return f"/api/diagnostics: HTTP {status}"
    missing = sorted(k for k, v in json.loads(body)["packages"].items() if v is None)
    if missing:  # no dist-info in the bundle: no version for diagnostics, no licence files
        return f"/api/diagnostics: no package metadata for {', '.join(missing)}"
    return None


def run_smoke(server: LocalServer) -> int:
    """GET /api/about (or /api/health when there is no about endpoint), the GUI's index.html, the
    sample list and the diagnostics' package versions."""
    status, body = _get(f"{server.url}/api/about")
    endpoint = "/api/about"
    if status == 404:
        status, body = _get(f"{server.url}/api/health")
        endpoint = "/api/health"
    if status != 200:
        _say(f"FAIL {endpoint}: HTTP {status}")
        return EXIT_FAILED
    meta = json.loads(body)
    status, page = _get(f"{server.url}/")
    if status != 200 or b"<html" not in page.lower() or b'id="root"' not in page:
        _say(f"FAIL /: HTTP {status}, {len(page)} bytes, no top-op index.html")
        return EXIT_FAILED
    problem = _smoke_extras(server)
    if problem:
        _say(f"FAIL {problem}")
        return EXIT_FAILED
    version = meta.get("version", "?")
    _say(
        f"OK top-op {version} at {server.url} ({endpoint}, index.html {len(page)} bytes, "
        "samples, diagnostics)"
    )
    return 0


def _wait_forever(stop: threading.Event | None = None) -> None:
    stop = stop or threading.Event()
    try:
        while not stop.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass


def _windowed() -> bool:
    """A frozen build without a console (Windows .exe, macOS .app): Ctrl+C cannot reach it."""
    return bool(getattr(sys, "frozen", False)) and sys.platform in ("win32", "darwin")


def _running_dialog(url: str, reason: str) -> bool:
    """Block on a native "top-op is running in your browser" dialog whose button stops the server.
    False when no dialog could be shown."""
    text = (
        f"top-op could not open its own window ({reason}), so it opened {url} in your web "
        "browser instead.\n\nKeep this dialog open while you work. Click OK to stop top-op."
    )
    try:
        if sys.platform == "win32":
            import ctypes

            mb_ok, mb_iconinformation, mb_setforeground = 0x0, 0x40, 0x10000
            flags = mb_ok | mb_iconinformation | mb_setforeground
            ctypes.windll.user32.MessageBoxW(None, text, TITLE, flags)  # type: ignore[attr-defined]
            return True
        if sys.platform == "darwin":
            import subprocess

            script = (
                f"display dialog {json.dumps(text)} with title {json.dumps(TITLE)} "
                'buttons {"OK"} default button 1 with icon note'
            )
            proc = subprocess.run(["osascript", "-e", script], check=False, capture_output=True)
            return proc.returncode in (0, 1)  # 1: dismissed (Esc / Cmd+.)
    except (OSError, AttributeError):
        return False
    return False


def _open_browser(url: str, reason: str) -> int:
    _say(f"top-op: {reason}")
    windowed = _windowed()  # no console: a dialog is the only way to stop the server
    how = "click OK in the top-op dialog" if windowed else "press Ctrl+C here"
    _say(f"top-op: opening {url} in your browser; {how} to stop the server.")
    webbrowser.open(url)
    if windowed and _running_dialog(url, reason):
        return 0
    _wait_forever()
    return 0


def _import_webview() -> Any:
    if sys.platform.startswith("linux") and not any(
        importlib.util.find_spec(m) for m in ("gi", "qtpy")
    ):  # pywebview would import, then fail at start() with a traceback per backend
        raise ImportError("pywebview needs GTK (PyGObject) or Qt (qtpy + PyQt/PySide) on Linux")
    import webview

    return webview


def _open_window(url: str) -> None:
    """Block in pywebview's GUI loop until the window closes. Raises when pywebview is missing
    (ImportError) or no GUI backend can start (anything else)."""
    webview = _import_webview()
    webview.settings["ALLOW_DOWNLOADS"] = True  # STL / VTI / NPZ / project.json exports
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    webview.create_window(
        TITLE,
        url,
        width=WINDOW_SIZE[0],
        height=WINDOW_SIZE[1],
        min_size=MIN_SIZE,
        text_select=True,
    )
    storage = data_dir() / "webview"
    storage.mkdir(parents=True, exist_ok=True)
    # persistent storage + the stable PREFERRED_PORT origin keep the GUI's localStorage (settings,
    # welcome seen, current project) between launches
    webview.start(private_mode=False, storage_path=str(storage))


def main(port: int | None = None, smoke: bool = False) -> int:
    """Serve top-op on 127.0.0.1 and show it in a native window; returns an exit code."""
    # the GUI's About box asks GitHub for a newer release; the CI smoke test stays offline
    os.environ.setdefault("TOPOP_UPDATE_CHECK", "0" if smoke else "1")
    log = _redirect_missing_streams()
    try:
        server = LocalServer(port)
    except OSError as exc:
        _say(f"top-op: cannot listen on {HOST}:{port}: {exc.strerror or exc}")
        return EXIT_USAGE
    t0 = time.perf_counter()
    try:
        server.start()
    except (RuntimeError, TimeoutError) as exc:
        server.stop()
        _say(f"top-op: {exc}")
        return EXIT_FAILED
    started = time.perf_counter() - t0
    try:
        if smoke:
            _say(f"top-op: server ready in {started:.2f} s")
            return run_smoke(server)
        if not server.preferred and port is None:
            _say(
                f"top-op: port {_preferred_port()} is busy (another top-op?), using {server.port}; "
                "this window starts with fresh GUI settings"
            )
        if log is not None:
            _say(f"top-op: serving {server.url} (log: {log})")
        try:
            _open_window(server.url)
        except ImportError as exc:
            hint = "pip install 'topop[desktop]'" if exc.name == "webview" else str(exc)
            return _open_browser(server.url, f"no native window ({hint}).")
        except Exception as exc:  # noqa: BLE001 - any GUI backend failure: use the browser
            return _open_browser(server.url, f"no native window ({type(exc).__name__}: {exc}).")
        return 0
    finally:
        server.stop()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="topop-app", description="top-op desktop app: the GUI in its own window."
    )
    p.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"port on 127.0.0.1 (default: {PREFERRED_PORT}, or any free port when it is busy; "
        "0: any free port)",
    )
    p.add_argument(
        "--smoke",
        action="store_true",
        help="start the server, check the API and the GUI page, print OK and exit (no window)",
    )
    return p


def cli(argv: Sequence[str] | None = None) -> int:
    import multiprocessing

    multiprocessing.freeze_support()
    # parse_known_args: macOS Finder may pass a -psn_* process serial number
    args, _ = build_parser().parse_known_args(argv)
    return main(port=args.port, smoke=args.smoke)


@contextlib.contextmanager
def running(port: int | None = None) -> Iterator[LocalServer]:
    """A started LocalServer for scripts and tests; stopped on exit."""
    server = LocalServer(port)
    try:
        server.start()
        yield server
    finally:
        server.stop()


if __name__ == "__main__":
    sys.exit(cli())
