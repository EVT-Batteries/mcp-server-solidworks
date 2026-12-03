"""Offline tests: component_status(out_path) writes the full result and returns a summary."""

import json
import sys
from pathlib import Path

_ADAPTER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ADAPTER_DIR))
import server


def _payload(n: int) -> dict:
    return {
        "assembly": "Top.SLDASM",
        "components_scanned": n,
        "returned": n,
        "components": [
            {
                "component": f"Sub-1/Plug-{i}",
                "suppression": "resolved",
                "transform": [i] * 13,
            }
            for i in range(n)
        ],
        "box_cache": "hit",
    }


def _fake(monkeypatch, payload, seen):
    def fake_call_json(tool, params):
        seen.append((tool, params))
        raw = {
            "status": "COMPLETED",
            "stateVersion": 3,
            "cadState": {"features": [json.dumps(payload)]},
        }
        return raw, json.loads(json.dumps(payload))

    def no_plain_call(*a, **k):
        raise AssertionError("out_path must go through _call_json")

    monkeypatch.setattr(server, "_call_json", fake_call_json)
    monkeypatch.setattr(server, "_call", no_plain_call)


def test_out_path_writes_full_result_and_returns_summary(monkeypatch, tmp_path):
    seen = []
    _fake(monkeypatch, _payload(30), seen)
    out = tmp_path / "sub" / "status.json"
    text = server.component_status(out_path=str(out))
    assert seen and seen[0][0] == "component_status"
    assert "out_path" not in seen[0][1]  # adapter-side only
    full = json.loads(out.read_text(encoding="utf-8"))
    assert len(full["components"]) == 30
    assert full["components"][5]["transform"] == [5] * 13
    assert '"component_count":30' in text
    assert '"components_preview":["Sub-1/Plug-0"' in text
    assert "Sub-1/Plug-20" not in text  # preview stops at 20
    assert '"transform"' not in text
    assert '"box_cache":"hit"' in text


def test_out_path_with_fields_writes_filtered_components(monkeypatch, tmp_path):
    seen = []
    _fake(monkeypatch, _payload(3), seen)
    out = tmp_path / "status.json"
    server.component_status(fields="suppression", out_path=str(out))
    full = json.loads(out.read_text(encoding="utf-8"))
    assert full["fields"] == ["suppression"]
    assert full["components"][0] == {
        "component": "Sub-1/Plug-0",
        "suppression": "resolved",
    }
