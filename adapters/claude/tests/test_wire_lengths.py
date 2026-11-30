"""wire_lengths: terminations from a table, predicted wire lengths, variant deltas (no SolidWorks)."""

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import corridor
import wire_lengths as wl


# ---------------------------------------------------------------------------
# Fillet length
# ---------------------------------------------------------------------------
def test_fillet_length_matches_closed_form_right_angle():
    pts = [[0, 0, 0], [100, 0, 0], [100, 100, 0]]
    r = 10.0
    fl = wl.filleted_length(pts, r)
    assert fl["fits"] and fl["corners"] == 1
    assert fl["polyline"] == pytest.approx(200.0)
    assert fl["length"] == pytest.approx(200.0 - 2 * r + r * math.pi / 2)
    # same as the sampled curve of the corridor planner
    _, sampled = corridor.filleted_samples(pts, r, 0.5)
    assert fl["length"] == pytest.approx(sampled, abs=1e-9)


def test_fillet_length_closed_form_any_angle_and_per_corner_radii():
    th = math.radians(60)
    pts = [
        [0, 0, 0],
        [50, 0, 0],
        [50 + 40 * math.cos(th), 40 * math.sin(th), 0],
        [50 + 40 * math.cos(th), 40 * math.sin(th), 30],
    ]
    radii = [6.0, 4.0]
    th2 = math.pi / 2  # second corner: in-plane leg -> +Z
    expect = (
        (50 + 40 + 30)
        - (2 * 6 * math.tan(th / 2) - 6 * th)
        - (2 * 4 * math.tan(th2 / 2) - 4 * th2)
    )
    fl = wl.filleted_length(pts, radii)
    assert fl["length"] == pytest.approx(expect)
    assert fl["fits"]


def test_fillet_length_problems():
    bad = wl.filleted_length([[0, 0, 0], [10, 0, 0], [10, 10, 0]], [1.0, 2.0])
    assert "bend radii" in bad["problem"] and bad["length"] == pytest.approx(20.0)
    tight = wl.filleted_length([[0, 0, 0], [5, 0, 0], [5, 5, 0]], 10.0)
    assert not tight["fits"] and "overlap" in tight["problem"]
    # a repeated point is not a corner
    dup = wl.filleted_length([[0, 0, 0], [10, 0, 0], [10, 0, 0], [20, 0, 0]], 5.0)
    assert dup["corners"] == 1 and dup["length"] == pytest.approx(20.0)


# ---------------------------------------------------------------------------
# Predicted wire lengths
# ---------------------------------------------------------------------------
def _stub(end, comp, loc, stub_end, direction):
    return {
        "end": end,
        "component": comp,
        "location_mm": loc,
        "stub_end_mm": stub_end,
        "direction": direction,
    }


STUBS = [
    _stub("P1.1", "Plug-1", [-10, 0, 0], [0, 0, 0], [1, 0, 0]),
    _stub("P2.1", "Plug-2", [200, 110, 0], [200, 100, 0], [0, -1, 0]),
    _stub("P3.1", "Plug-3", [100, 0, 15], [100, 0, 5], [0, 0, -1]),
]
WIRES = [
    {"name": "W1", "from": "P1.1", "to": "P2.1", "diameter_mm": 1.6},
    {"name": "W2", "from": "P1.1", "to": "P3.1", "diameter_mm": 1.6},
    {"name": "W9", "from": "X1.1", "to": "X2.1", "diameter_mm": 1.6},  # another stage
]


def _plan():
    # A: P1 stub end -> breakout node (100,0,0) straight; B: node -> P2 stub end with one corner;
    # C: node -> P3 stub end (5 mm up), straight.
    return {
        "paths": [
            {"name": "A", "points": [[0, 0, 0], [0.1, 0, 0]], "bend_radius": 0.01},
            {
                "name": "B",
                "points": [[0.1, 0, 0], [0.2, 0, 0], [0.2, 0.1, 0]],
                "bend_radius": 0.01,
            },
            {"name": "C", "points": [[0.1, 0, 0], [0.1, 0, 0.005]]},
        ]
    }


def test_two_path_wire_sums_filleted_paths_and_stubs():
    res = wl.predict_wire_lengths(_plan(), WIRES, stubs=STUBS)
    by = {w["name"]: w for w in res["wires"]}
    b_len = 200.0 - 20.0 + 10.0 * math.pi / 2
    w1 = by["W1"]
    assert sorted(w1["paths"]) == ["A", "B"]
    assert w1["path_mm"] == pytest.approx(100.0 + b_len, abs=1e-3)
    assert w1["stub_mm"] == [pytest.approx(10.0), pytest.approx(10.0)]
    assert w1["predicted_mm"] == pytest.approx(100.0 + b_len + 20.0, abs=0.01)
    assert by["W2"]["paths"] == ["A", "C"]
    assert by["W2"]["predicted_mm"] == pytest.approx(
        100.0 + 5.0 + 10.0 + 10.0, abs=0.01
    )
    assert res["outside"] == ["W9"]
    assert not res["problems"]
    no_stub = wl.predict_wire_lengths(
        _plan(), WIRES[:1], stubs=STUBS, include_stubs=False
    )
    assert no_stub["wires"][0]["predicted_mm"] == pytest.approx(100.0 + b_len, abs=0.01)


