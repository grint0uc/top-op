from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from topop.server.app import app

# a developer's or user's own settings must not reach the tests (nor their data dir be written)
_UNSET = (
    "TOPOP_LICENSE_KEY", "TOPOP_LICENSE_PUBKEY", "TOPOP_PORT", "TOPOP_UPDATE_CHECK",
    "TOPOP_MAX_UNPACKED_MB", "TOPOP_MAX_UPLOAD_MB", "TOPOP_MAX_QUEUED", "TOPOP_ALLOWED_HOSTS",
)  # fmt: skip


@pytest.fixture(scope="session", autouse=True)
def _isolated_env(tmp_path_factory: pytest.TempPathFactory):
    """Session-wide temp data and config dirs, a fixed 6 GB memory cap; tests that set their
    own values with `monkeypatch` override these."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("TOPOP_DATA_DIR", str(tmp_path_factory.mktemp("topop-data")))
        mp.setenv("TOPOP_CONFIG_DIR", str(tmp_path_factory.mktemp("topop-config")))
        mp.setenv("TOPOP_MEMORY_CAP_GB", "6")
        for name in _UNSET:
            mp.delenv(name, raising=False)
        yield


@pytest.fixture(scope="session")
def examples_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "examples"


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture(autouse=True)
def _no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """show_model must not start a server or a browser in tests."""
    from topop import mcp_server

    monkeypatch.setenv("TOPOP_NO_BROWSER", "1")
    monkeypatch.setattr(
        mcp_server,
        "open_standalone",
        lambda pid, run_id=None: {"url": "", "served": False, "opened": False, "error": "test"},
    )
