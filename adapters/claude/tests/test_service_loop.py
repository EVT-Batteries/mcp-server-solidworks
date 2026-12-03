"""service_loop: target length by a loop on one leg (pure math) and create_3d_path's use of it."""

import ast
import json
import math
import sys
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server
import service_loop as sl
import wire_lengths as wl


def _drawn_primitives(points, radii):
    """The lines and arcs create_3d_path draws (an independent re-construction of the C# draw):
    [('line', a, b) | ('arc', t_in, t_out, centre, r)]; corners must fit (no scaling)."""
    n = len(points)
    t_in, t_out, arcs = [None] * n, [None] * n, [None] * n
    for i in range(1, n - 1):
        r = radii[i - 1]
        u = sl._unit(sl._sub(points[i - 1], points[i]))
        v = sl._unit(sl._sub(points[i + 1], points[i]))
        theta = math.acos(max(-1.0, min(1.0, sl._dot(u, v))))
        if r <= 0 or math.pi - theta < 1e-6:
            continue
        ti = r / math.tan(theta / 2)
        w = sl._unit(sl._add(u, v))
        t_in[i] = sl._add(points[i], sl._mul(u, ti))
        t_out[i] = sl._add(points[i], sl._mul(v, ti))
        arcs[i] = (sl._add(points[i], sl._mul(w, r / math.sin(theta / 2))), r)
    out, cur = [], points[0]
    for i in range(1, n):
        end = t_in[i] if i < n - 1 and t_in[i] is not None else points[i]
        if sl._dist(cur, end) > 1e-12:
            out.append(("line", cur, end))
        if i < n - 1 and t_in[i] is not None:
            out.append(("arc", t_in[i], t_out[i], *arcs[i]))
            cur = t_out[i]
        else:
            cur = points[i]
    return out


def _primitive_length(p):
    if p[0] == "line":
        return sl._dist(p[1], p[2])
    _, a, b, c, r = p
    assert sl._dist(a, c) == pytest.approx(r, abs=1e-12)
    assert sl._dist(b, c) == pytest.approx(r, abs=1e-12)
    ca, cb = sl._unit(sl._sub(a, c)), sl._unit(sl._sub(b, c))
    return r * math.acos(max(-1.0, min(1.0, sl._dot(ca, cb))))


def _geometry_length(points, radii):
    return sum(_primitive_length(p) for p in _drawn_primitives(points, radii))


def _all_non_adjacent_min(points):
    n_legs = len(points) - 1
    return min(
        sl.segment_distance(points[i], points[i + 1], points[j], points[j + 1])
        for i in range(n_legs)
        for j in range(i + 2, n_legs)
    )


STRAIGHT = [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0]]


# ---------------------------------------------------------------------------
# drawn_length: twin of the C# DrawFilletedPolyline
# ---------------------------------------------------------------------------
def test_drawn_length_matches_drawn_geometry_and_wire_lengths():
    pts = [[0, 0, 0], [0.2, 0, 0], [0.2, 0.15, 0.05], [0.0, 0.3, 0.1], [0.0, 0.3, 0.4]]
    radii = [0.02, 0.03, 0.01]
    got = sl.drawn_length(pts, radii)
    assert got == pytest.approx(_geometry_length(pts, radii), abs=1e-12)
    assert got == pytest.approx(wl.filleted_length(pts, radii)["length"], abs=1e-12)


def test_drawn_length_scales_bends_sharing_a_short_leg_like_the_server():
    # Two 90 deg bends of 0.03 on a 0.04 leg: both scaled by 0.04 / 0.06.
    pts = [[0, 0, 0], [0.1, 0, 0], [0.1, 0.04, 0], [0.2, 0.04, 0]]
    got, scaled = sl._fillet(pts, [0.03, 0.03])
    assert scaled == [1, 2]
    r = 0.03 * (0.04 + 1e-9) / 0.06
    # the server's 1e-9 m leg slack lets the two arcs overlap by 1e-9 m
    assert got == pytest.approx(_geometry_length(pts, [r, r]), abs=3e-9)


