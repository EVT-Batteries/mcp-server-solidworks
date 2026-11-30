"""Offline tests for bundle_lengths: drawn harness bundle lengths from a routed route."""

import csv
import os
import sys

import pytest

_ADAPTER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ADAPTER_DIR)
import bundle_lengths as bl


def _payload(wires, segments):
    """routing_status(route=...) payload: wires (name, from, to, segment ids), segments {id: mm}."""
    seg = {i: float(mm) for i, mm in segments.items()}
    out = []
    for name, fr, to, ids in wires:
        out.append(
            {
                "name": name,
                "from": fr,
                "to": to,
                "cut_length_mm": round(sum(seg[i] for i in ids), 2),
                "segments": list(ids),
            }
        )
    return {
        "route": {
            "component": "Harness_1-Top-1",
            "wires": out,
            "segments": [{"id": i, "length_mm": mm} for i, mm in seg.items()],
        }
    }


def _y_payload(a_legs=(10, 10, 10), b_legs=(8, 8)):
    """Y harness: Plug-A (W1..W3) trunk 100 -> Plug-B branch 50 (W1, W2), Plug-C branch 70 (W3).

    Each wire has its own stub + fan leg at each connector (one connection point per cavity)."""
    segments = {
        1: a_legs[0],
        2: a_legs[1],
        3: a_legs[2],
        4: 100,  # trunk {W1, W2, W3}
        5: 50,  # branch to B {W1, W2}
        6: b_legs[0],
        7: b_legs[1],
        8: 70,  # branch to C, W3 alone
        9: 5,  # W3 leg at C
    }
    wires = [
        ("W1", "A.1", "B.1", [1, 4, 5, 6]),
        ("W2", "A.2", "B.2", [2, 4, 5, 7]),
        ("W3", "A.3", "C.1", [3, 4, 8, 9]),
    ]
    return _payload(wires, segments)


Y_BUNDLES = {"B1": ["W1", "W2", "W3"], "B2": ["W1", "W2"], "B3": ["W3"]}


def _by_name(items):
    return {x["name"]: x for x in items}


def test_y_harness_exact():
    res = bl.solve_bundle_lengths(_y_payload(), Y_BUNDLES)
    b = _by_name(res["bundles"])
    assert b["B1"]["length_mm"] == pytest.approx(110.0)
    assert b["B2"]["length_mm"] == pytest.approx(58.0)
    assert b["B3"]["length_mm"] == pytest.approx(75.0)
    assert {x["source"] for x in res["bundles"]} == {"end_leg"}
    assert b["B1"]["end_legs_mm"] == {"A": 10.0}
    assert res["max_residual_mm"] == pytest.approx(0.0)
    assert res["unknowns"] == 3 and res["rank"] == 2 and res["lsq_unknowns"] == 0
    assert "note" in res
    for w in res["wires"]:
        assert w["sum_of_bundles_mm"] == pytest.approx(w["routed_mm"])
    assert not res["warnings"]


def test_y_harness_leg_spread_reported():
    res = bl.solve_bundle_lengths(_y_payload(a_legs=(9, 11, 10)), Y_BUNDLES)
    b = _by_name(res["bundles"])
    assert b["B1"]["length_mm"] == pytest.approx(110.0)  # mean leg 10
    w = _by_name(res["wires"])
    assert w["W1"]["residual_mm"] == pytest.approx(1.0)
    assert w["W2"]["residual_mm"] == pytest.approx(-1.0)
    assert res["max_residual_mm"] == pytest.approx(1.0)


def test_exact_set_middle_bundle():
    """A drawn middle bundle whose wire set equals a route segment group: exact_set."""
    segments = {1: 10, 2: 10, 3: 40, 4: 60, 5: 5, 6: 5, 7: 30, 8: 7}
    wires = [
        ("W1", "A.1", "B.1", [1, 3, 4, 5]),
        ("W2", "A.2", "B.2", [2, 3, 4, 6]),
        ("W3", "D.1", "B.3", [7, 4, 8]),
    ]
    bundles = {"BA": ["W1", "W2"], "BM": ["W1", "W2", "W3"], "BD": ["W3"]}
    res = bl.solve_bundle_lengths(_payload(wires, segments), bundles)
    b = _by_name(res["bundles"])
    assert b["BM"]["source"] == "end_leg"  # wires of B = {W1, W2, W3}
    assert b["BA"]["source"] == "end_leg"
    assert b["BA"]["length_mm"] == pytest.approx(50.0)
    assert b["BM"]["length_mm"] == pytest.approx(60 + (5 + 5 + 7) / 3, abs=0.01)
    assert b["BD"]["length_mm"] == pytest.approx(30.0)


