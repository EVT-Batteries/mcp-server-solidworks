"""route_plan: route plans from drawn sketches, lengths of sketch-only routes (offline).

The fixtures have the shape measure_curves(include_geometry=True) returns for a sketch
(per_segment [{kind, length_m, construction, start, end, center?, radius?}], metres) and
routing_status(check_stubs=True) for stubs (stub_check.stubs [{end, component, location_mm,
stub_end_mm, direction}]).
"""

import json
import math
import os
import random
import sys

import pytest

_ADAPTER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ADAPTER_DIR)
import assembly_math as am
import route_plan as rp
import wire_lengths as wl


def line(a, b):
    return {
        "kind": "line",
        "length_m": round(am.norm(am.sub(b, a)), 6),
        "construction": False,
        "start": a,
        "end": b,
    }


def arc(a, b, c, r):
    phi = math.acos(am.dot(am.sub(a, c), am.sub(b, c)) / (r * r))
    return {
        "kind": "arc",
        "length_m": round(r * phi, 6),
        "construction": False,
        "start": a,
        "end": b,
        "center": c,
        "radius": r,
    }


def sketch(name, segs, shuffle_seed=None):
    segs = list(segs)
    if (
        shuffle_seed is not None
    ):  # SOLIDWORKS lists segments in no particular order or direction
        rnd = random.Random(shuffle_seed)
        rnd.shuffle(segs)
        for s in segs:
            if rnd.random() < 0.5:
                s["start"], s["end"] = s["end"], s["start"]
    return {"name": name, "kind": "3d", "per_segment": segs}


def stub(end, comp, loc_m, end_m):
    return {
        "end": end,
        "component": comp,
        "location_mm": [v * 1000 for v in loc_m],
        "stub_end_mm": [v * 1000 for v in end_m],
        "direction": am.unit(am.sub(end_m, loc_m)),
    }


# A drawn route: Plug-1 fanned (2 cavities, straight legs to a join at x = 20 mm), a trunk from
# the join to Plug-2 with one 90 deg corner (r 10 mm), and a branch to Plug-3 leaving the trunk
# at x = 50 mm (the trunk line is split there, as SOLIDWORKS draws a breakout).
JOIN = [0.02, 0, 0]
SEGS = [
    line([-0.01, 0.002, 0], [0, 0.002, 0]),  # stub P1.1
    line([-0.01, -0.002, 0], [0, -0.002, 0]),  # stub P1.2
    line([0, 0.002, 0], JOIN),  # fan legs
    line([0, -0.002, 0], JOIN),
    line(JOIN, [0.05, 0, 0]),
    line([0.05, 0, 0], [0.09, 0, 0]),
    arc([0.09, 0, 0], [0.1, 0.01, 0], [0.09, 0.01, 0], 0.01),
    line([0.1, 0.01, 0], [0.1, 0.1, 0]),
    line([0.1, 0.1, 0], [0.1, 0.11, 0]),  # stub P2.1
    line([0.05, 0, 0], [0.05, -0.05, 0]),
    line([0.05, -0.05, 0], [0.05, -0.06, 0]),  # stub P3.1
]
STUBS = [
    stub("P1.1", "Harness-1/Plug-1", [-0.01, 0.002, 0], [0, 0.002, 0]),
    stub("P1.2", "Harness-1/Plug-1", [-0.01, -0.002, 0], [0, -0.002, 0]),
    stub("P2.1", "Plug-2", [0.1, 0.11, 0], [0.1, 0.1, 0]),
    stub("P3.1", "Plug-3", [0.05, -0.06, 0], [0.05, -0.05, 0]),
]
FAN = [{"connector": "Plug-1", "leg_radius": 0.008}]


def _ends(p):
    return tuple(p["points"][0]), tuple(p["points"][-1])


def _drawable_in_order(plan, anchors):
    """Every path starts on an anchor or on an end of an earlier path (route_path order)."""
    known = {tuple(round(v, 6) for v in a) for a in anchors}
    for p in plan["paths"]:
        a, b = (
            tuple(round(v, 6) for v in q) for q in (p["points"][0], p["points"][-1])
        )
        if a not in known:
            return False
        known.add(b)
    return True


