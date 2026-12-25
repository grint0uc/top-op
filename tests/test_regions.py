"""Result-region segmentation (`core.regions`): numbered R# members / nodes / blobs."""

from __future__ import annotations

import json
import time

import numpy as np
import pytest
from scipy import ndimage

from topop.core.regions import region_keep_in, region_summary, segment_regions


def bar(t: tuple[int, int] = (5, 5), length: int = 20) -> np.ndarray:
    g = np.zeros((length + 10, 14, 14))
    g[3 : 3 + length, 3 : 3 + t[0], 3 : 3 + t[1]] = 1.0
    return g


def tee() -> np.ndarray:
    """Bar x in [5, 35), y in [17, 22) plus a stem y in [22, 36), all 5 thick."""
    g = np.zeros((40, 40, 9))
    g[5:35, 17:22, 2:7] = 1
    g[17:22, 17:36, 2:7] = 1
    return g


def cross() -> np.ndarray:
    g = np.zeros((40, 40, 9))
    g[5:35, 17:22, 2:7] = 1
    g[17:22, 5:35, 2:7] = 1
    return g


def noise(seed: int = 1, shape=(60, 40, 20), level: float = 0.55) -> np.ndarray:
    r = ndimage.gaussian_filter(np.random.default_rng(seed).random(shape), 2)
    return (r - r.min()) / (r.max() - r.min()) >= level


def kinds(regions) -> list[str]:
    return sorted(r.kind for r in regions)


def test_empty_input():
    assert segment_regions(np.zeros((4, 5, 6))) == []
    assert segment_regions(np.ones((4, 5, 6)), active=np.zeros((4, 5, 6), dtype=bool)) == []


def test_straight_bar_one_member():
    (r,) = segment_regions(bar())
    assert r.id == 1 and r.kind == "member"
    assert r.length == pytest.approx(20.0, abs=0.5)
    assert r.thickness_mean == pytest.approx(5.0) and r.thickness_min == pytest.approx(5.0)
    assert r.volume == 500 and len(r.voxels) == 500
    np.testing.assert_allclose(r.centroid, [13.0, 5.5, 5.5])
    assert r.polyline.shape[1] == 3 and len(r.polyline) >= 2
    np.testing.assert_allclose(r.polyline[0], [3.0, 5.5, 5.5], atol=0.5)
    np.testing.assert_allclose(r.polyline[-1], [23.0, 5.5, 5.5], atol=0.5)
    assert r.neighbors == () and r.shape == (30, 14, 14)


def test_world_units():
    (r,) = segment_regions(bar(), h=0.5, origin=(10.0, -1.0, 2.0))
    assert r.length == pytest.approx(10.0, abs=0.25)
    assert r.thickness_mean == pytest.approx(2.5)
    assert r.volume == pytest.approx(500 * 0.125)
    np.testing.assert_allclose(r.centroid, [10 + 6.5, -1 + 2.75, 2 + 2.75])
    lo, hi = np.array([11.5, 0.5, 3.5]), np.array([21.5, 1.5, 4.5])
    assert np.all(r.polyline >= lo - 0.3) and np.all(r.polyline <= hi + 0.3)


@pytest.mark.parametrize("t", [(1, 1), (2, 2), (3, 3), (4, 4), (6, 6), (4, 7), (5, 7), (2, 5)])
def test_bar_thickness_any_section(t):
    # even sections are where skimage 0.26 skeletonize drops whole components
    (r,) = segment_regions(bar(t))
    assert r.kind == "member"
    assert r.length == pytest.approx(20.0, abs=0.5)
    assert r.thickness_mean == pytest.approx(min(t)) and r.thickness_min == pytest.approx(min(t))


