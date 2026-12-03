"""Offline tests: feature-tree diff behind compare_parts(detail='features')."""

import json
import sys
from pathlib import Path

_ADAPTER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ADAPTER_DIR))
import feature_diff as fd
import server


def _recipe(features, equations=None):
    return {
        "feature_count": len(features),
        "features": features,
        "equations": equations or [],
    }


A = _recipe(
    [
        {
            "name": "Sketch1",
            "type": "ProfileFeature",
            "dimensions": [{"name": "D1@Sketch1", "value_si": 0.02}],
            "sketch": {"counts": {"lines": 4}},
        },
        {
            "name": "Boss-Extrude1",
            "type": "Extrusion",
            "dimensions": [{"name": "D1@Boss-Extrude1", "value_si": 0.005}],
            "extrude": {"end": "blind", "depth": 0.005},
        },
        {
            "name": "Fillet1",
            "type": "Fillet",
            "dimensions": [{"name": "D1@Fillet1", "value_si": 0.001}],
        },
        {"name": "Cut-Extrude1", "type": "ICE"},
        {"name": "Chamfer1", "type": "Chamfer"},
    ],
    [{"equation": '"D1@Sketch1" = 20', "value": 20}],
)


def test_identical_trees():
    d = fd.diff_features(A, json.loads(json.dumps(A)))
    text = fd.format_feature_diff(d)
    assert "IDENTICAL" in text
    assert d["feature_count"] == {"a": 5, "b": 5}


def test_all_difference_kinds():
    b = json.loads(json.dumps(A))
    feats = b["features"]
    feats[0]["dimensions"][0]["value_si"] = 0.025  # dimension changed
    feats[1]["extrude"] = {"end": "through_all"}  # definition changed
    feats[2]["suppressed"] = True  # suppression changed
    del feats[4]  # Chamfer1 removed
    feats.append(
        {
            "name": "Hole1",
            "type": "HoleWzd",  # added, its dims not listed
            "dimensions": [{"name": "D1@Hole1", "value_si": 0.003}],
        }
    )
    feats[3]["type"] = "Cut"  # type changed
    feats[0]["dimensions"].append(
        {"name": "D2@Sketch1", "value_si": 0.01}
    )  # dimension added
    feats[3], feats[2] = feats[2], feats[3]  # reordered
    b["equations"] = [{"equation": '"D1@Sketch1" = 25', "value": 25}]
    d = fd.diff_features(A, b)
    assert [x["name"] for x in d["added"]] == ["Hole1"]
    assert [x["name"] for x in d["removed"]] == ["Chamfer1"]
    assert d["suppression_changed"] == [{"name": "Fillet1", "a": False, "b": True}]
    assert d["type_changed"] == [{"name": "Cut-Extrude1", "a": "ICE", "b": "Cut"}]
    assert d["definition_changed"][0]["name"] == "Boss-Extrude1"
    assert d["definition_changed"][0]["keys"] == ["extrude"]
    assert len(d["reordered"]) == 1 and d["reordered"][0] in ("Fillet1", "Cut-Extrude1")
    ch = d["dimensions_changed"]
    assert (
        len(ch) == 1
        and ch[0]["name"] == "D1@Sketch1"
        and ch[0]["a"] == 0.02
        and ch[0]["b"] == 0.025
    )
    assert abs(ch[0]["delta"] - 0.005) < 1e-12
    assert d["dimensions_added"] == [
        {"name": "D2@Sketch1", "feature": "Sketch1", "b": 0.01}
    ]
    assert d["dimensions_removed"] == []
    assert d["equations_added"] == ['"D1@Sketch1" = 25']
    assert d["equations_removed"] == ['"D1@Sketch1" = 20']
    text = fd.format_feature_diff(d)
    assert text.startswith("features: A=5 B=5 added=1 removed=1")
    assert "dimensions_changed:" in text and "IDENTICAL" not in text


def test_dimension_matched_across_document_names():
    # Two versions are two files: feature dimensions carry the document name.
    a = _recipe(
        [
            {
                "name": "Boss-Extrude1",
                "type": "Extrusion",
                "dimensions": [
                    {"name": "D1@Boss-Extrude1@Plug.Part", "value_si": 0.005}
                ],
            },
            {
                "name": "Sketch1",
                "type": "ProfileFeature",
                "dimensions": [{"name": "D1@Sketch1", "value_si": 0.02}],
            },
        ]
    )
    b = json.loads(json.dumps(a))
    b["features"][0]["dimensions"][0] = {
        "name": "D1@Boss-Extrude1@Plug copy.Part",
        "value_si": 0.006,
    }
    d = fd.diff_features(a, b)
    assert d["dimensions_added"] == [] and d["dimensions_removed"] == []
    ch = d["dimensions_changed"]
    assert len(ch) == 1 and ch[0]["name"] == "D1@Boss-Extrude1"
    assert ch[0]["a"] == 0.005 and ch[0]["b"] == 0.006
    assert fd._dim_key("D1@Sketch1") == "D1@Sketch1"
    assert fd._dim_key("D1@Boss-Extrude1@Top.Assembly") == "D1@Boss-Extrude1"


def test_cap_in_text():
    a = _recipe([])
    b = _recipe([{"name": f"F{i}", "type": "X"} for i in range(40)])
    text = fd.format_feature_diff(fd.diff_features(a, b), cap=30)
    assert "(+10 more)" in text


def test_compare_parts_features_detail(monkeypatch):
    recipes = {"A": A, "B": json.loads(json.dumps(A))}
    recipes["B"]["features"][2]["suppressed"] = True
    active = {"doc": None}

    def resp(items):
        return {
            "status": "COMPLETED",
            "stateVersion": 1,
            "cadState": {"features": items},
        }

    def fake_raw(tool, params, *a, **k):
        if tool == "activate_document":
            active["doc"] = params["title"]
            return resp([])
        at = params["analysis_type"]
        if at == "geometry":
            return resp(["bodies=1", "faces=10", "edges=24", "vertices=16"])
        if at == "mass_properties":
            return resp(["volume=1E-06", "surface_area=6E-04", "cx=0", "cy=0", "cz=0"])
        if at == "features":
            return resp([json.dumps(recipes[active["doc"]])])
        raise AssertionError(at)

    monkeypatch.setattr(server, "_call_raw", fake_raw)
    out = server.compare_parts(doc_a="A", doc_b="B", detail="features")
    assert "verified_criteria=PASS" in out
    assert "suppression_changed=1" in out
    assert '"name":"Fillet1"' in out
