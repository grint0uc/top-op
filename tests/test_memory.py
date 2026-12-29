"""Default memory cap: TOPOP_MEMORY_CAP_GB, else half the RAM, else 6 GB."""

from __future__ import annotations

import os

import pytest

from topop.core import memory
from topop.server.build import run_params
from topop.server.schemas import ParamsSpec


def test_physical_ram_is_read_here():
    ram = memory.physical_ram()
    assert ram is None or ram > 100e6


def test_env_overrides_the_cap(monkeypatch):
    monkeypatch.setenv("TOPOP_MEMORY_CAP_GB", "12.5")
    assert memory.default_memory_cap() == 12_500_000_000
    assert run_params(ParamsSpec()).memory_cap_bytes == 12_500_000_000
    assert "TOPOP_MEMORY_CAP_GB" in memory.describe_cap(12_500_000_000)


@pytest.mark.parametrize("value", ["", "abc", "0", "-3"])
def test_bad_env_values_are_ignored(monkeypatch, value):
    monkeypatch.setenv("TOPOP_MEMORY_CAP_GB", value)
    monkeypatch.setattr(memory, "physical_ram", lambda: 16_000_000_000)
    assert memory.default_memory_cap() == 8_000_000_000


@pytest.mark.parametrize(
    "ram, cap",
    [(8e9, 4e9), (16e9, 8e9), (64e9, 32e9), (2e9, 2e9), (None, 6e9)],
)
def test_cap_is_half_the_ram_with_a_floor(monkeypatch, ram, cap):
    monkeypatch.delenv("TOPOP_MEMORY_CAP_GB")
    monkeypatch.setattr(memory, "physical_ram", lambda: None if ram is None else int(ram))
    assert memory.default_memory_cap() == int(cap)
    if ram == 8e9:
        assert "half of this machine's 8 GB RAM" in memory.describe_cap(int(cap))


def test_tests_run_with_a_fixed_cap():
    assert os.environ["TOPOP_MEMORY_CAP_GB"] == "6"  # conftest: results do not depend on RAM
    assert run_params(ParamsSpec()).memory_cap_bytes == 6_000_000_000


def test_tests_do_not_use_the_real_data_dir():
    from pathlib import Path

    from topop.server.store import default_data_dir

    assert default_data_dir() != Path("~/.cache/topop").expanduser()
    assert default_data_dir().name.startswith("topop-data")
    assert "TOPOP_LICENSE_KEY" not in os.environ
