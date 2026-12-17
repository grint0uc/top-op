from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from topop.server.app import app


@pytest.fixture(scope="session")
def examples_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "examples"


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture(autouse=True)
def _no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """show_model for a client without the inline viewer must not start a server or a browser."""
    from topop import mcp_server

    monkeypatch.setenv("TOPOP_NO_BROWSER", "1")
    monkeypatch.setattr(
        mcp_server,
        "open_standalone",
        lambda pid, run_id=None: {"url": "", "served": False, "opened": False, "error": "test"},
    )
