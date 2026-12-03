"""Branch nodes partway along a path: plan graph, wire walk, sizes, predicted lengths (offline)."""

import json
import math
import os
import sys

import pytest

_ADAPTER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ADAPTER_DIR)
import assembly_math as am
import wire_lengths as wl

R = 10.0  # trunk bend radius, mm
L_T = 200.0 + 100.0 - 2 * R + R * math.pi / 2  # filleted trunk


def _stub(end, comp, loc, stub_end):
    return {"end": end, "component": comp, "location_mm": loc, "stub_end_mm": stub_end}


STUBS = [
    _stub("P1.1", "Plug-1", [-10, 0, 0], [0, 0, 0]),
    _stub("P2.1", "Plug-2", [200, 110, 0], [200, 100, 0]),
    _stub("P3.1", "Plug-3", [80, -70, 0], [80, -60, 0]),
]
WIRES = [
    {"name": "W1", "from": "P1.1", "to": "P2.1", "diameter_mm": 1.6},
    {"name": "W2", "from": "P1.1", "to": "P3.1", "diameter_mm": 1.6},
    {"name": "W3", "from": "P3.1", "to": "P2.1", "diameter_mm": 1.6},
]


def _t_plan(branch_start=(0.08, 0, 0)):
    """Trunk T (one 90 deg corner, r 10 mm) and a branch B starting partway along T's first leg."""
    bx, by, bz = branch_start
    return {
        "paths": [
            {
                "name": "T",
                "points": [[0, 0, 0], [0.2, 0, 0], [0.2, 0.1, 0]],
                "bend_radius": R / 1000.0,
            },
            {"name": "B", "points": [[bx, by, bz], [0.08, -0.06, 0]]},
        ]
    }


def _mm(plan):
    return [
        {"name": p["name"], "points": [[v * 1000.0 for v in q] for q in p["points"]]}
        for p in plan["paths"]
    ]


def test_plan_graph_splits_the_host_at_the_branch_start():
    g = am.plan_graph(_mm(_t_plan()), 1.0)
    assert [
        (pc["path"], round(pc["from_mm"], 6), round(pc["to_mm"], 6))
        for pc in g["pieces"]
    ] == [
        (0, 0.0, 80.0),
        (0, 80.0, 300.0),
        (1, 0.0, 60.0),
    ]
    (j,) = g["junctions"]
    assert j["path"] == 0 and j["at_mm"] == 80.0 and j["branch"] == "B"
    assert (
        j["node"] == g["ends"][1][0]
    )  # the branch's start node joins both trunk pieces
    # an end of the trunk is not a junction, nor a branch end farther than snap_mm
    far = am.plan_graph(_mm(_t_plan((0.08, -0.002, 0))), 1.0)
    assert far["junctions"] == [] and len(far["pieces"]) == 2
    near = am.plan_graph(_mm(_t_plan((0.08, -0.0005, 0))), 1.0)
    assert near["junctions"][0]["off_mm"] == 0.5


def test_predicted_lengths_walk_through_the_junction():
    res = wl.predict_wire_lengths(_t_plan(), WIRES, stubs=STUBS)
    by = {w["name"]: w for w in res["wires"]}
    assert not res["problems"]
    assert by["W1"]["path_mm"] == pytest.approx(L_T, abs=1e-3)
    assert by["W1"]["paths"] == ["T"]
    assert by["W2"]["path_mm"] == pytest.approx(80.0 + 60.0, abs=1e-3)
    assert by["W2"]["paths"] == ["T", "B"]
    assert by["W3"]["path_mm"] == pytest.approx(60.0 + L_T - 80.0, abs=1e-3)
    assert by["W3"]["predicted_mm"] == pytest.approx(60.0 + L_T - 80.0 + 20.0, abs=0.01)
    assert not any(w["estimated"] for w in res["wires"])
    assert res["junctions"] == [{"path": "T", "at_mm": 80.0, "branch": "B"}]
    json.dumps(res)


def test_branch_on_the_second_leg_keeps_the_fillet_on_the_first_piece():
    plan = _t_plan()
    plan["paths"][1]["points"] = [[0.2, 0.05, 0], [0.26, 0.05, 0]]
    stubs = STUBS[:2] + [_stub("P3.1", "Plug-3", [270, 50, 0], [260, 50, 0])]
    res = wl.predict_wire_lengths(plan, WIRES, stubs=stubs)
    by = {w["name"]: w for w in res["wires"]}
    first = (
        200.0 + 50.0 - 2 * R + R * math.pi / 2
    )  # stub end -> junction, corner filleted
    assert by["W2"]["path_mm"] == pytest.approx(first + 60.0, abs=1e-3)
    assert by["W3"]["path_mm"] == pytest.approx(60.0 + 50.0, abs=1e-3)
    assert by["W1"]["path_mm"] == pytest.approx(L_T, abs=1e-3)