def test_drawn_length_leaves_straight_through_corners_sharp():
    pts = [[0, 0, 0], [0.5, 0, 0], [1.0, 0, 0]]
    assert sl.drawn_length(pts, [0.05]) == pytest.approx(1.0, abs=1e-15)


# ---------------------------------------------------------------------------
# Circle loop
# ---------------------------------------------------------------------------
def test_circle_loop_lengthens_straight_metre_to_target():
    spec = {
        "after_point": 0,
        "station_m": 0.3,
        "turn_toward": "+y",
        "step": 0.008,
        "target_length_m": 1.05,
        "min_radius_m": 0.005,
    }
    plan = sl.plan_service_loop(STRAIGHT, [], spec)
    pts, radii = plan["points"], plan["bend_radii"]
    assert len(pts) == 8 and plan["inserted"] == [1, 2, 3, 4, 5, 6]
    assert sl.drawn_length(pts, radii) == pytest.approx(1.05, abs=1e-9)
    assert _geometry_length(pts, radii) == pytest.approx(1.05, abs=1e-9)
    assert sl._fillet(pts, radii)[1] == []  # nothing scaled down
    R = plan["size"]["loop_radius_m"]
    assert all(r >= spec["min_radius_m"] for r in radii)
    assert radii == pytest.approx([0.95 * R] * 6)
    # 8 R of legs less four 0.95 R fillets: ~6.4 mm per mm of R, more while step is large
    # against R (the climbing legs)
    assert 6.37 < plan["extra_m"] / R < 7.5
    # No two non-adjacent legs closer than step; the crossing is exactly step above.
    assert _all_non_adjacent_min(pts) >= spec["step"] - 1e-9
    assert plan["min_leg_distance_m"] == pytest.approx(spec["step"], abs=1e-9)
    # The loop goes to +y, climbs along +z (x cross y) and leaves the leg's ends unchanged.
    assert max(p[1] for p in pts) == pytest.approx(2 * R)
    assert max(p[2] for p in pts) == pytest.approx(0.008)
    assert pts[0] == [0.0, 0.0, 0.0] and pts[-1] == [1.0, 0.0, 0.0]
    assert pts[1] == pytest.approx([0.3, 0.0, 0.0])


def test_circle_loop_on_a_bent_route_keeps_other_corners():
    pts = [[0, 0, 0], [0.4, 0, 0], [0.4, 0.6, 0], [0.4, 0.6, 0.3]]
    radii = [0.03, 0.02]
    base = sl.drawn_length(pts, radii)
    spec = {
        "after_point": 1,
        "station_m": 0.2,
        "turn_toward": [1, 0.5, 0],
        "step": 0.01,
        "target_length_m": base + 0.12,
        "min_radius_m": 0.01,
    }
    plan = sl.plan_service_loop(pts, radii, spec)
    assert plan["base_length_m"] == pytest.approx(base)
    assert plan["length_m"] == pytest.approx(base + 0.12, abs=1e-9)
    assert _geometry_length(plan["points"], plan["bend_radii"]) == pytest.approx(
        base + 0.12, abs=1e-9
    )
    assert plan["bend_radii"][0] == 0.03 and plan["bend_radii"][-1] == 0.02
    assert plan["points"][0] == pts[0] and plan["points"][-1] == pts[-1]
    # turn_toward's part along the leg (+y) is dropped: the loop goes to +x
    assert max(p[0] for p in plan["points"]) > 0.4 + 0.02
    assert _all_non_adjacent_min(plan["points"]) >= 0.01 - 1e-9


def test_circle_loop_negative_axis_and_default_min_radius():
    plan = sl.plan_service_loop(
        STRAIGHT,
        [],
        {
            "after_point": -1,
            "station_m": 0.5,
            "turn_toward": "-z",
            "step": 0.005,
            "target_length_m": 1.2,
        },
        default_min_radius=0.01,
    )
    assert plan["length_m"] == pytest.approx(1.2, abs=1e-9)
    assert min(p[2] for p in plan["points"]) < -0.02
    assert min(plan["bend_radii"]) >= 0.01