def test_predicted_total_with_terminations():
    terms = {"P1": {"allowance_mm": 7.5, "strip_mm": 3.0}, "P2.1": 2.0}
    res = wl.predict_wire_lengths(_plan(), WIRES, stubs=STUBS, terminations=terms)
    by = {w["name"]: w for w in res["wires"]}
    assert by["W1"]["predicted_total_mm"] == pytest.approx(
        by["W1"]["predicted_mm"] + 9.5
    )
    assert by["W2"]["predicted_total_mm"] is None  # P3 has no entry and no '*'


def test_fan_legs_smooth_and_straight():
    # Plug-4 fanned: pins 1 and 2, stub ends 4 mm apart, both exiting +X; join at (30, 2, 0).
    stubs = [
        _stub("P4.1", "Asm-1/Plug-4", [-5, 0, 0], [0, 0, 0], [1, 0, 0]),
        _stub("P4.2", "Asm-1/Plug-4", [-5, 4, 0], [0, 4, 0], [1, 0, 0]),
        _stub("P2.1", "Plug-2", [130, 2, 0], [120, 2, 0], [-1, 0, 0]),
    ]
    fan = [
        {
            "connector": "Asm-1/Plug-4",
            "pins": ["1", "2"],
            "join_mm": [30, 2, 0],
            "legs": [
                {"k": 0, "straight_out_mm": 3.0, "radius_mm": 8.0, "bend_deg": 4.3},
                {"k": 1, "straight_out_mm": 3.0, "radius_mm": 8.0, "bend_deg": 4.3},
            ],
        }
    ]
    legs, problems = wl.fan_leg_lengths_mm(fan, stubs)
    assert not problems
    expect = wl.filleted_length([[0, 0, 0], [3, 0, 0], [30, 2, 0]], 8.0)["length"]
    assert legs["P4.1"]["length_mm"] == pytest.approx(expect)
    assert legs["P4.2"]["length_mm"] == pytest.approx(expect)  # mirror image
    straight, _ = wl.fan_leg_lengths_mm(
        [{"connector": "Plug-4", "pins": ["1"], "join_mm": [30, 2, 0]}], stubs
    )
    assert straight["P4.1"]["length_mm"] == pytest.approx(math.hypot(30, 2))
    conv, _ = wl.fan_leg_lengths_mm(
        [
            {
                "connector": "Plug-4",
                "pins": ["1"],
                "join_mm": [30, 2, 0],
                "legs": [
                    {
                        "k": 0,
                        "length_mm": 31.0,
                        "radius_mm": 8.0,
                        "bend_deg": 20.0,
                        "bends": 2,
                    }
                ],
            }
        ],
        stubs,
    )
    assert conv["P4.1"]["estimated"]
    assert conv["P4.1"]["length_mm"] == pytest.approx(
        31.0 - 2 * wl.fillet_saving(8.0, math.radians(20))
    )

    plan = {
        "fan_out": [{"connector": "Plug-4"}],
        "paths": [{"name": "trunk", "points": [[0.03, 0.002, 0], [0.12, 0.002, 0]]}],
    }
    wires = [{"name": "W1", "from": "P4.1", "to": "P2.1"}]
    res = wl.predict_wire_lengths(plan, wires, fan_out=fan, stubs=stubs)
    w = res["wires"][0]
    assert w["fan_mm"] == [pytest.approx(expect, abs=1e-3), 0.0]
    assert w["predicted_mm"] == pytest.approx(expect + 90.0 + 5.0 + 10.0, abs=0.01)
    missing = wl.predict_wire_lengths(plan, wires, stubs=stubs)
    assert missing["wires"] == [] and any(
        p.get("fan") == "*" for p in missing["problems"]
    )


# ---------------------------------------------------------------------------
# Terminations from a table
# ---------------------------------------------------------------------------
TABLE_CSV = """# termination allowances
Housing,Terminal,Allowance_mm,Strip_mm,Strip_tolerance_mm,Status
HSG-A100,T-1,7.6,3.0,0.5,verified
HSG-B200,T-2,16.1,4.4,0.5,estimate
HSG-B2,T-3,9.0,3.5,,
HSG-C300,T-4,,4.0,0.5,not measured
"""


@pytest.fixture
def table(tmp_path):
    p = tmp_path / "terms.csv"
    p.write_text(TABLE_CSV, encoding="utf-8")
    return wl.load_terminations_table(p)


