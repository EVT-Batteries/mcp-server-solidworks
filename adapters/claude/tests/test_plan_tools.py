"""Offline tests: fillet geometry (tangent points, expected length), the plan check of route_follow,
the route_covering export guard and the ignored_hits cap of check_path_clearance."""

import ast
import json
import math
import sys
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

_ADAPTER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ADAPTER_DIR))
import assembly_math as am
import corridor
import server


def _dist(a, b):
    return math.dist(a, b)


# ---------------------------------------------------------------------------
# Fillet geometry: pure math behind create_3d_path's expected length
# ---------------------------------------------------------------------------
def test_fillet_tangent_points_90_degrees():
    pts = [[0.0, 0.0, 0.0], [0.1, 0.0, 0.0], [0.1, 0.1, 0.0]]
    r = 0.02
    th, t, t1, t2, cen, _e1, _u1 = corridor._corner_arc(*pts, r)
    assert th == pytest.approx(math.pi / 2)
    assert t == pytest.approx(r)  # r * tan(45 deg)
    assert t1 == pytest.approx([0.1 - r, 0.0, 0.0])
    assert t2 == pytest.approx([0.1, r, 0.0])
    assert cen == pytest.approx([0.1 - r, r, 0.0])
    # Both tangent points sit at distance r from the arc centre.
    assert _dist(t1, cen) == pytest.approx(r)
    assert _dist(t2, cen) == pytest.approx(r)


@pytest.mark.parametrize("deflection_deg", [30.0, 60.0, 90.0, 135.0])
def test_fillet_expected_length_matches_formula(deflection_deg):
    th = math.radians(deflection_deg)
    a, b, r = 0.2, 0.15, 0.015
    p0 = [0.0, 0.0, 0.0]
    p1 = [a, 0.0, 0.0]
    p2 = [a + b * math.cos(th), b * math.sin(th), 0.0]
    t = r * math.tan(th / 2)
    expected = a + b - 2 * t + r * th
    samples, length = corridor.filleted_samples([p0, p1, p2], r, step=0.001)
    assert length == pytest.approx(expected, rel=1e-9)
    # The sampled curve is a chain of chords: never longer than the exact length, and close to it.
    chain = sum(
        _dist(samples[k][0], samples[k + 1][0]) for k in range(len(samples) - 1)
    )
    assert chain <= expected + 1e-9
    assert chain == pytest.approx(expected, rel=2e-3)


def test_fillet_per_corner_radii_and_3d_u_loop():
    # A U loop in 3D: four 90 degree bends of radius r replace 4r of the corner legs by 4 * r * pi/2
    # of arc, so the length is the polyline length minus 4r(2 - pi/2) (the TODO.md service-loop formula).
    d, r, w = 0.05, 0.01, 0.2
    pts = [
        [0, 0, 0],
        [w, 0, 0],
        [w, 0, d],
        [w + 0.1, 0, d],
        [w + 0.1, 0, 0],
        [w + 0.3, 0, 0],
    ]
    pts = [[float(v) for v in p] for p in pts]
    # Leg 1 turns up, leg 2 turns right, leg 3 down, leg 4 right: 4 corners, each 90 degrees.
    tans = corridor.corner_tangents(pts, r)
    assert [round(math.degrees(x[0])) for x in tans] == [90, 90, 90, 90]
    assert all(x[1] == pytest.approx(r) for x in tans)
    poly = sum(_dist(pts[k], pts[k + 1]) for k in range(len(pts) - 1))
    _, length = corridor.filleted_samples(pts, r, step=0.001)
    assert length == pytest.approx(poly - 4 * r * (2 - math.pi / 2))
    # One radius per corner (create_3d_path bend_radii): tangents follow each radius.
    radii = [0.01, 0.02, 0.01, 0.005]
    tans = corridor.corner_tangents(pts, radii)
    assert [x[1] for x in tans] == pytest.approx(radii)
    chk = corridor.fillet_check(pts, radii)
    assert chk["ok"] and len(chk["legs"]) == 5


def test_fillet_check_reports_leg_without_room():
    pts = [[0, 0, 0], [0.05, 0, 0], [0.05, 0.03, 0], [0.0, 0.03, 0]]
    pts = [[float(v) for v in p] for p in pts]
    chk = corridor.fillet_check(pts, [0.02, 0.02])
    assert chk["ok"] is False  # the 0.03 leg needs 0.04
    assert chk["worst_leg"] == 1
    assert chk["legs"][1]["slack"] == pytest.approx(-0.01)