def test_tee_three_members_one_node():
    regions = segment_regions(tee())
    assert kinds(regions) == ["member", "member", "member", "node"]
    node = next(r for r in regions if r.kind == "node")
    members = [r for r in regions if r.kind == "member"]
    np.testing.assert_allclose(node.polyline[0], [19.5, 19.5, 4.5], atol=1.0)
    assert node.length == 0 and node.polyline.shape == (1, 3)
    # arms measured from the junction centre: 15.5 (+x), 14.5 (-x), 16.5 (+y)
    got = sorted(r.length for r in members)
    assert sum(got) == pytest.approx(46.5, abs=1.0)
    for g, want in zip(got, [14.5, 15.5, 16.5], strict=True):
        assert g == pytest.approx(want, abs=1.5)
    for m in members:
        assert m.thickness_mean == pytest.approx(5.0)
        assert node.id in m.neighbors
    assert set(node.neighbors) == {m.id for m in members}


def test_cross_four_members_one_node():
    regions = segment_regions(cross())
    assert kinds(regions) == ["member"] * 4 + ["node"]
    for m in regions[:4]:
        assert m.kind == "member"
        assert m.length == pytest.approx(15.0, abs=1.0)
    assert regions[4].kind == "node" and len(regions[4].neighbors) == 4


def test_two_disjoint_bars():
    g = np.zeros((30, 20, 9))
    g[3:25, 3:8, 2:7] = 1
    g[3:25, 12:17, 2:7] = 1
    regions = segment_regions(g)
    assert kinds(regions) == ["member", "member"]
    for r in regions:
        assert r.length == pytest.approx(22.0, abs=0.5)
        assert r.neighbors == ()
        y = np.unravel_index(r.voxels, g.shape)[1]
        assert (y.max() < 8) or (y.min() >= 12)  # never mixes the two bars
    assert regions[0].centroid[1] < regions[1].centroid[1]  # equal lengths: centroid order


def test_compact_lump_is_a_blob():
    g = np.zeros((12, 12, 12))
    g[3:9, 3:9, 3:9] = 1
    (r,) = segment_regions(g)
    assert r.kind == "blob" and r.polyline.shape == (0, 3) and r.volume == 216
    (r,) = segment_regions(np.ones((1, 1, 1)))
    assert r.kind == "blob"


def test_small_bump_merged_into_member():
    g = bar()
    g[12:14, 8, 5:7] = 1  # 2x1x2 bump on one side
    regions = segment_regions(g)
    assert kinds(regions) == ["member"]
    assert len(regions[0].voxels) == 504


def test_closed_ring():
    x, y, z = np.mgrid[:30, :30, :7]
    d2 = (x - 14.5) ** 2 + (y - 14.5) ** 2
    ring = (d2 <= 100) & (d2 >= 49) & (z >= 2) & (z < 5)
    (r,) = segment_regions(ring)
    assert r.kind == "member"
    np.testing.assert_allclose(r.polyline[0], r.polyline[-1])
    assert 2 * np.pi * 7.5 < r.length < 2 * np.pi * 10


@pytest.mark.parametrize(
    "rho", [tee(), cross(), noise(), noise(seed=3, level=0.45)], ids=["tee", "x", "n1", "n2"]
)
def test_partition_covers_solid_once(rho):
    regions = segment_regions(rho)
    allv = np.concatenate([r.voxels for r in regions])
    assert len(allv) == len(np.unique(allv))
    np.testing.assert_array_equal(np.sort(allv), np.flatnonzero(rho >= 0.5))
    assert [r.id for r in regions] == list(range(1, len(regions) + 1))
    lengths = [r.length for r in regions]
    assert lengths == sorted(lengths, reverse=True)
    ids = {r.id for r in regions}
    for r in regions:
        assert set(r.neighbors) <= ids - {r.id}
        for n in r.neighbors:
            assert r.id in regions[n - 1].neighbors


def test_deterministic():
    rho = noise(seed=7).astype(float)
    a, b = segment_regions(rho), segment_regions(rho.copy())
    assert len(a) == len(b)
    for x, y in zip(a, b, strict=True):
        assert (x.id, x.kind, x.length, x.thickness_mean, x.neighbors) == (
            y.id,
            y.kind,
            y.length,
            y.thickness_mean,
            y.neighbors,
        )
        np.testing.assert_array_equal(x.voxels, y.voxels)
        np.testing.assert_array_equal(x.polyline, y.polyline)