def _star_no_segments(lengths):
    """Three connectors on one hub, no segment data: only the wire lengths are known."""
    wires = []
    for name, fr, to, mm in lengths:
        wires.append({"name": name, "from": fr, "to": to, "cut_length_mm": mm})
    return {"route": {"wires": wires, "segments": []}}


STAR_BUNDLES = {
    "bA": ["W1", "W2", "W4", "W5"],
    "bB": ["W1", "W3", "W4"],
    "bC": ["W2", "W3", "W5"],
}


def test_over_determined_with_noise():
    # true lengths bA 100, bB 50, bC 70
    payload = _star_no_segments(
        [
            ("W1", "A.1", "B.1", 151.0),
            ("W2", "A.2", "C.1", 171.0),
            ("W3", "B.2", "C.2", 120.0),
            ("W4", "A.3", "B.3", 149.0),
            ("W5", "A.4", "C.3", 169.0),
        ]
    )
    res = bl.solve_bundle_lengths(payload, STAR_BUNDLES, prior_weight=0.0)
    b = _by_name(res["bundles"])
    assert b["bA"]["length_mm"] == pytest.approx(100.0, abs=0.05)
    assert b["bB"]["length_mm"] == pytest.approx(50.0, abs=0.05)
    assert b["bC"]["length_mm"] == pytest.approx(70.0, abs=0.05)
    assert all(x["source"] == "lsq" for x in res["bundles"])
    assert res["rank"] == 3 and res["unknowns"] == 3 and res["lsq_unknowns"] == 3
    assert res["max_residual_mm"] == pytest.approx(1.0, abs=0.05)
    w = _by_name(res["wires"])
    assert w["W1"]["residual_mm"] == pytest.approx(-1.0, abs=0.05)
    assert any("no segment data" in m for m in res["warnings"])


def test_under_determined_with_prior():
    """Three drawn bundles in series carry the same wires: only their sum is fixed."""
    segments = {1: 10, 2: 10, 3: 200, 4: 5, 5: 5}
    wires = [("W1", "A.1", "D.1", [1, 3, 4]), ("W2", "A.2", "D.2", [2, 3, 5])]
    bundles = {"B1": ["W1", "W2"], "B2": ["W1", "W2"], "B3": ["W1", "W2"]}
    res = bl.solve_bundle_lengths(_payload(wires, segments), bundles, prior_weight=0.05)
    b = _by_name(res["bundles"])
    assert all(x["source"] == "lsq" for x in res["bundles"])
    for name in ("B1", "B2", "B3"):
        assert b[name]["length_mm"] == pytest.approx(215.0 / 3, abs=0.05)
        assert b[name]["undetermined"] is True
    assert res["rank"] == 1 and res["unknowns"] == 3
    assert res["max_residual_mm"] == pytest.approx(0.0, abs=0.05)
    assert any("carry the same wires" in m for m in res["warnings"])
    assert any("under-determined" in m for m in res["warnings"])


def test_route_not_matching_drawn_tree():
    """Drawn trunk {W1..W3}, but W3 runs alone from A to C: the trunk has no route group."""
    segments = {1: 10, 2: 10, 3: 10, 4: 80, 5: 90, 6: 8, 7: 8, 8: 5}
    wires = [
        ("W1", "A.1", "B.1", [1, 4, 6]),
        ("W2", "A.2", "B.2", [2, 4, 7]),
        ("W3", "A.3", "C.1", [3, 5, 8]),
    ]
    res = bl.solve_bundle_lengths(_payload(wires, segments), Y_BUNDLES)
    b = _by_name(res["bundles"])
    assert b["B2"]["source"] == "end_leg" and b["B2"]["length_mm"] == pytest.approx(
        88.0
    )
    assert b["B3"]["length_mm"] == pytest.approx(105.0)  # W3's whole run
    assert b["B1"]["source"] == "lsq"
    # W1, W2 want 10 mm of trunk, W3 wants 0: least squares takes the mean
    assert b["B1"]["length_mm"] == pytest.approx(20.0 / 3, abs=0.05)
    assert res["max_residual_mm"] == pytest.approx(20.0 / 3, abs=0.05)


def test_refit_exact_keeps_consistent_values():
    res = bl.solve_bundle_lengths(
        _y_payload(a_legs=(9, 11, 10)), Y_BUNDLES, refit_exact=True
    )
    b = _by_name(res["bundles"])
    assert all(x["source"] == "lsq" for x in res["bundles"])
    assert b["B1"]["segment_estimate_mm"] == pytest.approx(110.0)
    assert b["B1"]["length_mm"] == pytest.approx(110.0, abs=0.1)
    assert b["B3"]["length_mm"] == pytest.approx(75.0, abs=0.1)
    assert res["max_residual_mm"] == pytest.approx(1.0, abs=0.1)