# ---------------------------------------------------------------------------
# route_follow: plan shape check
# ---------------------------------------------------------------------------
def _plan(**over):
    path = {
        "name": "A",
        "points": [[0, 0, 0], [0.1, 0, 0], [0.1, 0.1, 0]],
        "bend_radii": [0.02],
    }
    path.update(over)
    return {"fan_out": [], "paths": [path]}


def test_validate_plan_accepts_good_plans():
    assert am.validate_plan(_plan()) == []
    assert am.validate_plan(_plan(bend_radii=[], bend_radius=0.01)) == []
    assert am.validate_plan(_plan(), {"A.start": 2, "A.end": 1}) == []


@pytest.mark.parametrize(
    ("plan", "needle"),
    [
        (_plan(bend_radii=[0.02, 0.02]), "2 values but the path has 1 corners"),
        (_plan(name=""), "has no name"),
        (_plan(points=[[0, 0, 0]]), "at least 2 points"),
        (_plan(points=[[0, 0], [1, 1]]), "three finite numbers"),
        (_plan(bend_radii=[-0.01]), "numbers >= 0"),
        (_plan(bend_radius="x"), "bend_radius must be"),
        (
            {"paths": [{"name": "A", "points": [[0, 0, 0], [1, 0, 0]]}] * 2},
            "duplicate path name",
        ),
        ({"paths": ["x"]}, "not an object"),
        ({"paths": [], "fan_out": []}, "no paths"),
        ({"paths": _plan()["paths"], "fan_out": "x"}, "fan_out"),
    ],
)
def test_validate_plan_finds_errors(plan, needle):
    assert any(needle in e for e in am.validate_plan(plan)), am.validate_plan(plan)


def test_validate_plan_lead_points_keys():
    errors = am.validate_plan(_plan(), {"B.start": 1, "A.middle": 1})
    assert len(errors) == 2


