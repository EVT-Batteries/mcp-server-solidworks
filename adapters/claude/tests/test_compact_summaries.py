"""Adapter-side compact summaries: check_rebuild(compact=True) and measure_curves(compact=True)."""
import json
import os
import sys

_ADAPTER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ADAPTER_DIR)
import server  # noqa: E402


def _fake(monkeypatch, tool_name: str, payload: dict, seen: list) -> None:
    def call_raw(tool, params):
        assert tool == tool_name
        seen.append(params)
        return {"status": "COMPLETED", "stateVersion": 3,
                "cadState": {"stateVersion": 3, "activeDocument": "Top.SLDASM",
                             "features": [json.dumps(payload)]}}
    monkeypatch.setattr(server, "_call_raw", call_raw)


def _find_payload(text: str, key: str) -> dict:
    """The tool's JSON payload inside the mapped response text."""
    i = text.find('{"')
    while i >= 0:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[i:])
            if isinstance(obj, dict) and key in obj:
                return obj
        except ValueError:
            pass
        i = text.find('{"', i + 1)
    raise AssertionError(f"no payload with {key!r} in: {text[:300]}")


REBUILD = {
    "document": "Top.SLDASM", "documents_checked": 3, "errors": 2, "warnings": 1, "clean": False,
    "problems": [
        {"document": "Sub.SLDASM", "path": "C:/x/Sub.SLDASM", "first_instance": "Sub-1",
         "items": [
             {"severity": "error", "feature": "Coincident3", "type": "MateCoincident", "code": 46,
              "meaning": "mate entity missing", "mate_components": ["Sub-1/Plug-1", None]},
             {"severity": "error", "feature": "Coincident4", "type": "MateCoincident", "code": 46,
              "meaning": "mate entity missing", "mate_components": ["Sub-1/Plug-2", "Sub-1/Bracket-1"]},
             {"severity": "warning", "feature": "Route1", "type": "FabricatedRoute", "code": 1,
              "meaning": "unknown", "hint": "a route hint",
              "sub_features": [{"feature": "3DSketch1"}, {"feature": "3DSketch2"}]},
         ]},
    ],
    "components_not_loaded": {"file missing": 1, "lightweight": 40},
    "components_not_loaded_list": [{"component": "Gone-1", "path": "C:/x/Gone.SLDPRT",
                                    "reason": "file missing"}],
    "rebuild": "out-of-date features only",
}


def test_check_rebuild_compact(monkeypatch):
    seen: list = []
    _fake(monkeypatch, "check_rebuild", REBUILD, seen)
    pl = _find_payload(server.check_rebuild(compact=True), "problems")
    assert "compact" not in seen[0]                     # adapter-side only
    doc = pl["problems"][0]
    assert doc["first_instance"] == "Sub-1" and doc["errors"] == 2 and doc["warnings"] == 1
    assert doc["items"][0] == ("error: Coincident3 [MateCoincident] code 46 -> Sub-1/Plug-1, (gone)")
    assert doc["items"][2].endswith("(2 sub-feature problems)")
    assert "path" not in doc
    assert pl["codes"] == {"46": {"meaning": "mate entity missing", "count": 2},
                           "1": {"meaning": "unknown", "count": 1}}
    assert pl["hints"] == ["a route hint"]
    assert pl["components_not_loaded_list"] == ["C:/x/Gone.SLDPRT (file missing)"]
    assert pl["components_not_loaded_list_count"] == 1
    assert pl["clean"] is False and pl["components_not_loaded"]["lightweight"] == 40


def test_check_rebuild_compact_caps_items_per_document():
    items = [{"severity": "error", "feature": f"M{i}", "type": "Mate", "code": 2, "meaning": "x"}
             for i in range(25)]
    pl = {"problems": [{"document": "A.SLDASM", "items": items}]}
    server._compact_rebuild(pl)
    doc = pl["problems"][0]
    assert len(doc["items"]) == 20 and doc["items_more"] == 5 and doc["errors"] == 25


def test_check_rebuild_not_compact_passes_through(monkeypatch):
    seen: list = []
    monkeypatch.setattr(server, "_call", lambda tool, params: seen.append((tool, params)) or "raw")
    monkeypatch.setattr(server, "_call_raw", lambda tool, params: (_ for _ in ()).throw(AssertionError))
    assert server.check_rebuild() == "raw"
    assert seen[0][0] == "check_rebuild" and "compact" not in seen[0][1]


CURVES = {
    "document": "Top.SLDASM", "units": "m",
    "root": {"sweeps": [], "sketches": []},
    "components": [{
        "path": "C:/x/Harness.SLDASM", "config": "Default", "instances": ["Harness-1"],
        "sweeps": [], "sketches": [{
            "name": "3DSketch1", "kind": "3d", "length_m": 0.3,
            "segments": {"line": {"count": 2, "length_m": 0.25}, "arc": {"count": 1, "length_m": 0.05}},
            "route_points": [[0, 0, 0], [0.1, 0, 0], [0.1, 0.2, 0]],
            "per_segment": [
                {"kind": "line", "length_m": 0.09, "construction": False,
                 "start": [0, 0, 0], "end": [0.09, 0, 0]},
                {"kind": "arc", "length_m": 0.0157, "construction": False,
                 "start": [0.09, 0, 0], "end": [0.1, 0.01, 0], "center": [0.09, 0.01, 0],
                 "radius": 0.01},
                {"kind": "line", "length_m": 0.19, "construction": False,
                 "start": [0.1, 0.01, 0], "end": [0.1, 0.2, 0]},
                {"kind": "line", "length_m": 0.5, "construction": True,
                 "start": [0, 0, -0.5], "end": [0, 0, 0]},
            ],
        }],
    }],
    "total_sweep_path_length_m": 0.0,
}


def test_measure_curves_compact(monkeypatch):
    seen: list = []
    _fake(monkeypatch, "measure_curves", CURVES, seen)
    pl = _find_payload(server.measure_curves(include_geometry=True, compact=True), "components")
    assert "compact" not in seen[0] and seen[0]["include_geometry"] is True
    sk = pl["components"][0]["sketches"][0]
    assert "per_segment" not in sk
    assert sk["per_segment_count"] == 4 and sk["construction_count"] == 1
    assert sk["box_m"] == [0, 0, -0.5, 0.1, 0.2, 0]
    assert sorted(sk["open_ends"]) == [[0, 0, 0], [0.1, 0.2, 0]]
    assert sk["min_arc_radius_m"] == 0.01
    assert sk["route_points"] == CURVES["components"][0]["sketches"][0]["route_points"]


def test_measure_curves_compact_without_geometry():
    pl = {"sketches": [{"name": "S", "per_segment": [{"kind": "line", "length_m": 0.1,
                                                       "construction": False}]}]}
    server._compact_curves(pl)
    sk = pl["sketches"][0]
    assert sk == {"name": "S", "per_segment_count": 1}
