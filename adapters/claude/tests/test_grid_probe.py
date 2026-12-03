"""grid_probe: offline clearance of filleted bundle paths against a saved occupancy grid."""

import itertools
import json
import math
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import corridor
import grid_probe as gp

RES = 0.002  # 2 mm voxels
VOXEL_MM = RES * 1000.0


def _grid(dims, boxes) -> dict:
    """Synthetic occupancy_grid payload; boxes are inclusive voxel index ranges."""
    nx, ny, nz = dims
    occ = bytearray(nx * ny * nz)
    for x0, y0, z0, x1, y1, z1 in boxes:
        for iz in range(z0, z1 + 1):
            for iy in range(y0, y1 + 1):
                for ix in range(x0, x1 + 1):
                    occ[ix + nx * (iy + ny * iz)] = 1
    return {
        "frame": "world",
        "origin": [0.0, 0.0, 0.0],
        "resolution": RES,
        "dims": [nx, ny, nz],
        "occupied_rle": corridor.encode_rle(occ),
        "occupied_count": occ.count(1),
    }


# 100 x 60 x 60 mm; box obstacle x 40..60, y 20..40, z 20..40 mm (voxel-aligned faces).
BOX_GRID = _grid((50, 30, 30), [(20, 10, 10, 29, 19, 19)])


def _mm(*p):
    return [v / 1000.0 for v in p]


def test_straight_path_through_box_one_run_at_the_right_place():
    out = gp.probe_grid(
        BOX_GRID, points=[_mm(5, 30, 30), _mm(95, 30, 30)], diameter=0.004
    )
    r = out["paths"][0]
    assert r["clear"] is False
    assert r["path_length_mm"] == pytest.approx(90.0, abs=0.01)
    assert r["hits_count"] == 1  # merged into one run, not one per sample
    h = r["hits"][0]
    assert h["kind"] == "clash" and h["leg"] == 0
    # Tube surface (radius 2 mm) touches the box face at x = 38 mm -> 33 mm along; leaves at 62.
    assert h["from_mm"] == pytest.approx(33.0, abs=VOXEL_MM)
    assert h["to_mm"] == pytest.approx(57.0, abs=VOXEL_MM)
    assert 33.0 <= h["at_mm_along_path"] <= 57.0
    assert h["clearance_mm"] < 0
    assert "near_corner" not in h
    assert r["min_clearance_mm"] == h["clearance_mm"]
    assert out["summary"] == {
        "paths": 1,
        "clear_count": 0,
        "worst": {"name": "path_0", "min_clearance_mm": h["clearance_mm"]},
        "hits_total": 1,
        "outside_grid_paths": 0,
    }


def test_path_beside_box_is_clear_with_analytic_clearance():
    # y = 50 mm, box face at y = 40 mm: surface gap 10 - 2 (radius) = 8 mm.
    out = gp.probe_grid(
        BOX_GRID, points=[_mm(5, 50, 30), _mm(95, 50, 30)], diameter=0.004
    )
    r = out["paths"][0]
    assert r["clear"] is True and r["hits"] == [] and r["outside_grid"] == []
    assert abs(r["min_clearance_mm"] - 8.0) <= VOXEL_MM
    assert 35.0 <= r["min_clearance_at"]["at_mm_along_path"] <= 55.0
    # A margin larger than the gap turns it into one "margin" run.
    m = gp.probe_grid(
        BOX_GRID, points=[_mm(5, 50, 30), _mm(95, 50, 30)], diameter=0.004, margin=0.009
    )["paths"][0]
    assert m["clear"] is False and m["hits_count"] == 1
    assert m["hits"][0]["kind"] == "margin"
    # Gap < 9 mm where the tube passes the box edge within 11 mm: x 35.4 .. 64.6 mm.
    assert m["hits"][0]["from_mm"] == pytest.approx(30.4, abs=VOXEL_MM)
    assert m["hits"][0]["to_mm"] == pytest.approx(59.6, abs=VOXEL_MM)


def test_far_path_reports_lower_bound():
    out = gp.probe_grid(
        BOX_GRID,
        points=[_mm(5, 55, 55), _mm(30, 55, 55)],
        diameter=0.002,
        search_mm=2.0,
    )
    r = out["paths"][0]
    assert r["clear"] is True and r["min_clearance_at_least"] is True
    assert r["min_clearance_mm"] >= 2.0