@pytest.mark.parametrize("seed", [None, 1, 2, 3])
def test_plan_from_a_drawn_route_drops_stubs_and_fan_legs(seed):
    res = rp.plan_from_sketches(
        [sketch("3DSketch1", [dict(s) for s in SEGS], seed)], stubs=STUBS, fan_out=FAN
    )
    plan = res["plan"]
    assert res["problems"] == []
    assert res["dropped"] == {"stubs": 4, "fan_legs": 2}
    assert plan["fan_out"] == [
        {"connector": "Plug-1", "leg_radius": 0.008, "join": JOIN}
    ]
    assert am.validate_plan(plan) == []
    ends = {frozenset(_ends(p)) for p in plan["paths"]}
    assert ends == {
        frozenset({(0.02, 0.0, 0.0), (0.05, 0.0, 0.0)}),
        frozenset({(0.05, 0.0, 0.0), (0.1, 0.1, 0.0)}),
        frozenset({(0.05, 0.0, 0.0), (0.05, -0.05, 0.0)}),
    }
    corner = next(p for p in plan["paths"] if (0.1, 0.1, 0.0) in _ends(p))
    assert corner["bend_radii"] == [0.01]
    assert [0.1, 0.0, 0.0] in corner["points"]  # the fillet's tangent intersection
    assert all(len(p["bend_radii"]) == len(p["points"]) - 2 for p in plan["paths"])
    stub_ends = [s["stub_end_mm"] for s in STUBS]
    assert _drawable_in_order(plan, [[v / 1000 for v in q] for q in stub_ends] + [JOIN])
    # the filleted plan adds up to the drawn sketch less its stubs and fan legs
    drawn = sum(s["length_m"] for s in SEGS[4:8] + SEGS[9:10]) * 1000
    planned = sum(
        wl.filleted_length(
            [[v * 1000 for v in q] for q in p["points"]],
            [r * 1000 for r in p["bend_radii"]],
        )["length"]
        for p in plan["paths"]
    )
    assert planned == pytest.approx(drawn, abs=1e-3)


def test_without_stubs_every_segment_stays_and_ends_are_kept():
    res = rp.plan_from_sketches([sketch("3DSketch1", [dict(s) for s in SEGS])])
    assert res["dropped"] == {"stubs": 0, "fan_legs": 0}
    total = sum(
        wl.filleted_length(
            [[v * 1000 for v in q] for q in p["points"]],
            [r * 1000 for r in p["bend_radii"]],
        )["length"]
        for p in res["plan"]["paths"]
    )
    assert total == pytest.approx(sum(s["length_m"] for s in SEGS) * 1000, abs=1e-3)
    # the trunk's collinear stub P2 + leg become one straight leg: no corner at the stub end
    p2 = next(p for p in res["plan"]["paths"] if (0.1, 0.11, 0.0) in _ends(p))
    assert p2["bend_radii"] == [0.01]


def test_detached_stub_and_fan_problems():
    moved = [dict(STUBS[2], location_mm=[100, 115, 0])] + STUBS[:2] + STUBS[3:]
    res = rp.plan_from_sketches(
        [sketch("3DSketch1", [dict(s) for s in SEGS])],
        stubs=moved,
        fan_out=[{"connector": "Plug-9"}],
    )
    probs = {p.get("stub") or p.get("fan"): p["problem"] for p in res["problems"]}
    assert "not on the sketch" in probs["P2.1"]
    assert "0 leg(s)" in probs["Plug-9"]
    assert res["plan"]["fan_out"] == []
    # legs that end at different nodes stay paths
    segs = [dict(s) for s in SEGS]
    segs[3] = line([0, -0.002, 0], [0.02, -0.01, 0])  # leg 2 goes elsewhere
    res2 = rp.plan_from_sketches([sketch("3DSketch1", segs)], stubs=STUBS, fan_out=FAN)
    assert "different nodes" in res2["problems"][0]["problem"]
    assert res2["dropped"]["fan_legs"] == 0 and res2["plan"]["fan_out"] == []


def test_chain_to_polyline_matches_as_route():
    seq = [
        {"s": [0, 0, 0], "e": [0.09, 0, 0], "c": None, "r": 0.0},
        {"s": [0.09, 0, 0], "e": [0.1, 0.01, 0], "c": [0.09, 0.01, 0], "r": 0.01},
        {"s": [0.1, 0.01, 0], "e": [0.1, 0.05, 0], "c": None, "r": 0.0},
        {"s": [0.1, 0.05, 0], "e": [0.1, 0.05, 0.03], "c": None, "r": 0.0},
    ]
    pts, radii, probs = rp.chain_to_polyline(seq)
    assert probs == []
    assert [[round(v, 9) for v in q] for q in pts] == [
        [0, 0, 0],
        [0.1, 0, 0],
        [0.1, 0.05, 0],
        [0.1, 0.05, 0.03],
    ]
    assert radii == [0.01, 0.0]


