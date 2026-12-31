"""Material presets and the "will it hold" verdict of a run.

Presets are in N, mm and MPa (N/mm^2): the mesh must be in mm and the forces in N. Values are
typical room-temperature figures; printed polymers are weaker across layers than along them.
"""

from __future__ import annotations

import math
from typing import Any

UNITS = "N, mm, MPa"
# E (MPa), nu, yield (MPa: tensile yield, 0.2 % proof for metals)
PRESETS: dict[str, dict[str, float]] = {
    "PLA": {"E": 3500.0, "nu": 0.36, "yield": 50.0},
    "PETG": {"E": 2100.0, "nu": 0.38, "yield": 45.0},
    "ABS": {"E": 2200.0, "nu": 0.35, "yield": 40.0},
    "Al6061": {"E": 68900.0, "nu": 0.33, "yield": 276.0},  # T6
    "steel": {"E": 210000.0, "nu": 0.30, "yield": 250.0},  # mild structural steel (S235 / A36)
}
CUSTOM = "custom"
NOT_SET = "not set"
DEFAULT_E = 1.0  # MaterialSpec default: no real material chosen
SAFE_FACTOR = 2.0  # verdict "holds" from here; between 1 and this it is "marginal"


def preset(name: str) -> tuple[str, dict[str, float] | None]:
    """Canonical name and values of a preset (case-insensitive); (CUSTOM, None) for "custom"."""
    if name.strip().lower() == CUSTOM:
        return CUSTOM, None
    for key, values in PRESETS.items():
        if key.lower() == name.strip().lower():
            return key, dict(values)
    raise ValueError(f"unknown material {name!r}; valid: {[*PRESETS, CUSTOM]}")


def resolve(stored: dict | None, E: float, nu: float) -> dict[str, Any]:
    """The material of a project (or run) with MaterialSpec E/nu: the stored preset/yield applies
    only while E and nu are the ones it was stored with."""
    if stored and stored.get("E") == E and stored.get("nu") == nu:
        out = {"name": stored.get("name", CUSTOM), "E": E, "nu": nu}
        if stored.get("yield") is not None:
            out["yield"] = float(stored["yield"])
        if out["name"] in PRESETS:  # a custom E / yield is in whatever units the user chose
            out["units"] = UNITS
        return out
    return {"name": NOT_SET if E == DEFAULT_E else CUSTOM, "E": E, "nu": nu}


def _sig3(x: float, below: float | None = None, above: float | None = None) -> str:
    """x to 3 significant digits, kept strictly below `below` / above `above` so a verdict never
    contradicts its threshold (1.996 is "1.99 (< 2)", not "2 (< 2)")."""
    scale = 10.0 ** (2 - math.floor(math.log10(x)))
    v = round(x * scale) / scale
    if below is not None and v >= below:
        v = math.floor(x * scale) / scale
    if above is not None and v <= above:
        v = math.ceil(x * scale) / scale
    return f"{v:.3g}"


def verdict(
    yield_strength: float,
    stress: float,
    has_limit: bool = False,
    at_bc: tuple[float, str] | None = None,
) -> tuple[float | None, str]:
    """(safety factor, one-line verdict) for the peak stress `stress` against `yield_strength`.
    `has_limit`: the run already has a stress_limit (so the advice is not to add one); `at_bc`:
    (peak stress, "load" | "support" | ...) of the cells touching a load or support, left out of
    `stress`, quoted next to the factor."""
    if stress <= 0:
        return None, "no stress in the part: check the loads"
    sf = yield_strength / stress
    note = ""
    if at_bc is not None and at_bc[0] > stress:
        note = f" ({_sig3(yield_strength / at_bc[0])} at the {at_bc[1]} cells, left out)"
    if sf >= SAFE_FACTOR:
        return sf, f"holds: safety factor {_sig3(sf)} against yield{note}"
    limit = "a lower stress_limit" if has_limit else "a stress_limit"
    if sf >= 1.0:
        return sf, (
            f"marginal: safety factor {_sig3(sf, below=SAFE_FACTOR)} (< {SAFE_FACTOR:g}){note}; "
            f"add material (volfrac), {limit} or a stronger material"
        )
    limit = "lower the stress_limit" if has_limit else "set a stress_limit"
    return sf, (
        f"does NOT hold: peak stress is {_sig3(1 / sf, above=1.0)} x yield{note}; raise volfrac, "
        f"{limit} below yield or pick a stronger material"
    )