# Corner test: 100 x 100 x 40 mm, a 4 mm cube centred on the polyline's corner (80, 80, 20).
CORNER_GRID = _grid((50, 50, 20), [(39, 39, 9, 40, 40, 10)])
CORNER = [_mm(10, 80, 20), _mm(80, 80, 20), _mm(80, 10, 20)]


def test_filleted_corner_clears_the_vertex_obstacle():
    r = gp.probe_grid(CORNER_GRID, points=CORNER, diameter=0.004, bend_radius=0.02)[
        "paths"
    ][0]
    assert r["clear"] is True
    # Arc midpoint is r (sqrt2 - 1) = 8.28 mm from the vertex: about 4 mm surface gap.
    assert 2.0 <= r["min_clearance_mm"] <= 6.0
    assert r["min_clearance_at"]["near_corner"] == 1
    # Filleted length: 2 * (70 - 20) + 20 * pi / 2.
    assert r["path_length_mm"] == pytest.approx(100.0 + 10.0 * math.pi, abs=0.1)


def test_tight_corner_hits_near_corner():
    r = gp.probe_grid(CORNER_GRID, points=CORNER, diameter=0.004, bend_radius=0.002)[
        "paths"
    ][0]
    assert r["clear"] is False and r["hits_count"] == 1
    h = r["hits"][0]
    assert h["kind"] == "clash" and h["near_corner"] == 1
    assert h["leg"] in (0, 1)
    assert h["at_mm_along_path"] == pytest.approx(70.0, abs=4.0)


def test_fillet_that_does_not_fit_is_an_error():
    pts = [_mm(10, 80, 20), _mm(20, 80, 20), _mm(20, 10, 20)]
    r = gp.probe_grid(CORNER_GRID, points=pts, diameter=0.004, bend_radius=0.02)[
        "paths"
    ][0]
    assert r["clear"] is False and "fillets do not fit" in r["error"]


def test_outside_grid_is_reported_not_clear():
    out = gp.probe_grid(
        BOX_GRID, points=[_mm(10, 50, 30), _mm(130, 50, 30)], diameter=0.004
    )
    r = out["paths"][0]
    assert r["clear"] is False and r["hits"] == []
    assert len(r["outside_grid"]) == 1
    o = r["outside_grid"][0]
    assert o["from_mm"] == pytest.approx(90.0, abs=0.5)
    assert o["to_mm"] == pytest.approx(120.0, abs=0.01)
    assert out["summary"]["outside_grid_paths"] == 1


def test_ignore_ends_skips_the_connector_contact():
    # Leaves the box's top face (z = 40 mm) upward: the first ~2 mm touch it.
    pts = [_mm(50, 30, 40), _mm(50, 30, 58)]
    r = gp.probe_grid(BOX_GRID, points=pts, diameter=0.004)["paths"][0]
    assert r["clear"] is False
    assert r["hits"][0]["from_mm"] == 0.0 and r["hits"][0]["to_mm"] <= 2.0 + VOXEL_MM
    r = gp.probe_grid(BOX_GRID, points=pts, diameter=0.004, ignore_ends_mm=4.0)[
        "paths"
    ][0]
    assert r["clear"] is True and r["min_clearance_mm"] >= 0
    r = gp.probe_grid(BOX_GRID, points=pts, diameter=0.004, ignore_ends_mm=10.0)[
        "paths"
    ][0]
    assert r["clear"] is False and r["samples_checked"] == 0 and "error" in r


def test_ignore_ends_only_at_free_ends():
    # A leaves the box top (connector contact) and ends at junction J, where B starts.
    # ignore_ends_mm skips A's free start only; the junction ends of A and B are checked,
    # so a short link between two junctions is still probed.
    paths = [
        {"name": "A", "points": [_mm(50, 30, 40), _mm(50, 30, 58)], "bend_radii": []},
        {"name": "B", "points": [_mm(50, 30, 58), _mm(80, 30, 58)], "bend_radii": []},
    ]
    out = gp.probe_grid(BOX_GRID, paths=paths, diameter=0.004, ignore_ends_mm=10.0)
    a, b = out["paths"]
    assert a["clear"] is True and a["samples_checked"] > 0
    assert b["clear"] is True and b["samples_checked"] > 0
    only_b = gp.probe_grid(
        BOX_GRID, paths=paths, names=["B"], diameter=0.004, ignore_ends_mm=25.0
    )["paths"][0]
    assert only_b["samples_checked"] > 0  # start shared with A (names filter ignored)