# ---------------------------------------------------------------------------
# U loop
# ---------------------------------------------------------------------------
def test_u_loop_closed_form():
    r = 0.01
    spec = {
        "after_point": 0,
        "station_m": 0.4,
        "turn_toward": "+y",
        "step": 0.03,
        "target_length_m": 1.05,
        "min_radius_m": r,
        "style": "u",
    }
    plan = sl.plan_service_loop(STRAIGHT, [], spec)
    depth = (0.05 + 4 * r * (2 - math.pi / 2)) / 2
    assert plan["size"]["depth_m"] == pytest.approx(depth)
    assert plan["size"]["width_m"] == pytest.approx(0.03)
    assert plan["length_m"] == pytest.approx(1.05, abs=1e-9)
    assert _geometry_length(plan["points"], plan["bend_radii"]) == pytest.approx(
        1.05, abs=1e-9
    )
    assert _all_non_adjacent_min(plan["points"]) >= 0.03 - 1e-9


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "style,target,match",
    [
        ("circle", 1.01, "too small"),
        ("u", 1.01, "too small"),
        ("circle", 3.0, "too large"),
        ("circle", 0.99, "not longer"),
    ],
)
def test_refuses_extra_length_out_of_range(style, target, match):
    spec = {
        "after_point": 0,
        "station_m": 0.3,
        "turn_toward": "+y",
        "step": 0.01,
        "target_length_m": target,
        "min_radius_m": 0.02,
        "style": style,
    }
    with pytest.raises(sl.ServiceLoopError, match=match):
        sl.plan_service_loop(STRAIGHT, [], spec)


def test_refuses_loop_larger_than_max_size():
    base = {
        "after_point": 0,
        "station_m": 0.3,
        "turn_toward": "+y",
        "step": 0.01,
        "target_length_m": 1.3,
        "min_radius_m": 0.01,
        "max_size_m": 0.05,
    }
    with pytest.raises(sl.ServiceLoopError, match="too large"):
        sl.plan_service_loop(STRAIGHT, [], base)
    with pytest.raises(sl.ServiceLoopError, match="max_size_m"):
        sl.plan_service_loop(STRAIGHT, [], dict(base, style="u"))


def test_refuses_loop_that_comes_too_close_to_another_leg():
    # A hairpin: the return leg runs 20 mm beside the first one, on the side the loop turns to.
    pts = [[0, 0, 0], [0.5, 0, 0], [0.5, 0.02, 0], [0, 0.02, 0]]
    spec = {
        "after_point": 0,
        "station_m": 0.2,
        "turn_toward": "+y",
        "step": 0.005,
        "target_length_m": sl.drawn_length(pts, [0, 0]) + 0.1,
        "min_radius_m": 0.005,
    }
    with pytest.raises(sl.ServiceLoopError, match="less than step"):
        sl.plan_service_loop(pts, [0.0, 0.0], spec)
    # Turned away from the return leg it fits.
    plan = sl.plan_service_loop(pts, [0.0, 0.0], dict(spec, turn_toward="-y"))
    assert plan["min_leg_distance_m"] >= 0.005 - 1e-9


@pytest.mark.parametrize(
    "change,match",
    [
        ({"turn_toward": "+x"}, "parallel"),
        ({"step": 0}, "step must be > 0"),
        ({"station_m": 1.5}, "inside leg"),
        ({"after_point": 3}, "leg start"),
        ({"style": "spiral"}, "style"),
        ({"min_radius_m": None}, "min_radius_m"),
        ({"turn_toward": "up"}, "direction"),
    ],
)
def test_refuses_bad_spec(change, match):
    spec = {
        "after_point": 0,
        "station_m": 0.3,
        "turn_toward": "+y",
        "step": 0.01,
        "target_length_m": 1.05,
        "min_radius_m": 0.01,
    }
    spec.update(change)
    spec = {k: v for k, v in spec.items() if v is not None}
    with pytest.raises(sl.ServiceLoopError, match=match):
        sl.plan_service_loop(STRAIGHT, [], spec)


