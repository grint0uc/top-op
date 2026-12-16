from __future__ import annotations

import socket
import sys
import urllib.request
from typing import ClassVar

import pytest

from topop import __version__, desktop


@pytest.fixture(autouse=True)
def _data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("TOPOP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TOPOP_UPDATE_CHECK", "0")  # never reach the network from tests


def test_free_port_is_bindable():
    port = desktop.free_port()
    assert 1024 <= port <= 65535
    with socket.socket() as s:
        s.bind((desktop.HOST, port))


def test_local_server_serves_api_and_gui_then_stops():
    with desktop.running() as server:
        assert server.url == f"http://127.0.0.1:{server.port}"
        with urllib.request.urlopen(f"{server.url}/api/health", timeout=5) as resp:
            assert resp.status == 200
            assert __version__.encode() in resp.read()
        with urllib.request.urlopen(f"{server.url}/", timeout=5) as resp:
            assert b'id="root"' in resp.read()
    with pytest.raises(OSError), socket.create_connection((desktop.HOST, server.port), timeout=1):
        pass


def test_smoke_prints_ok_and_exits_zero(capsys):
    assert desktop.main(smoke=True) == 0
    out = capsys.readouterr().out
    assert f"OK top-op {__version__}" in out
    assert "index.html" in out


def test_smoke_on_requested_port(capsys):
    port = desktop.free_port()
    assert desktop.cli(["--smoke", "--port", str(port)]) == 0
    assert f"127.0.0.1:{port}" in capsys.readouterr().out


def test_busy_port_is_a_clear_error(capsys):
    with socket.socket() as s:
        s.bind((desktop.HOST, 0))
        s.listen()
        port = s.getsockname()[1]
        assert desktop.main(port=port, smoke=True) == desktop.EXIT_USAGE
    assert f"cannot listen on 127.0.0.1:{port}" in capsys.readouterr().out


class _ClosingWebview:
    """pywebview stand-in whose window closes as soon as it opens."""

    settings: ClassVar[dict[str, bool]] = {}

    @staticmethod
    def create_window(title, url, **kw):
        pass

    @staticmethod
    def start(**kw):
        pass


def test_update_check_defaults_on_for_the_app_but_env_wins(monkeypatch):
    monkeypatch.setattr(desktop, "_import_webview", lambda: _ClosingWebview)
    monkeypatch.delenv("TOPOP_UPDATE_CHECK")
    assert desktop.main() == 0
    assert desktop.os.environ["TOPOP_UPDATE_CHECK"] == "1"
    monkeypatch.setenv("TOPOP_UPDATE_CHECK", "0")
    assert desktop.main() == 0
    assert desktop.os.environ["TOPOP_UPDATE_CHECK"] == "0"


def test_smoke_stays_offline_by_default(monkeypatch):
    monkeypatch.delenv("TOPOP_UPDATE_CHECK")
    assert desktop.main(smoke=True) == 0
    assert desktop.os.environ["TOPOP_UPDATE_CHECK"] == "0"


@pytest.mark.parametrize(
    "failure", [ImportError("No module named 'webview'", name="webview"), RuntimeError("no GTK")]
)
def test_without_a_window_falls_back_to_the_browser(monkeypatch, capsys, failure):
    opened: list[str] = []
    seen: dict[str, int] = {}

    def no_webview():
        raise failure

    def wait():  # instead of blocking until Ctrl+C: prove the server is up meanwhile
        with urllib.request.urlopen(f"{opened[0]}/api/health", timeout=5) as resp:
            seen["status"] = resp.status

    monkeypatch.setattr(desktop, "_import_webview", no_webview)
    monkeypatch.setattr(desktop.webbrowser, "open", opened.append)
    monkeypatch.setattr(desktop, "_wait_forever", wait)
    assert desktop.main() == 0
    assert opened and opened[0].startswith("http://127.0.0.1:")
    assert seen["status"] == 200
    out = capsys.readouterr().out
    assert "no native window" in out and "Ctrl+C" in out


def test_window_is_opened_with_title_and_min_size(monkeypatch):
    calls: dict[str, object] = {}

    class FakeWebview:
        settings: ClassVar[dict[str, bool]] = {}

        @staticmethod
        def create_window(title, url, **kw):
            calls["title"], calls["url"], calls["kw"] = title, url, kw

        @staticmethod
        def start(**kw):  # the window "closes" at once
            with urllib.request.urlopen(f"{calls['url']}/api/health", timeout=5) as resp:
                calls["status"] = resp.status
            calls["start"] = kw

    monkeypatch.setattr(desktop, "_import_webview", lambda: FakeWebview)
    assert desktop.main() == 0
    assert calls["title"] == "top-op"
    assert calls["status"] == 200
    kw = calls["kw"]
    assert isinstance(kw, dict) and kw["min_size"] == desktop.MIN_SIZE
    assert FakeWebview.settings["ALLOW_DOWNLOADS"] is True


def test_missing_streams_go_to_a_log_file(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "stdout", None)
    log = desktop._redirect_missing_streams()
    try:
        assert log == tmp_path / "data" / "desktop.log"
        print("hello from a windowed build")
        sys.stdout.flush()
        assert "hello from a windowed build" in log.read_text()
    finally:
        sys.stdout.close()