def test_active_and_threshold():
    g = bar() * 0.6
    active = np.ones(g.shape, dtype=bool)
    active[13:] = False
    (r,) = segment_regions(g, active)
    assert r.length == pytest.approx(10.0, abs=0.5)
    assert segment_regions(g, threshold=0.7) == []


def test_region_keep_in():
    regions = segment_regions(tee())
    m = next(r for r in regions if r.kind == "member")
    base = region_keep_in(regions, m.id)
    assert base.shape == m.shape and base.sum() == len(m.voxels)
    np.testing.assert_array_equal(np.flatnonzero(base), m.voxels)
    grown = region_keep_in(regions, m.id, extra=2)
    assert grown.sum() > base.sum() and np.all(grown[base])
    active = tee() > 0
    clipped = region_keep_in(regions, m.id, extra=2, active=active)
    assert np.all(active[clipped]) and np.all(clipped[base])
    with pytest.raises(KeyError):
        region_keep_in(regions, 99)


def test_region_summary_json():
    regions = segment_regions(tee())
    rows = region_summary(regions)
    json.dumps(rows)
    assert [r["id"] for r in rows] == [r.id for r in regions]
    assert rows[0]["ref"] == "R1"
    want = {"id", "kind", "length", "thickness_mean", "thickness_min", "volume", "centroid"}
    assert want <= set(rows[0])


def test_fast_on_100k_elements():
    rho = noise(seed=11, shape=(100, 50, 20)).astype(float)
    t0 = time.perf_counter()
    regions = segment_regions(rho)
    assert time.perf_counter() - t0 < 2.0
    assert sum(len(r.voxels) for r in regions) == int((rho >= 0.5).sum())


# --- region quality: keep-ins, stubs, mirror symmetry, robust thickness, plates ---------------


def test_passive_keep_in_is_not_a_region():
    """Keep-in cells are their own B# body: no region takes them, and a bar ending in a boss is
    one member (the boss does not become a node or extra members)."""
    g = bar((5, 5), 30)
    passive = np.zeros(g.shape, dtype=np.int8)
    g[25:36, 1:13, 1:13] = 1  # a fat boss on the end of the bar
    passive[25:36, 1:13, 1:13] = 1
    regions = segment_regions(g, passive=passive)
    assert kinds(regions) == ["member"]
    covered = np.concatenate([r.voxels for r in regions])
    assert not passive.ravel()[covered].any()
    assert regions[0].length == pytest.approx(22.0, abs=1.5)
    assert regions[0].thickness_mean == pytest.approx(5.0)  # the boss does not fatten the bar


def test_short_stubs_go_into_the_member():
    """Side stubs shorter than ~2x the bar's own thickness are absorbed, not members + nodes."""
    g = np.zeros((60, 30, 14))
    g[5:55, 11:17, 4:10] = 1  # 6 thick, 50 long
    for x in (15, 30, 45):  # 5-long, 4 thick side bumps on both sides
        g[x : x + 4, 6:11, 5:9] = 1
        g[x : x + 4, 17:22, 5:9] = 1
    regions = segment_regions(g)
    assert kinds(regions) == ["member"]
    assert regions[0].length == pytest.approx(50.0, abs=3.0)


def _mirror_pairs(regions, shape, axis):
    """{region id: id of the region that is its exact voxel mirror image}."""
    keyed = {}
    for r in regions:
        ijk = np.stack(np.unravel_index(r.voxels, shape), 1)
        ijk[:, axis] = shape[axis] - 1 - ijk[:, axis]
        keyed[r.id] = frozenset(np.ravel_multi_index(tuple(ijk.T), shape).tolist())
    by_set = {frozenset(r.voxels.tolist()): r.id for r in regions}
    return {rid: by_set.get(s) for rid, s in keyed.items()}


