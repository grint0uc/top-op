"""The numbered-entity viewer page (`GET /viewer`) and serving it to the user's browser.

The viewer is one self-contained HTML file (three.js and the app bundle inlined) built into
`topop/server/viewer/index.html`; it talks to the REST API of the server that serves it. The file
is read on every request, so a rebuild shows up without restarting `topop mcp` / `topop serve`. A
missing file gives a small placeholder page instead. `open_standalone` (used by show_model) starts
that server inside the MCP process when no matching top-op answers on the port (same app, version
and data dir, see `/api/health`), on the next free port if another program holds it, and opens
the browser.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

VIEWER_PATH = Path(__file__).parent / "viewer" / "index.html"
DEFAULT_PORT = 8000
APP_NAME = "top-op"
PORT_TRIES = 20  # TOPOP_PORT, then the next 19 ports when another program holds it

PLACEHOLDER = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>top-op viewer</title>
<style>body{{font:14px system-ui,sans-serif;margin:16px;color:#333;background:#fff}}
code{{background:#f2f2f2;padding:1px 4px;border-radius:3px}}</style></head>
<body><h3>top-op viewer is not built</h3>
<p>{detail}</p>
<p>Build it with <code>cd web &amp;&amp; npm ci &amp;&amp; npm run build</code>; the AI can still work
with the numbered entities (S#, B#, L#, F#, R#) through the text of its tools.</p></body></html>
"""


def viewer_html(path: Path | None = None) -> str:
    """The built viewer page, or the placeholder if it is missing or unreadable."""
    p = Path(path) if path is not None else VIEWER_PATH
    try:
        return p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        detail = html.escape(f"{p.name} could not be read ({type(exc).__name__}).")
        return PLACEHOLDER.format(detail=detail)