def test_route_follow_rejects_bad_plan_before_any_model_call(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the model must not be touched")

    monkeypatch.setattr(server, "_call_raw", boom)
    monkeypatch.setattr(server, "_call_json", boom)
    bad = json.dumps(_plan(bend_radii=[0.02, 0.02, 0.02]))
    with pytest.raises(ToolError, match="nothing was changed.*bend_radii has 3 values"):
        server.route_follow(
            route="R-1", plan=bad, from_to="x.xlsx", reimport=True, draw=True
        )
    unnamed = json.dumps(_plan(name=None))
    with pytest.raises(ToolError, match="has no name"):
        server.route_follow(route="R-1", plan=unnamed, reimport=False)


# ---------------------------------------------------------------------------
# route_covering export guard
# ---------------------------------------------------------------------------
def _response(payload: dict) -> dict:
    return {
        "status": "COMPLETED",
        "stateVersion": 1,
        "cadState": {"features": [json.dumps(payload)]},
    }


def _fake_server(monkeypatch, export_payload, wires, tmp_written):
    calls = []

    def fake(tool, params, *a, **k):
        calls.append((tool, params))
        if tool == "route_covering":
            Path(params["file_path"]).write_text(tmp_written, encoding="utf-8")
            return _response(export_payload)
        if tool == "routing_status":
            return _response({"route": {"wires": wires}})
        raise AssertionError(tool)

    monkeypatch.setattr(server, "_call_raw", fake)
    return calls


def _parse(text: str) -> dict:
    """The JSON payload of a COMPLETED result text (`features=['{...}']`)."""
    return json.loads(ast.literal_eval(text.partition("features=")[2])[0])


def test_route_covering_export_empty_keeps_existing_file(monkeypatch, tmp_path):
    target = tmp_path / "cov.json"
    target.write_text('{"coverings": [{"wires": ["W1", "W2"]}]}', encoding="utf-8")
    wires = [
        {"name": "W1", "segments": [3]},
        {"name": "W2", "segments": []},
        {"name": "W3"},
    ]
    _fake_server(
        monkeypatch, {"exported": 0, "coverings": []}, wires, '{"coverings": []}'
    )
    out = server.route_covering("R-1", action="export", file_path=str(target))
    assert "wires_without_path" in out and '"W2"' in out
    assert "file_kept" in out and "NOT overwritten" in out
    assert "W2" in out
    assert json.loads(target.read_text(encoding="utf-8"))["coverings"][0]["wires"] == [
        "W1",
        "W2",
    ]
    assert not (tmp_path / "cov.json.new").exists()


def test_route_covering_export_nonempty_replaces_file(monkeypatch, tmp_path):
    target = tmp_path / "cov.json"
    target.write_text('{"coverings": []}', encoding="utf-8")
    new = '{"coverings": [{"wires": ["W1", "W2"]}]}'
    calls = _fake_server(
        monkeypatch, {"exported": 1, "coverings": [{"wires": ["W1", "W2"]}]}, [], new
    )
    out = server.route_covering(
        "R-1", action="export", file_path=str(target), compact=True
    )
    assert target.read_text(encoding="utf-8") == new
    assert "coverings_count" in out
    assert [c[0] for c in calls] == [
        "route_covering"
    ]  # no extra status call when not empty
    assert not (tmp_path / "cov.json.new").exists()


def test_route_covering_export_empty_without_existing_file_is_written_with_warning(
    monkeypatch, tmp_path
):
    target = tmp_path / "cov.json"
    _fake_server(
        monkeypatch,
        {"exported": 0, "coverings": []},
        [{"name": "W1", "segments": [1]}],
        '{"coverings": []}',
    )
    out = server.route_covering("R-1", action="export", file_path=str(target))
    assert target.is_file()
    assert "an import of it will fail" in out
    assert '"wires_without_path_count":0' in out


def test_wires_without_path_needs_segment_data():
    assert am.wires_without_path([{"name": "W1"}]) is None
    assert am.wires_without_path(
        [{"name": "W1", "segments": []}, {"name": "W2", "segments": [1]}]
    ) == ["W1"]


# ---------------------------------------------------------------------------
# check_path_clearance: ignored_hits cap
# ---------------------------------------------------------------------------
def _hits(n):
    return [
        {"components": ["Plug-1", f"Seg-{i % 2}"], "volume_mm3": float(i)}
        for i in range(n)
    ]


def test_limit_ignored_hits_caps_and_groups():
    pl = {"ignored_hits": _hits(10)}
    am.limit_ignored_hits(pl, 3)
    assert len(pl["ignored_hits"]) == 3
    assert [h["volume_mm3"] for h in pl["ignored_hits"]] == [9.0, 8.0, 7.0]
    assert pl["ignored_hits_count"] == 10 and pl["ignored_hits_truncated"] is True
    groups = pl["ignored_hits_by_component"]
    assert sum(g["count"] for g in groups) == 10 and len(groups) == 2
    small = {"ignored_hits": _hits(2)}
    am.limit_ignored_hits(small, 3)
    assert len(small["ignored_hits"]) == 2 and "ignored_hits_truncated" not in small
    none: dict = {}
    am.limit_ignored_hits(none, 3)
    assert none == {}


def test_check_path_clearance_single_call_applies_limit(monkeypatch):
    payload = {
        "paths": 1,
        "interference_count": 0,
        "clear": True,
        "ignored_hits": _hits(8),
    }
    monkeypatch.setattr(server, "_call_raw", lambda tool, params: _response(payload))
    out = server.check_path_clearance(
        points="[[0,0,0],[1,0,0]]", diameter=0.01, limit=2
    )
    assert '"ignored_hits_count":8' in out and '"ignored_hits_truncated":true' in out
    pl = _parse(out)
    assert len(pl["ignored_hits"]) == 2


def test_load_plan_arg_configurations(tmp_path):
    import json as _json

    import assembly_math as _am

    plan_a = {"fan_out": [], "paths": [{"name": "p", "points": [[0, 0, 0], [1, 0, 0]]}]}
    plan_b = {"fan_out": [], "paths": [{"name": "q", "points": [[0, 0, 0], [0, 1, 0]]}]}
    one = tmp_path / "one.json"
    one.write_text(_json.dumps({"note": "n", "configurations": {"Default": plan_a}}), encoding="utf-8")
    two = tmp_path / "two.json"
    two.write_text(
        _json.dumps({"configurations": {"Top": plan_a, "Bottom": plan_b}}), encoding="utf-8"
    )
    flat = tmp_path / "flat.json"
    flat.write_text(_json.dumps(plan_b), encoding="utf-8")
    assert _am.load_plan_arg(str(one)) == plan_a
    assert _am.load_plan_arg(f"{two}#bottom") == plan_b
    assert _am.load_plan_arg(str(flat)) == plan_b
    assert _am.load_plan_arg(_json.dumps(plan_a)) == plan_a
    with pytest.raises(ValueError, match="Top, Bottom"):
        _am.load_plan_arg(str(two))
    with pytest.raises(ValueError, match="no configuration 'Side'"):
        _am.load_plan_arg(f"{two}#Side")
    with pytest.raises(ValueError, match="has no 'configurations'"):
        _am.load_plan_arg(f"{flat}#Top")
    assert _am.split_plan_ref(f"{two}#Top") == (str(two), "Top")