def test_junction_inside_a_fillet_is_flagged_and_estimated():
    plan = _t_plan((0.195, 0, 0))  # 5 mm before a corner whose tangent length is 10 mm
    plan["paths"][1]["points"][1] = [0.195, -0.06, 0]
    stubs = STUBS[:2] + [_stub("P3.1", "Plug-3", [195, -70, 0], [195, -60, 0])]
    res = wl.predict_wire_lengths(plan, WIRES, stubs=stubs)
    probs = [p for p in res["problems"] if p.get("path") == "T"]
    assert len(probs) == 1 and "inside that corner's fillet" in probs[0]["problem"]
    by = {w["name"]: w for w in res["wires"]}
    assert by["W2"]["estimated"] and by["W3"]["estimated"]
    assert not by["W1"]["estimated"]  # the whole trunk is still exact


def test_sizes_per_piece_and_the_biggest_piece_sizes_the_path():
    ends, _ = am.wire_end_points_mm(STUBS, [])
    wires = WIRES + [{"name": "W4", "from": "P1.1", "to": "P3.1", "diameter_mm": 1.6}]
    r = am.size_paths_by_wire_sets(
        _mm(_t_plan()), wires, ends, [[2, 6.0], [3, 9.3]], 5.0, 1.0
    )
    t = {p["name"]: p for p in r["paths"]}["T"]
    assert t["wires"] == ["W1", "W2", "W3", "W4"]
    assert t["wire_count"] == 3 and t["diameter_mm"] == 9.3
    assert [(pc["wire_count"], pc["diameter_mm"]) for pc in t["pieces"]] == [
        (3, 9.3),
        (2, 6.0),
    ]
    assert r["placed"] == ["W1", "W2", "W3", "W4"] and not r["problems"]
    assert r["junctions"][0]["path"] == "T"
    # only the branch wire: the trunk's far piece carries nothing
    r2 = am.size_paths_by_wire_sets(_mm(_t_plan()), WIRES[1:2], ends, [], 5.0, 1.0)
    assert [p["problem"] for p in r2["problems"]] == [
        "carries no wire from 80.0 to 300.0 mm along it"
    ]


def test_follow_plan_keeps_a_branch_start_on_a_leg():
    plan = {
        "paths": [
            {"name": "T", "points": [[0, 0, 0], [0.1, 0, 0]]},
            {"name": "B", "points": [[0.04, 0, 0], [0.04, -0.03, 0]]},
        ]
    }
    cands = [("J1.1", [0.041, 0.001, 0.0])]  # within max_move of the branch start
    out, moves = am.follow_plan(plan, cands, max_move=0.02)
    assert out["paths"][1]["points"][0] == [0.04, 0, 0]
    assert not any(m["path"] == "B" and m["end"] == "start" for m in moves)


def test_plan_probe_sizes_walks_a_t_branch(monkeypatch, tmp_path):
    """The tool end to end with the execution server faked: the branch wires are placed, the
    junction is reported and the split trunk's pieces go to the probe file."""
    import server

    def fake(tool, params, *a, **k):
        if tool == "routing_status":
            payload = {
                "document": "Harness.SLDASM",
                "route": {"wires": WIRES, "stub_check": {"stubs": STUBS}},
            }
        elif tool == "route_path":
            payload = {"paths": [], "junctions": [], "fan_out": []}
        else:
            raise AssertionError(tool)
        return {
            "status": "COMPLETED",
            "stateVersion": 1,
            "cadState": {
                "activeDocument": "Harness.SLDASM",
                "features": [json.dumps(payload)],
            },
        }

    monkeypatch.setattr(server, "_call_raw", fake)
    probe = tmp_path / "t.probe.json"
    out = server.plan_probe_sizes(
        route="Harness-1", plan=json.dumps(_t_plan()), probe_out=str(probe)
    )
    pl = json.loads(out.split("| plan_probe_sizes | ", 1)[1])
    assert pl["placed"] == 3 and pl["problems_count"] == 0
    assert pl["junctions"] == [
        {"path": "T", "at_mm": 80.0, "branch": "B", "off_mm": 0.0}
    ]
    assert pl["predicted_lengths"]["W2"] == pytest.approx(80.0 + 60.0 + 20.0, abs=0.01)
    trunk = json.loads(probe.read_text(encoding="utf-8"))["paths"][0]
    assert [pc["wires"] for pc in trunk["pieces"]] == [["W1", "W2"], ["W1", "W3"]]