def test_load_table_keeps_extra_columns(table):
    assert set(table) == {"HSG-A100", "HSG-B200", "HSG-B2", "HSG-C300"}
    a = table["HSG-A100"]
    assert a["allowance_mm"] == 7.6 and a["strip_mm"] == 3.0
    assert (
        a["terminal"] == "T-1"
        and a["strip_tolerance_mm"] == 0.5
        and a["status"] == "verified"
    )
    assert a["housing"] == "HSG-A100"
    assert table["HSG-C300"]["allowance_mm"] is None
    assert "strip_tolerance_mm" not in table["HSG-B2"]  # empty cell left out


def test_load_table_custom_columns(tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("Part_Number,Len\nX-1,5\n", encoding="utf-8")
    t = wl.load_terminations_table(p, allowance_column="Len")
    assert t == {"X-1": {"allowance_mm": 5.0, "strip_mm": None, "part_number": "X-1"}}
    with pytest.raises(ValueError, match="allowance"):
        wl.load_terminations_table(p)  # no default allowance column


def test_build_terminations_auto_mapping_and_misses(table):
    connectors = [
        {"reference": "P1", "component": "Asm-1/HSG-A100-1"},  # instance name
        {
            "reference": "P2",
            "component": "Plug-2",
            "file": "C:/cad/HSG-B200_rev2.SLDPRT",
        },  # file
        {"reference": "P3", "component": "Other-1"},  # no row
        {"reference": "P4", "component": "HSG-C300-1"},  # row without allowance
        {
            "reference": "P5",
            "component": "X-1",
            "part_number": "hsg b2",
        },  # part number, exact
        {"component": "Loose-1"},  # no reference
    ]
    res = wl.build_terminations(table, "auto", connectors, default=1.0)
    t = res["terminations"]
    assert t["P1"]["allowance_mm"] == 7.6 and t["P1"]["table_key"] == "HSG-A100"
    assert t["P2"]["allowance_mm"] == 16.1  # longest key wins over HSG-B2
    assert res["matched"]["P2"]["how"].startswith("file")
    assert t["P5"]["allowance_mm"] == 9.0 and res["matched"]["P5"]["how"].startswith(
        "part_number"
    )
    assert t["*"] == 1.0
    reasons = {u["ref"]: u["reason"] for u in res["unmatched"]}
    assert set(reasons) == {"P3", "P4", "Loose-1"}
    assert "no table row" in reasons["P3"] and "no allowance" in reasons["P4"]
    assert termination_round_trip(t)


def termination_round_trip(t: dict) -> bool:
    return (
        wl.termination_for(t, "P1.3")["table_key"] == "HSG-A100"
        and wl.termination_for(t, "P9.1") == 1.0
    )


def test_build_terminations_explicit_mapping(table):
    res = wl.build_terminations(
        table,
        {"P1": "HSG-B200", "P2.4": "HSG-A100", "P3": "NOPE", "P4": "auto"},
        [{"reference": "P4", "component": "HSG-A100-2"}],
        default="HSG-B2",
    )
    t = res["terminations"]
    assert t["P1"]["allowance_mm"] == 16.1 and t["P2.4"]["allowance_mm"] == 7.6
    assert t["P4"]["table_key"] == "HSG-A100" and t["*"]["table_key"] == "HSG-B2"
    assert [u["ref"] for u in res["unmatched"]] == ["P3"]
    with pytest.raises(ValueError):
        wl.build_terminations(table, "manual")


def test_match_housing_ambiguous():
    key, _how, amb = wl.match_housing({"component": "AB12-1"}, ["AB-12", "ab12"])
    assert key is None and sorted(amb) == ["AB-12", "ab12"]


# ---------------------------------------------------------------------------
# Variant deltas
# ---------------------------------------------------------------------------
def test_variant_deltas():
    left = {
        "wires": [
            {"name": "W1", "predicted_mm": 500.0},
            {"name": "W2", "predicted_mm": 300.0},
            {"name": "W3", "predicted_mm": 100.0},
        ]
    }
    right = [
        {"name": "W1", "cut_length_mm": 503.5},
        {"name": "W2", "cut_length_mm": 300.4},
    ]
    mid = {"W1": 501.0, "W2": 299.8}
    res = wl.variant_deltas(
        {"left": left, "right": right, "mid": mid}, tolerance_mm=1.0
    )
    rows = {r["name"]: r for r in res["wires"]}
    assert rows["W1"]["delta_mm"] == pytest.approx(3.5)
    assert rows["W1"]["shortest"] == "left" and rows["W1"]["longest"] == "right"
    assert rows["W2"]["delta_mm"] == pytest.approx(0.6)
    assert rows["W3"]["delta_mm"] is None and rows["W3"]["missing_in"] == [
        "right",
        "mid",
    ]
    assert res["out_of_tolerance"] == ["W1"]
    assert res["max_delta_mm"] == pytest.approx(3.5)
    assert [r["name"] for r in res["wires"]] == ["W1", "W2", "W3"]
