"""The USER_GUIDE five-minute tutorial quotes real numbers: keep them true."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from topop.agent import Session
from topop.server.routes_examples import SAMPLES, _open

GUIDE = Path(__file__).parents[1] / "docs" / "USER_GUIDE.md"


@pytest.mark.slow
def test_user_guide_tutorial_numbers(tmp_path):
    text = re.sub(r"\s+", " ", GUIDE.read_text(encoding="utf-8"))
    s = Session(tmp_path)
    pid = _open(s.store, next(x for x in SAMPLES if x.id == "bracket")).id
    vs = s.voxel_stats(pid)
    assert (vs.nx, vs.ny, vs.nz, vs.n_active) == (42, 32, 32, 9340)
    assert "42 x 32 x 32 cells of 2 mm, 9 340 active elements" in text
    run = s.run(pid)
    first, last = run.history[0].compliance, run.history[-1].compliance
    assert first == pytest.approx(66_700, rel=0.01) and last == pytest.approx(6_260, rel=0.02)
    assert "about 66 700 to about 6 260" in text
    assert f"stops after {len(run.history)} iterations" in text
    regions = s.entities(pid, run.id).to_json("regions")["regions"]
    kinds = [r["kind"] for r in regions]
    assert kinds.count("member") == 6 and kinds.count("node") == 1
    assert "6 members (R1-R6) and 1 node (R7)" in text
    assert "R1 is 43 long" in text and regions[0]["length"] == pytest.approx(43, abs=0.5)
    assert "narrows to 4" in text and regions[0]["thickness_min"] == pytest.approx(4, abs=0.5)