def test_refuses_when_leg_after_station_is_too_short():
    spec = {
        "after_point": 0,
        "station_m": 0.97,
        "turn_toward": "+y",
        "step": 0.01,
        "target_length_m": 1.05,
        "min_radius_m": 0.01,
    }
    with pytest.raises(sl.ServiceLoopError, match="no room"):
        sl.plan_service_loop(STRAIGHT, [], spec)


# ---------------------------------------------------------------------------
# create_3d_path(service_loop=..., dry_run=...)
# ---------------------------------------------------------------------------
_SPEC = json.dumps(
    {
        "after_point": 0,
        "station_m": 0.3,
        "turn_toward": "+y",
        "step": 0.008,
        "target_length_m": 1.05,
        "min_radius_m": 0.005,
    }
)


def test_create_3d_path_dry_run_draws_nothing(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("dry run must not call the execution server")

    monkeypatch.setattr(server, "_call_raw", boom)
    out = server.create_3d_path(
        points=json.dumps(STRAIGHT), service_loop=_SPEC, dry_run=True
    )
    assert out.startswith("COMPLETED | create_3d_path | ")
    pl = json.loads(out.partition(" | create_3d_path | ")[2])
    assert pl["dry_run"] and pl["length_m"] == pytest.approx(1.05, abs=1e-8)
    assert pl["path"]["points"] == pl["points"] and len(pl["bend_radii"]) == 6
    # Without a loop: the plain route's planned length.
    out = server.create_3d_path(
        points="[[0,0,0],[0.1,0,0],[0.1,0.1,0]]", bend_radius=0.01, dry_run=True
    )
    pl = json.loads(out.partition(" | create_3d_path | ")[2])
    assert pl["length_m"] == pytest.approx(0.2 - 0.02 + 0.01 * math.pi / 2, abs=1e-9)


def test_create_3d_path_sends_loop_once_and_reports_lengths(monkeypatch):
    calls = []

    def fake(tool, params):
        calls.append((tool, params))
        pts = json.loads(params["points"])
        radii = json.loads(params["bend_radii"])
        return {
            "status": "COMPLETED",
            "stateVersion": 1,
            "cadState": {
                "features": [
                    json.dumps(
                        {
                            "sketch": "3DSketch1",
                            "action": "created",
                            "length_m": round(sl.drawn_length(pts, radii), 6),
                        }
                    )
                ]
            },
        }

    monkeypatch.setattr(server, "_call_raw", fake)
    out = server.create_3d_path(points=json.dumps(STRAIGHT), service_loop=_SPEC)
    assert len(calls) == 1 and calls[0][0] == "create_3d_path"
    assert len(json.loads(calls[0][1]["points"])) == 8
    pl = json.loads(ast.literal_eval(out.partition("features=")[2])[0])
    loop = pl["service_loop"]
    assert loop["target_length_m"] == 1.05 and loop["drawn_length_m"] == 1.05
    assert abs(loop["difference_m"]) <= 1e-6 and "warnings" not in pl


def test_create_3d_path_refuses_before_drawing(monkeypatch):
    monkeypatch.setattr(server, "_call_raw", lambda *a, **k: pytest.fail("drew"))
    spec = json.loads(_SPEC)
    spec["target_length_m"] = 1.001
    with pytest.raises(ToolError, match="too small"):
        server.create_3d_path(
            points=json.dumps(STRAIGHT), service_loop=json.dumps(spec)
        )
    with pytest.raises(ToolError, match="polyline"):
        server.create_3d_path(
            points=json.dumps(STRAIGHT), kind="spline", service_loop=_SPEC
        )