@pytest.mark.parametrize("seed", [1, 3])
def test_mirror_symmetric_solid_gets_mirror_paired_regions(seed):
    n = noise(seed, shape=(60, 40, 20), level=0.55)
    sym = n | n[::-1]  # symmetric about the x mid plane (even size: no centre slice)
    regions = segment_regions(sym.astype(float))
    pairs = _mirror_pairs(regions, sym.shape, 0)
    assert all(v is not None for v in pairs.values()), pairs
    by_id = {r.id: r for r in regions}
    for a, b in pairs.items():
        assert by_id[a].kind == by_id[b].kind
        assert by_id[a].length == pytest.approx(by_id[b].length)


def test_symmetric_truss_is_few_regions():
    """A symmetric N-truss (two chords, posts and diagonals) reads as its bars and joints."""
    g = np.zeros((84, 40, 8), dtype=bool)
    g[2:82, 4:9, 2:7] = True  # bottom chord
    g[2:82, 31:36, 2:7] = True  # top chord
    for x0, x1 in ((2, 7), (40, 44), (77, 82)):  # end posts and the centre post (on the plane)
        g[x0:x1, 4:36, 2:7] = True
    for t in np.linspace(0, 1, 400):  # diagonals, mirror images of each other
        x, y = round(4 + t * 36), round(6 + t * 27)
        g[x - 2 : x + 3, y - 2 : y + 3, 2:7] = True
        g[83 - x - 2 : 83 - x + 3, y - 2 : y + 3, 2:7] = True
    regions = segment_regions(g.astype(float))
    assert 8 <= len(regions) <= 20, kinds(regions)
    pairs = _mirror_pairs(regions, g.shape, 0)
    assert all(v is not None for v in pairs.values())


def test_thickness_p10_ignores_a_pinch():
    g = bar((6, 6), 100)
    g[50, 3:9, 3:7] = 0  # one slice pinched to 6 x 2
    (r,) = segment_regions(g)
    assert r.kind == "member"
    assert r.thickness_min <= 3.0
    assert r.thickness_p10 == pytest.approx(6.0, abs=0.5)
    assert region_summary([r])[0]["thickness_p10"] == r.thickness_p10


def test_flat_plate_is_one_plate():
    g = np.zeros((50, 40, 9))
    g[5:45, 5:35, 3:6] = 1  # 40 x 30, wall 3
    (r,) = segment_regions(g)
    assert r.kind == "plate"
    assert sorted([r.length, r.width]) == pytest.approx([30.0, 40.0], abs=2.0)
    assert r.thickness_mean == pytest.approx(3.0, abs=0.5)
    assert abs(r.normal[2]) == pytest.approx(1.0, abs=1e-6)
    assert r.polyline.shape == (5, 3)  # closed outline
    row = region_summary([r])[0]
    assert row["kind"] == "plate" and row["normal"] == [float(x) for x in r.normal]


def test_box_beam_is_four_walls():
    """A thin-walled box beam: four plates (top/bottom, two webs), not a lattice of members."""
    g = np.zeros((80, 40, 34))
    g[5:75, 5:35, 5:29] = 1
    g[5:75, 8:32, 8:26] = 0  # walls 3 thick
    regions = segment_regions(g)
    assert kinds(regions) == ["plate"] * 4  # the corner seams go into the walls
    normals = sorted(tuple(np.round(np.abs(p.normal)).astype(int)) for p in regions)
    assert normals == [(0, 0, 1), (0, 0, 1), (0, 1, 0), (0, 1, 0)]
    for p in regions:
        assert p.thickness_mean == pytest.approx(3.0, abs=0.6)
        assert p.length == pytest.approx(70.0, abs=4.0)
    pairs = _mirror_pairs(regions, g.shape, 2)
    assert all(v is not None for v in pairs.values())