def test_two_launches_use_the_same_port_by_default(monkeypatch):
    """localStorage is per origin: the GUI keeps its settings only if the port stays the same."""
    port = desktop.free_port()
    monkeypatch.setenv("TOPOP_APP_PORT", str(port))
    with desktop.running() as first:
        assert first.port == port and first.preferred
    with desktop.running() as second:
        assert second.port == port and second.preferred
    monkeypatch.delenv("TOPOP_APP_PORT")
    assert desktop._preferred_port() == desktop.PREFERRED_PORT == 8737
    monkeypatch.setenv("TOPOP_APP_PORT", "not-a-port")
    assert desktop._preferred_port() == desktop.PREFERRED_PORT


def test_busy_preferred_port_falls_back_to_a_free_one(monkeypatch, capsys):
    with socket.socket() as s:
        s.bind((desktop.HOST, 0))
        s.listen()
        busy = s.getsockname()[1]
        monkeypatch.setenv("TOPOP_APP_PORT", str(busy))
        with desktop.running() as server:
            assert server.port != busy and not server.preferred
        monkeypatch.setattr(desktop, "_import_webview", lambda: _ClosingWebview)
        assert desktop.main() == 0
    assert f"port {busy} is busy" in capsys.readouterr().out


def test_explicit_port_zero_is_any_free_port(monkeypatch):
    monkeypatch.setenv("TOPOP_APP_PORT", str(desktop.free_port()))
    with desktop.running(0) as server:
        assert server.port != int(desktop.os.environ["TOPOP_APP_PORT"]) and not server.preferred


def test_windowed_build_falls_back_to_a_dialog_that_stops_the_server(monkeypatch, capsys):
    """No console (frozen Windows/macOS build): a dialog, not Ctrl+C, ends the browser fallback."""
    opened: list[str] = []
    dialogs: list[str] = []

    def dialog(url, reason):
        with urllib.request.urlopen(f"{url}/api/health", timeout=5) as resp:
            assert resp.status == 200
        dialogs.append(url)
        return True

    def no_wait():
        raise AssertionError("a windowed build must not wait for Ctrl+C")

    def no_webview():
        raise RuntimeError("no WebView2")

    monkeypatch.setattr(desktop, "_windowed", lambda: True)
    monkeypatch.setattr(desktop, "_running_dialog", dialog)
    monkeypatch.setattr(desktop, "_wait_forever", no_wait)
    monkeypatch.setattr(desktop, "_import_webview", no_webview)
    monkeypatch.setattr(desktop.webbrowser, "open", opened.append)
    monkeypatch.setenv("TOPOP_APP_PORT", str(desktop.free_port()))
    assert desktop.main() == 0
    assert opened == dialogs and len(opened) == 1
    assert "click OK in the top-op dialog" in capsys.readouterr().out


def test_windowed_detection(monkeypatch):
    monkeypatch.setattr(desktop.sys, "frozen", True, raising=False)
    for platform, expected in (("win32", True), ("darwin", True), ("linux", False)):
        monkeypatch.setattr(desktop.sys, "platform", platform)
        assert desktop._windowed() is expected
    monkeypatch.delattr(desktop.sys, "frozen")
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    assert desktop._windowed() is False


def test_smoke_fails_when_the_samples_are_missing(monkeypatch, tmp_path, capsys):
    from topop.server import routes_examples

    monkeypatch.setattr(routes_examples, "SAMPLES_DIR", tmp_path / "nowhere")
    assert desktop.main(smoke=True) == desktop.EXIT_FAILED
    assert "FAIL /api/examples" in capsys.readouterr().out


def test_smoke_fails_without_package_metadata(monkeypatch, capsys):
    from topop.server import routes_meta

    real = routes_meta._pkg_version
    monkeypatch.setattr(routes_meta, "_pkg_version", lambda n: None if n == "scipy" else real(n))
    assert desktop.main(smoke=True) == desktop.EXIT_FAILED
    assert "no package metadata for scipy" in capsys.readouterr().out


# ---- packaging: what the frozen bundle must carry --------------------------------------------

ROOT = desktop.Path(__file__).resolve().parent.parent


def _load(name: str, path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_third_party_notices_cover_bundled_distributions():
    notices = _load("notices", ROOT / "packaging" / "notices.py")
    names = ["scipy.sparse.linalg", "numpy", "skimage.measure", "fastapi", "scipy.libs/libx.so",
             "PyInstaller.loader", "topop.cli", "no_such_module"]  # fmt: skip
    dists = notices.bundled_distributions(names)
    got = [d.metadata["Name"].lower() for d in dists]
    assert got == sorted(set(got)) and {"scipy", "numpy", "scikit-image", "fastapi"} <= set(got)
    assert "pyinstaller" not in got and "topop" not in got
    text = notices.render(dists, [ROOT / "LICENSE"])
    assert "PolyForm Noncommercial" in text  # the extra file, verbatim
    assert "\n  scipy " in text and "Copyright" in text  # scipy's own LICENSE.txt
    assert text.count("--- ") >= len(dists)  # at least one licence file each


def test_spec_bundles_samples_and_licence_texts():
    """The frozen app needs these at run time (welcome-window samples) and by licence terms."""
    spec = (ROOT / "packaging" / "topop.spec").read_text()
    assert '"topop" / "samples"' in spec and "copy_metadata" in spec
    build = _load("build", ROOT / "packaging" / "build.py")
    for name in build.LEGAL:
        assert name in spec or name == "THIRD_PARTY_LICENSES.txt"
        assert name == "THIRD_PARTY_LICENSES.txt" or (ROOT / name).is_file()
    for name in ("OCCT-NOTICE.txt", "LGPL-2.1.txt"):
        assert (ROOT / "packaging" / "licenses" / name).is_file()