def test_negative_and_short_length_warnings():
    payload = _star_no_segments(
        [
            ("W1", "A.1", "B.1", 100.0),
            ("W2", "A.2", "C.1", 100.0),
            ("W3", "B.2", "C.2", 300.0),
        ]
    )
    bundles = {"bA": ["W1", "W2"], "bB": ["W1", "W3"], "bC": ["W2", "W3"]}
    res = bl.solve_bundle_lengths(payload, bundles, prior_weight=0.0)
    b = _by_name(res["bundles"])
    assert b["bA"]["length_mm"] == pytest.approx(-50.0, abs=0.01)
    assert any("bA has a negative length" in m for m in res["warnings"])

    res2 = bl.solve_bundle_lengths(
        _star_no_segments(
            [
                ("W1", "A.1", "B.1", 102.0),
                ("W2", "A.2", "C.1", 102.0),
                ("W3", "B.2", "C.2", 200.0),
            ]
        ),
        bundles,
        prior_weight=0.0,
        min_mm=3.0,
    )
    assert any("bA is shorter than 3 mm" in m for m in res2["warnings"])


def test_terminations_added():
    terms = {"*": 5, "A": 7, "A.1": {"allowance_mm": 9, "strip_mm": 4}}
    res = bl.solve_bundle_lengths(_y_payload(), Y_BUNDLES, terminations=terms)
    w = _by_name(res["wires"])
    assert w["W1"]["allowance_from_mm"] == 9.0 and w["W1"]["allowance_to_mm"] == 5.0
    assert w["W1"]["total_cut_length_mm"] == pytest.approx(168.0 + 14.0)
    assert w["W2"]["total_cut_length_mm"] == pytest.approx(168.0 + 12.0)
    b = _by_name(res["bundles"])
    assert b["B1"]["length_mm"] == pytest.approx(110.0)  # bundles stay route lengths
    assert res["max_residual_mm"] == pytest.approx(0.0)

    tot = bl.solve_bundle_lengths(
        _y_payload(), Y_BUNDLES, terminations=terms, fit_total=True
    )
    bt = _by_name(tot["bundles"])
    assert bt["B1"]["length_mm"] == pytest.approx(110.0 + (9 + 7 + 7) / 3, abs=0.01)
    assert bt["B2"]["length_mm"] == pytest.approx(58.0 + 5.0)
    assert bt["B3"]["length_mm"] == pytest.approx(75.0 + 5.0)
    wt = _by_name(tot["wires"])
    assert wt["W3"]["target_mm"] == pytest.approx(185.0 + 12.0)
    assert wt["W3"]["residual_mm"] == pytest.approx(23 / 3 - 7, abs=0.01)  # A spread


def test_terminations_missing():
    res = bl.solve_bundle_lengths(_y_payload(), Y_BUNDLES, terminations='{"A": 7}')
    assert res["terminations_missing"] == ["W1", "W2", "W3"]


def test_membership_warnings_and_unrouted():
    payload = _y_payload()
    payload["route"]["wires"].append(
        {"name": "W9", "from": "A.9", "to": "C.9", "errors": ["not_routed"]}
    )
    payload["route"]["wires"].append(
        {
            "name": "W4",
            "from": "B.4",
            "to": "C.4",
            "cut_length_mm": 120.0,
            "segments": [],
        }
    )
    bundles = dict(Y_BUNDLES, B4=["W7"], B5=[])
    res = bl.solve_bundle_lengths(payload, bundles)
    text = " | ".join(res["warnings"])
    assert "unrouted wires left out: W9" in text
    assert "wires in no bundle: W4" in text
    assert "B4 lists wires not in the route: W7" in text
    assert "bundles with no routed wire (length not set): B4, B5" in text
    b = _by_name(res["bundles"])
    assert b["B4"]["source"] == "no_wire" and b["B4"]["length_mm"] is None
    assert res["path_check"].startswith("not checked")


def test_exclude_wires():
    payload = _y_payload()
    payload["route"]["wires"][0]["cut_length_mm"] = 500.0  # a wrongly attached wire
    res = bl.solve_bundle_lengths(payload, Y_BUNDLES, exclude_wires=["W1"])
    w = _by_name(res["wires"])
    assert w["W1"]["excluded"] is True
    assert res["max_residual_mm"] == pytest.approx(0.0)