def serve_port() -> int:
    """TOPOP_PORT (default 8000): the first port tried for the viewer."""
    try:
        port = int(os.environ.get("TOPOP_PORT") or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT
    return port if 0 < port < 65536 else DEFAULT_PORT


def current_port() -> int:
    """The port of this process's viewer server once it runs (it may have moved past a taken
    TOPOP_PORT), else TOPOP_PORT."""
    return _bound_port or serve_port()


def viewer_url(project_id: str, run_id: str | None = None, port: int | None = None) -> str:
    url = f"http://127.0.0.1:{port or current_port()}/viewer?project={project_id}"
    return f"{url}&run={run_id}" if run_id else url


def data_dir_id(root: str | os.PathLike | None = None) -> str:
    """Short fingerprint of the data dir (not the path itself), for /api/health."""
    if root is None:
        from topop.server.store import default_data_dir

        root = default_data_dir()
    resolved = Path(root).expanduser().resolve()
    return hashlib.sha256(str(resolved).encode()).hexdigest()[:12]


def health_at(port: int, timeout: float = 0.3) -> dict[str, Any] | None:
    """The JSON of GET /api/health on 127.0.0.1:<port>, or None (nothing there, not JSON)."""
    url = f"http://127.0.0.1:{port}/api/health"
    handler = urllib.request.ProxyHandler({})  # never send a localhost probe through a proxy
    try:
        with urllib.request.build_opener(handler).open(url, timeout=timeout) as res:
            body = json.loads(res.read(4096)) if res.status == 200 else None
    except (OSError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def is_our_server(health: dict[str, Any] | None) -> bool:
    """Same app, version and data dir as this process: its viewer sees our projects and its
    clicks land where get_selection reads them."""
    from topop import __version__

    return bool(health) and health == {
        **health,
        "app": APP_NAME,
        "status": "ok",
        "version": __version__,
        "data_dir_id": data_dir_id(),
    }


def serve_running(port: int | None = None, timeout: float = 0.3) -> bool:
    """Whether a top-op viewer for this data dir and version answers on 127.0.0.1:<port>."""
    return is_our_server(health_at(port or current_port(), timeout))


def standalone_hint(
    project_id: str, run_id: str | None = None, error: str | None = None
) -> dict[str, Any]:
    """Where the user can open the viewer: the URL if a matching server answers, else how to
    get one. `error` is open_standalone's reason the viewer is not served, if it gave one."""
    url = viewer_url(project_id, run_id)
    if serve_running():
        return {"standalone_url": url, "serve_running": True}
    first = serve_port()
    cause = error or f"ports {first}-{first + PORT_TRIES - 1} are all in use by other programs"
    return {
        "standalone_url": url,
        "serve_running": False,
        "how": (
            f"{cause}: set the viewer port (TOPOP_PORT; the 'Viewer port' setting of the Claude "
            "Code plugin or Claude Desktop extension) to a free port and restart Claude, or run "
            "`topop serve --port <free port>` in a terminal"
        ),
    }


_opened: set[str] = set()
_server_lock = threading.Lock()
_server_thread: threading.Thread | None = None
_bound_port: int | None = None


def _bind(port: int) -> socket.socket | None:
    """A listening socket on 127.0.0.1:<port>, or None if the port is taken."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Linux only: binding over TIME_WAIT is harmless there, but on macOS/BSD SO_REUSEADDR lets
    # 127.0.0.1:<port> bind under another program listening on *:<port>, and on Windows it
    # allows a double bind. Elsewhere a port in TIME_WAIT just moves us to the next one.
    if sys.platform.startswith("linux"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("127.0.0.1", port))
        sock.listen(128)
    except OSError:
        sock.close()
        return None
    return sock


def _start_server(sock: socket.socket) -> None:
    """Serve the API + /viewer from this process on `sock` (daemon thread; dies with the MCP
    server)."""
    global _server_thread
    import uvicorn

    from topop.server.app import app

    # stdout is the MCP stdio transport: no access log, no default log config (it prints there)
    config = uvicorn.Config(app, log_config=None, access_log=False, log_level="warning")
    server = uvicorn.Server(config)
    _server_thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, name="topop-viewer", daemon=True
    )
    _server_thread.start()


def _ensure_server() -> tuple[int | None, str | None]:
    """(port of a matching viewer server, None) or (None, error). Reuses this process's server
    or a matching one already answering, else starts one on the first free port."""
    global _bound_port
    if _server_thread is not None and _server_thread.is_alive() and _bound_port:
        return _bound_port, None
    first = serve_port()
    for port in range(first, min(first + PORT_TRIES, 65536)):
        if serve_running(port):  # e.g. `topop serve` or another session on the same data dir
            _bound_port = port
            return port, None
        sock = _bind(port)
        if sock is None:
            continue  # taken: by another program, or another top-op version / data dir
        try:
            _start_server(sock)
        except ImportError as exc:
            sock.close()
            return None, str(exc)
        for _ in range(100):  # up to ~10 s for uvicorn to start (more on a busy machine)
            if serve_running(port, timeout=1.0):
                _bound_port = port
                return port, None
            time.sleep(0.1)
        return None, f"the viewer server did not start on port {port}"
    return None, f"ports {first}-{first + PORT_TRIES - 1} are all in use by other programs"


def open_standalone(project_id: str, run_id: str | None = None) -> dict[str, Any]:
    """Make sure the viewer is served (start it in this process, on the next free port if
    TOPOP_PORT is taken by something else) and open it in the user's browser, once per project
    per process. `TOPOP_NO_BROWSER=1` turns the browser part off."""
    with _server_lock:
        port, error = _ensure_server()
    if port is None:
        url = viewer_url(project_id, run_id)
        return {"url": url, "served": False, "opened": False, "error": error}
    url = viewer_url(project_id, run_id, port)
    if os.environ.get("TOPOP_NO_BROWSER") or project_id in _opened:
        return {"url": url, "served": True, "opened": False}
    _opened.add(project_id)
    try:
        opened = webbrowser.open(url)
    except webbrowser.Error:
        opened = False
    return {"url": url, "served": True, "opened": bool(opened)}
