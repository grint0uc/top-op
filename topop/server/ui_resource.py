"""The numbered-entity viewer page (`GET /viewer`) and serving it to the user's browser.

The viewer is one self-contained HTML file (three.js and the app bundle inlined) built into
`topop/server/viewer/index.html`; it talks to the REST API of the server that serves it. The file
is read on every request, so a rebuild shows up without restarting `topop mcp` / `topop serve`. A
missing file gives a small placeholder page instead. `open_standalone` (used by show_model) starts
that server inside the MCP process when nothing answers on the port and opens the browser.
"""

from __future__ import annotations

import html
import os
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

VIEWER_PATH = Path(__file__).parent / "viewer" / "index.html"
DEFAULT_PORT = 8000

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


PLUGIN_SOURCE = "git+https://github.com/grint0uc/top-op"


def serve_port() -> int:
    try:
        return int(os.environ.get("TOPOP_PORT") or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT


def viewer_url(project_id: str, run_id: str | None = None, port: int | None = None) -> str:
    url = f"http://127.0.0.1:{port or serve_port()}/viewer?project={project_id}"
    return f"{url}&run={run_id}" if run_id else url


def serve_running(port: int | None = None, timeout: float = 0.3) -> bool:
    """Whether a `topop serve` answers on 127.0.0.1:<port> (GET /api/health)."""
    url = f"http://127.0.0.1:{port or serve_port()}/api/health"
    handler = urllib.request.ProxyHandler({})  # never send a localhost probe through a proxy
    try:
        with urllib.request.build_opener(handler).open(url, timeout=timeout) as res:
            return res.status == 200
    except (OSError, ValueError):
        return False


def standalone_hint(project_id: str, run_id: str | None = None) -> dict[str, Any]:
    """Where the user can open the viewer: the URL if a server answers on the port, else how to
    start `topop serve`."""
    url = viewer_url(project_id, run_id)
    if serve_running():
        return {"standalone_url": url, "serve_running": True}
    return {
        "standalone_url": url,
        "serve_running": False,
        "how": (
            f"run `topop serve --port {serve_port()}` (or `uvx --from {PLUGIN_SOURCE} topop serve"
            f" --port {serve_port()}` if top-op came from the Claude plugin or extension), then"
            " open the URL"
        ),
    }


_opened: set[str] = set()
_server_lock = threading.Lock()
_server_thread: threading.Thread | None = None


def _start_server(port: int) -> None:
    """Serve the API + /viewer from this process (daemon thread; dies with the MCP server)."""
    global _server_thread
    import uvicorn

    from topop.server.app import app

    # stdout is the MCP stdio transport: no access log, no default log config (it prints there)
    config = uvicorn.Config(
        app, host="127.0.0.1", port=port, log_config=None, access_log=False, log_level="warning"
    )
    server = uvicorn.Server(config)
    _server_thread = threading.Thread(target=server.run, name="topop-viewer", daemon=True)
    _server_thread.start()


def open_standalone(project_id: str, run_id: str | None = None) -> dict[str, Any]:
    """Make sure the viewer is served (start it in this process if nothing answers on the port)
    and open it in the user's browser, once per project per process. `TOPOP_NO_BROWSER=1` turns
    the browser part off."""
    port = serve_port()
    url = viewer_url(project_id, run_id, port)
    with _server_lock:
        running = serve_running(port)
        if not running and (_server_thread is None or not _server_thread.is_alive()):
            try:
                _start_server(port)
            except (ImportError, OSError) as exc:
                return {"url": url, "served": False, "opened": False, "error": str(exc)}
            for _ in range(50):  # up to ~5 s for uvicorn to bind
                if serve_running(port):
                    running = True
                    break
                time.sleep(0.1)
    if not running:
        return {"url": url, "served": False, "opened": False,
                "error": f"nothing answers on port {port} (in use by another program?)"}  # fmt: skip
    if os.environ.get("TOPOP_NO_BROWSER") or project_id in _opened:
        return {"url": url, "served": True, "opened": False}
    _opened.add(project_id)
    try:
        opened = webbrowser.open(url)
    except webbrowser.Error:
        opened = False
    return {"url": url, "served": True, "opened": bool(opened)}
