"""Material presets and the "will it hold" verdict of a run.

Presets are in N, mm and MPa (N/mm^2): the mesh must be in mm and the forces in N. Values are
typical room-temperature figures; printed polymers are weaker across layers than along them.
"""

from __future__ import annotations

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
        if out["name"] != CUSTOM or "yield" in out:
            out["units"] = stored.get("units", UNITS)
        return out
    return {"name": NOT_SET if E == DEFAULT_E else CUSTOM, "E": E, "nu": nu}


def verdict(yield_strength: float, stress: float) -> tuple[float | None, str]:
    """(safety factor, one-line verdict) for the peak stress `stress` against `yield_strength`."""
    if stress <= 0:
        return None, "no stress in the part: check the loads"
    sf = yield_strength / stress
    if sf >= SAFE_FACTOR:
        return sf, f"holds: safety factor {sf:.2g} against yield"
    if sf >= 1.0:
        return sf, (
            f"marginal: safety factor {sf:.2g} (< {SAFE_FACTOR:g}); add material (volfrac), "
            "a stress_limit or a stronger material"
        )
    return sf, (
        f"does NOT hold: peak stress is {1 / sf:.2g} x yield; raise volfrac, set a stress_limit "
        "below yield or pick a stronger material"
    )