def test_plan_from_route_points_one_path_per_sketch():
    res = rp.plan_from_route_points(
        [
            {
                "name": "3DSketch1",
                "route_points": [[0, 0, 0], [0.1, 0, 0], [0.1, 0.1, 0]],
                "route_bend_radii": [0.01],
            },
            {
                "name": "3DSketch2",
                "route_points": [[0, 0, 0], [0, 0.1, 0]],
                "route_bend_radii": [],
                "route_warning": "the segments do not form one connected chain",
            },
        ]
    )
    assert [p["name"] for p in res["plan"]["paths"]] == ["b1", "b2"]
    assert res["problems"][0]["sketch"] == "3DSketch2"


# Sketch-only harness: S1 connector A -> one 90 deg corner (r 10 mm) -> connector B; S2 branches
# off S1's first leg 40 mm from A (not at a vertex of S1) to connector C.
S1 = sketch(
    "Path1",
    [
        line([0, 0, 0], [0.09, 0, 0]),
        arc([0.09, 0, 0], [0.1, 0.01, 0], [0.09, 0.01, 0], 0.01),
        line([0.1, 0.01, 0], [0.1, 0.1, 0]),
    ],
)
S2 = sketch("Path2", [line([0.04, 0, 0], [0.04, -0.05, 0])])
L1 = 200.0 - 20.0 + 10.0 * math.pi / 2


def test_sketch_route_lengths_between_free_ends():
    plan = rp.plan_from_sketches([S1, S2])["plan"]
    res = rp.sketch_route_lengths(plan)
    by = {(w["from"], w["to"]): w["length_mm"] for w in res["wires"]}
    pts = {e["label"]: e["point_mm"] for e in res["ends"]}
    assert len(pts) == 3 and len(by) == 3
    lab = {tuple(round(v) for v in p): k for k, p in pts.items()}
    a, b, c = lab[(0, 0, 0)], lab[(100, 100, 0)], lab[(40, -50, 0)]

    def length(x, y):
        return by.get((x, y), by.get((y, x)))

    assert length(a, b) == pytest.approx(L1, abs=0.01)
    assert length(a, c) == pytest.approx(40.0 + 50.0, abs=0.01)
    assert length(c, b) == pytest.approx(50.0 + L1 - 40.0, abs=0.01)
    assert not res["problems"] and "junctions" not in res  # S1 split where S2 starts
    assert len(plan["paths"]) == 3
    # the same sketches kept as two paths (S2 starting partway along S1): the walk splits S1
    two = {
        "paths": [
            {
                "name": "S1",
                "points": [[0, 0, 0], [0.1, 0, 0], [0.1, 0.1, 0]],
                "bend_radii": [0.01],
            },
            {"name": "S2", "points": [[0.04, 0, 0], [0.04, -0.05, 0]]},
        ]
    }
    res2 = rp.sketch_route_lengths(two)
    assert sorted(w["length_mm"] for w in res2["wires"]) == pytest.approx(
        sorted([L1, 90.0, 50.0 + L1 - 40.0]), abs=0.01
    )
    assert res2["junctions"] == [{"path": "S1", "at_mm": 40.0, "branch": "S2"}]


def test_sketch_route_lengths_with_named_ends_and_wires():
    plan = rp.plan_from_sketches([S1, S2])["plan"]
    ends = {
        "A.1": [0, 0, 0],
        "B.1": [0.1, 0.1, 0],
        "C.1": [0.04, -0.05, 0],
        "D.1": [1, 1, 1],
    }
    wires = [
        {"name": "W1", "from": "A.1", "to": "C.1"},
        {"name": "W2", "from": "B.1", "to": "D.1"},
    ]
    res = rp.sketch_route_lengths(plan, ends, wires)
    assert [w["name"] for w in res["wires"]] == ["W1"]
    assert res["wires"][0]["length_mm"] == pytest.approx(90.0, abs=0.01)
    assert any(p.get("wire") == "W2" and "D.1" in p["problem"] for p in res["problems"])