def test_paths_file_names_filter_and_default_diameter(tmp_path):
    plan = {
        "paths": [
            {
                "name": "A",
                "points": [_mm(5, 30, 30), _mm(95, 30, 30)],
                "bend_radii": [],
            },
            {
                "name": "B",
                "points": [_mm(5, 50, 30), _mm(95, 50, 30)],
                "diameter": 0.006,
            },
            {"name": "C", "points": [_mm(5, 10, 10), _mm(95, 10, 10)], "margin": 0.02},
        ],
        "wires": ["ignored by the probe"],
    }
    f = tmp_path / "probe.json"
    f.write_text(json.dumps(plan), encoding="utf-8")
    grid_file = tmp_path / "grid.json"
    grid_file.write_text(json.dumps(BOX_GRID), encoding="utf-8")
    out = gp.probe_grid(
        str(grid_file), paths_file=str(f), names=["B", "C"], diameter=0.004
    )
    assert [r["name"] for r in out["paths"]] == ["B", "C"]
    b, c = out["paths"]
    assert b["diameter_mm"] == 6.0 and abs(b["min_clearance_mm"] - 7.0) <= VOXEL_MM
    assert c["diameter_mm"] == 4.0 and c["margin_mm"] == 20.0 and c["clear"] is False
    assert out["summary"]["clear_count"] == 1
    with pytest.raises(gp.GridProbeError, match="names not in the paths"):
        gp.probe_grid(BOX_GRID, paths_file=f, names='["nope"]', diameter=0.004)
    with pytest.raises(gp.GridProbeError, match="exactly one"):
        gp.probe_grid(BOX_GRID, paths_file=f, points=[[0, 0, 0], [1, 0, 0]])
    with pytest.raises(gp.GridProbeError, match="no diameter"):
        gp.probe_grid(BOX_GRID, paths_file=f, names=["A"])


def test_paths_json_string_and_bend_radii_length_check():
    paths = json.dumps([{"name": "L", "points": CORNER, "bend_radii": [0.02]}])
    r = gp.probe_grid(CORNER_GRID, paths=paths, diameter=0.004)["paths"][0]
    assert r["clear"] is True
    with pytest.raises(gp.GridProbeError, match="bend_radii needs 1"):
        gp.probe_grid(
            CORNER_GRID,
            paths=[{"points": CORNER, "bend_radii": [0.02, 0.02]}],
            diameter=0.004,
        )


def test_frame_transform_13_numbers_and_4x4_agree():
    # Sub-frame path along +y at x = 0; the frame turns it 90 deg about Z (sub +y -> grid -x)
    # and moves it to x = 100 mm, y = 50 mm, z = 30 mm: the "beside the box" path, reversed.
    sub = [_mm(0, 5, 0), _mm(0, 95, 0)]
    xf13 = [0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.1, 0.05, 0.03, 1.0]
    m4 = [
        [0.0, -1.0, 0.0, 0.1],
        [1.0, 0.0, 0.0, 0.05],
        [0.0, 0.0, 1.0, 0.03],
        [0, 0, 0, 1],
    ]
    assert gp.as_xf13(m4) == pytest.approx(xf13)
    assert gp.as_xf13({"transform": xf13}) == xf13
    row4 = [
        [0.0, 1.0, 0.0, 0.0],
        [-1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.1, 0.05, 0.03, 1.0],
    ]
    assert gp.as_xf13(row4) == pytest.approx(xf13)
    a = gp.probe_grid(BOX_GRID, points=sub, diameter=0.004, frame_transform=xf13)
    b = gp.probe_grid(
        BOX_GRID, points=sub, diameter=0.004, frame_transform=json.dumps(m4)
    )
    ra, rb = a["paths"][0], b["paths"][0]
    assert ra["clear"] is True and abs(ra["min_clearance_mm"] - 8.0) <= VOXEL_MM
    assert ra["min_clearance_mm"] == rb["min_clearance_mm"]
    assert a["frame_transform"] == xf13
    # Without the transform the same numbers lie on the grid's x = 0 face and leave it at y 60.
    c = gp.probe_grid(BOX_GRID, points=sub, diameter=0.004)["paths"][0]
    assert c["outside_grid"] and c["clear"] is False