def test_path_check_with_ends():
    bundles = {
        "B1": {"wires": ["W1", "W2", "W3"], "ends": ["A", "N1"]},
        "B2": {"wires": ["W1", "W2"], "ends": ["N1", "B"]},
        "B3": {"wires": ["W3"], "ends": ["N1", "C"]},
    }
    res = bl.solve_bundle_lengths(_y_payload(), bundles)
    assert res["path_check"] == "3 wires checked"
    assert not res["warnings"]

    bad = {
        "B1": {"wires": ["W1", "W2", "W3"], "ends": ["A", "N1"]},
        "B2": {"wires": ["W1", "W2"], "ends": ["N2", "B"]},
        "B3": {"wires": ["W3"], "ends": ["N1", "B"]},
    }
    res2 = bl.solve_bundle_lengths(_y_payload(), bad)
    text = " | ".join(res2["warnings"])
    assert "wire W1: bundles are not connected" in text
    assert "wire W3: path ends at ['A', 'B'], not at connector(s) ['C']" not in text
    assert "wire W3" not in text  # C is no node of the drawn tree: endpoints unchecked


def test_route_bundle_lengths_calls_routing_status(tmp_path):
    calls = []

    def call(tool, params):
        calls.append((tool, params))
        return _y_payload()

    out = tmp_path / "bundles.csv"
    res = bl.route_bundle_lengths(
        call, "Harness_1-Top-1", Y_BUNDLES, terminations={"*": 5}, csv_path=str(out),
        csv_note="test",
    )  # fmt: skip
    assert calls[0][0] == "routing_status"
    assert calls[0][1]["route"] == "Harness_1-Top-1"
    assert '"allowance_mm": 5.0' in calls[0][1]["terminations"]
    assert res["csv"]["rows"] == 6
    lines = out.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "# test"
    rows = list(csv.DictReader(lines[1:]))
    assert rows[0]["Kind"] == "bundle" and rows[0]["Length_mm"] == "110.0"
    assert rows[3]["Kind"] == "wire" and rows[3]["Residual_mm"] == "0.0"


def test_route_payload_unwrapped_and_rank_helper():
    route = _y_payload()["route"]
    res = bl.solve_bundle_lengths(route, Y_BUNDLES)
    assert res["route"] == "Harness_1-Top-1"
    assert bl.matrix_rank([[1, 1, 0], [1, 1, 0], [1, 0, 1]]) == 2
    with pytest.raises(ValueError):
        bl.route_bundle_lengths(lambda t, p: {}, " ", Y_BUNDLES)


def test_auto_refit_when_route_has_an_unmatched_segment():
    """A Y drawn at one breakout while the 3D route has two joins: a short leg carries W2
    alone (segment 11). Fixed end-leg bundles would leave ~26 mm on W2; the system is fully
    determined, so auto re-solves every bundle and the residuals vanish."""
    segs = {
        1: 15.14,
        2: 15.14,
        3: 5,
        4: 5,
        5: 15.14,
        6: 15.14,
        7: 52.17,
        8: 38.03,
        9: 41.24,
        10: 52.93,
        11: 25.95,
        13: 96.64,
        15: 89.56,
        16: 550.47,
        17: 747.13,
        99: 484.66,
    }
    payload = _payload(
        [
            ("W1", "P1.2", "P3.1", [2, 7, 8, 9, 10, 13, 3]),
            ("W2", "P2.1", "P1.1", [5, 17, 99, 16, 11, 10, 9, 8, 7, 1]),
            ("W3", "P2.2", "P3.2", [6, 17, 99, 16, 15, 4]),
        ],
        segs,
    )
    bundles = {"B1": ["W2", "W3"], "B2": ["W1", "W2"], "B3": ["W1", "W3"]}
    fixed = bl.solve_bundle_lengths(payload, bundles, refit_exact=False)
    assert fixed["refit"] == "none" and fixed["max_residual_mm"] > 20
    res = bl.solve_bundle_lengths(payload, bundles)
    assert res["refit"].startswith("auto")
    assert res["max_residual_mm"] < 0.1
    w = {x["name"]: x["routed_mm"] for x in res["wires"]}
    b1 = (w["W2"] + w["W3"] - w["W1"]) / 2
    got = _by_name(res["bundles"])
    assert got["B1"]["length_mm"] == pytest.approx(b1, abs=0.1)
    assert got["B2"]["length_mm"] == pytest.approx(w["W2"] - b1, abs=0.1)
    assert got["B3"]["length_mm"] == pytest.approx(w["W3"] - b1, abs=0.1)