# ---------------------------------------------------------------------------
# The adapter tool plan_from_route, the execution server faked
# ---------------------------------------------------------------------------
def _resp(payload):
    return {
        "status": "COMPLETED",
        "stateVersion": 1,
        "cadState": {
            "activeDocument": "Harness.SLDASM",
            "features": [json.dumps(payload)],
        },
    }


def test_measured_sketches_picks_the_route_component():
    pl = {
        "root": {"sketches": [{"name": "Top"}]},
        "components": [
            {
                "instances": ["Asm-1/Harness_1-1"],
                "sketches": [
                    {"name": "3DSketch1"},
                    {"name": "Off", "suppressed": True},
                ],
            },
            {"instances": ["Part-1", "Part-2"], "sketches": [{"name": "S"}]},
        ],
    }
    sk, err = rp.measured_sketches(pl, "Harness_1-1")
    assert err is None and [s["name"] for s in sk] == ["3DSketch1"]
    assert [s["name"] for s in rp.measured_sketches(pl, "")[0]] == ["Top"]
    assert "shares its file" in rp.measured_sketches(pl, "Part-2")[1]
    assert "no measured component" in rp.measured_sketches(pl, "Nope-1")[1]


def test_plan_from_route_tool_writes_the_plan(monkeypatch, tmp_path):
    import server

    calls = []

    def fake(tool, params):
        calls.append((tool, params))
        if tool == "measure_curves":
            assert params["include_geometry"] and params["per_segment"]
            return _resp(
                {
                    "root": {"sketches": []},
                    "components": [
                        {
                            "instances": ["Harness_1-1"],
                            "sketches": [sketch("3DSketch1", [dict(s) for s in SEGS])],
                        }
                    ],
                }
            )
        if tool == "routing_status":
            assert params["check_stubs"]
            return _resp({"route": {"wires": [], "stub_check": {"stubs": STUBS}}})
        raise AssertionError(tool)

    monkeypatch.setattr(server, "_call_raw", fake)
    out = tmp_path / "r.plan.json"
    text = server.plan_from_route(
        route="Harness_1-1", fan_out=json.dumps(FAN), plan_out=str(out)
    )
    res = json.loads(text.split("| plan_from_route | ", 1)[1])
    assert res["dropped"] == {"stubs": 4, "fan_legs": 2} and res["problems_count"] == 0
    assert res["fan_out"] == [{"connector": "Plug-1", "join": JOIN}]
    assert len(res["paths"]) == 3
    plan = json.loads(out.read_text(encoding="utf-8"))
    assert am.validate_plan(plan) == [] and plan["fan_out"][0]["join"] == JOIN
    assert [c[0] for c in calls] == ["measure_curves", "routing_status"]


def test_plan_from_route_tool_lengths_of_a_sketch_only_route(monkeypatch, tmp_path):
    import server

    monkeypatch.setattr(
        server,
        "_call_raw",
        lambda tool, params: _resp({"sketches": [S1, S2], "sweeps": []}),
    )
    text = server.plan_from_route(lengths=True, plan_out=str(tmp_path / "s.plan.json"))
    res = json.loads(text.split("| plan_from_route | ", 1)[1])
    assert len(res["lengths"]["wires"]) == 3 and len(res["lengths"]["ends"]) == 3
    assert min(res["lengths"]["wires"].values()) == pytest.approx(90.0, abs=0.01)


def test_branch_from_an_unsplit_trunk_line_gives_the_same_plan():
    segs = [dict(s) for s in SEGS]
    segs[4:6] = [
        line(JOIN, [0.09, 0, 0])
    ]  # the trunk leg not split where the branch starts
    a = rp.plan_from_sketches([sketch("3DSketch1", segs, 5)], stubs=STUBS, fan_out=FAN)
    b = rp.plan_from_sketches(
        [sketch("3DSketch1", [dict(s) for s in SEGS], 5)], stubs=STUBS, fan_out=FAN
    )
    assert a["split"] == 1 and b["split"] == 0 and a["problems"] == []
    ends_a = {frozenset(_ends(p)) for p in a["plan"]["paths"]}
    assert (
        ends_a == {frozenset(_ends(p)) for p in b["plan"]["paths"]} and len(ends_a) == 3
    )