def test_hit_in_sub_frame_reports_both_points():
    sub = [_mm(0, 5, 0), _mm(0, 95, 0)]
    xf13 = [0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.1, 0.03, 0.03, 1.0]
    r = gp.probe_grid(BOX_GRID, points=sub, diameter=0.004, frame_transform=xf13)[
        "paths"
    ][0]
    h = r["hits"][0]
    assert h["point_mm"][1] == pytest.approx(30.0, abs=1e-6)
    assert h["point_path_mm"][0] == pytest.approx(0.0, abs=1e-6)
    assert h["point_path_mm"][1] == pytest.approx(100.0 - h["point_mm"][0], abs=1e-6)


def test_grid_summary_without_rle_is_rejected():
    summary = {k: v for k, v in BOX_GRID.items() if k != "occupied_rle"} | {"runs": 1}
    with pytest.raises(gp.GridProbeError, match="summary"):
        gp.probe_grid(summary, points=[[0, 0, 0], [0.01, 0, 0]], diameter=0.004)


def test_sample_path_arc_lengths_and_legs():
    samples, length, err = gp.sample_path(CORNER, [0.02], 0.0005)
    assert err is None
    assert length == pytest.approx(0.1 + 0.01 * math.pi, abs=1e-9)
    ss = [s for _, s, _, _ in samples]
    assert ss == sorted(ss) and ss[0] == 0.0 and ss[-1] == pytest.approx(length)
    assert max(b - a for a, b in itertools.pairwise(ss)) <= 0.0005 + 1e-9
    assert {leg for _, _, leg, _ in samples} == {0, 1}


# ---------------------------------------------------------------------------
# Grid file cache
# ---------------------------------------------------------------------------
def test_grid_file_decoded_once_and_reread_when_rewritten(tmp_path, monkeypatch):
    gp.clear_cache()
    reads = []
    real_read = gp._read_grid
    monkeypatch.setattr(gp, "_read_grid", lambda g: reads.append(g) or real_read(g))
    built = []
    real_probe = gp.GridProbe
    monkeypatch.setattr(
        gp, "GridProbe", lambda g, r: built.append(r) or real_probe(g, r)
    )
    f = tmp_path / "grid.json"
    f.write_text(json.dumps(BOX_GRID), encoding="utf-8")
    through = [_mm(5, 30, 30), _mm(95, 30, 30)]

    first = gp.probe_grid(str(f), points=through, diameter=0.004)
    second = gp.probe_grid(str(f), points=through, diameter=0.004)
    assert len(reads) == 1 and len(built) == 1  # neither re-read nor re-decoded
    assert (first["grid_cache"], second["grid_cache"]) == ("read", "hit")
    assert second["paths"] == first["paths"] and first["paths"][0]["clear"] is False

    # Another reach (diameter) reuses the parsed file but builds its own probe.
    gp.probe_grid(str(f), points=through, diameter=0.006)
    assert len(reads) == 1 and len(built) == 2

    # Rewritten without the obstacle: new key (size and mtime), read again, now clear.
    st = f.stat()
    f.write_text(json.dumps(_grid((50, 30, 30), [])), encoding="utf-8")
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    third = gp.probe_grid(str(f), points=through, diameter=0.004)
    assert len(reads) == 2 and third["grid_cache"] == "read"
    assert third["paths"][0]["clear"] is True
    gp.clear_cache()


def test_grid_payload_dict_is_not_cached():
    gp.clear_cache()
    out = gp.probe_grid(
        BOX_GRID, points=[_mm(5, 50, 30), _mm(95, 50, 30)], diameter=0.004
    )
    assert "grid_cache" not in out and not gp._GRID_CACHE and not gp._PROBE_CACHE


def test_grid_with_hidden_skipped_warns():
    g = dict(
        BOX_GRID,
        hidden_skipped={
            "count": 2,
            "largest": [{"component": "Cover-1", "size_mm": [400, 300, 2]}],
            "components": ["Cover-1", "Lid-1"],
        },
    )
    out = gp.probe_grid(g, points=[_mm(5, 50, 30), _mm(95, 50, 30)], diameter=0.004)
    assert any("2 hidden component(s)" in w and "Cover-1" in w for w in out["warnings"])
