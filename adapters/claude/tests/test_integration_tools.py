"""Offline tests of the adapter-side tools built on the plan / probe / length modules:
check_path_clearance(grid_file), check_plan, plan_probe_sizes predicted lengths, routing_status
terminations_table, route_follow max_follow_move and document, route_bundle_lengths, and
start_job auto_answer / sw_activity / answer_dialog (fake Win32 layer). No SOLIDWORKS call: the
execution server is replaced by an injected fake."""

import json
import sys
import threading
import time
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

_ADAPTER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ADAPTER_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bundle_lengths import Y_BUNDLES, _y_payload
from test_sw_activity import SAVE_PROMPT, scene

import corridor
import server
import sw_activity as swa

DOC = "Harness.SLDASM"
IDENTITY = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]


def _stub(end, comp, stub_end):
    return {"end": end, "component": comp, "stub_end_mm": stub_end}


def _stubs(p2=(200, 100, 0)):
    # Stub length 10 mm each (location -> stub end), as test_wire_lengths.
    return [
        _stub("P1.1", "Plug-1", [0, 0, 0]) | {"location_mm": [-10, 0, 0]},
        _stub("P2.1", "Plug-2", list(p2)) | {"location_mm": [p2[0], p2[1] + 10, p2[2]]},
        _stub("P3.1", "Plug-3", [100, 0, 5]) | {"location_mm": [100, 0, 15]},
    ]


WIRES = [
    {"name": "W1", "from": "P1.1", "to": "P2.1", "diameter_mm": 1.6},
    {"name": "W2", "from": "P1.1", "to": "P3.1", "diameter_mm": 1.6},
]


def _plan() -> dict:
    return {
        "paths": [
            {"name": "A", "points": [[0, 0, 0], [0.1, 0, 0]], "bend_radii": []},
            {
                "name": "B",
                "points": [[0.1, 0, 0], [0.2, 0, 0], [0.2, 0.1, 0]],
                "bend_radii": [0.01],
            },
            {"name": "C", "points": [[0.1, 0, 0], [0.1, 0, 0.005]], "bend_radii": []},
        ]
    }


def _response(
    payload: dict | None = None, status="COMPLETED", active=DOC, code=None
) -> dict:
    out = {
        "status": status,
        "stateVersion": 1,
        "cadState": {"activeDocument": active, "features": [json.dumps(payload or {})]},
    }
    if status == "FAILED":
        out["error"] = {"code": code, "message": "failed"}
        out["cadState"]["features"] = []
    return out


class FakeServer:
    """Records every execution-server call and answers from small canned payloads."""

    def __init__(
        self, stubs=None, dry=None, clearance=None, open_docs=(DOC, "Top.SLDASM")
    ):
        self.calls: list = []
        self.stubs = stubs if stubs is not None else _stubs()
        self.dry = dry or {
            "paths": [
                {"name": n, "geometry": {"min_straight_mm": 40.0}} for n in "ABC"
            ],
            "junctions": [],
            "sharp_junctions": 0,
            "cycle_count": 0,
            "length_mm": 305.0,
            "fan_out": [],
        }
        self.clearance = clearance or {
            "paths": 3,
            "interference_count": 0,
            "clear": True,
        }
        self.open_docs = open_docs
        self.extra: dict = {}

    def __call__(self, tool, params, *a, **k):
        self.calls.append((tool, params))
        if tool in self.extra:
            return _response(self.extra[tool](params))
        if tool == "activate_document":
            hit = next(
                (
                    d
                    for d in self.open_docs
                    if d.lower().startswith(params["title"].lower())
                ),
                None,
            )
            if hit is None:
                return _response(status="FAILED", code="DOCUMENT_NOT_FOUND")
            return _response({}, active=hit)
        if tool == "routing_status":
            return _response(
                {
                    "document": DOC,
                    "route": {
                        "wires": WIRES,
                        "stub_check": {"stubs": self.stubs, "detached_count": 0},
                    },
                }
            )
        if tool == "route_path":
            return _response(self.dry)
        if tool == "check_path_clearance":
            return _response(self.clearance)
        if tool == "component_status":
            return _response(
                {"components": [{"component": "Harness-1", "transform": IDENTITY}]}
            )
        raise AssertionError(f"unexpected call {tool}")

    def tools(self) -> list:
        return [c[0] for c in self.calls]


@pytest.fixture
def fake(monkeypatch):
    f = FakeServer()
    monkeypatch.setattr(server, "_call_raw", f)
    return f


def _no_calls(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("no execution-server call expected")

    monkeypatch.setattr(server, "_call_raw", boom)


def _payload(text: str, tag: str) -> dict:
    return json.loads(text.split(f"| {tag} | ", 1)[1])


# --- grid ----------------------------------------------------------------------------------------
RES = 0.002


def _grid(boxes=()) -> dict:
    """-20..240 x -20..140 x -20..20 mm at 2 mm; boxes are inclusive voxel index ranges."""
    nx, ny, nz = 130, 80, 20
    occ = bytearray(nx * ny * nz)
    for x0, y0, z0, x1, y1, z1 in boxes:
        for iz in range(z0, z1 + 1):
            for iy in range(y0, y1 + 1):
                for ix in range(x0, x1 + 1):
                    occ[ix + nx * (iy + ny * iz)] = 1
    return {
        "frame": "world",
        "origin": [-0.02, -0.02, -0.02],
        "resolution": RES,
        "dims": [nx, ny, nz],
        "occupied_rle": corridor.encode_rle(occ),
        "occupied_count": occ.count(1),
    }


def _grid_file(tmp_path, boxes=()) -> str:
    p = tmp_path / "grid.json"
    p.write_text(json.dumps(_grid(boxes)), encoding="utf-8")
    return str(p)


CLASH_ON_A = [(34, 9, 9, 36, 11, 11)]  # around (50, 0, 0) mm, on path A


def test_check_path_clearance_grid_mode_makes_no_call(monkeypatch, tmp_path):
    _no_calls(monkeypatch)
    out = server.check_path_clearance(
        points="[[0,0,0],[0.1,0,0]]", diameter=0.004, grid_file=_grid_file(tmp_path)
    )
    pl = _payload(out, "check_path_clearance(grid)")
    assert pl["clear"] is True and pl["paths"][0]["clear"] is True
    out = server.check_path_clearance(
        points="[[0,0,0],[0.1,0,0]]",
        diameter=0.004,
        clearance=0.001,
        grid_file=_grid_file(tmp_path, CLASH_ON_A),
    )
    pl = _payload(out, "check_path_clearance(grid)")
    hit = pl["paths"][0]["hits"][0]
    assert pl["clear"] is False and hit["kind"] == "clash" and hit["leg"] == 0
    assert 40 < hit["at_mm_along_path"] < 60


def test_check_path_clearance_grid_mode_refuses_live_only_options(
    monkeypatch, tmp_path
):
    _no_calls(monkeypatch)
    with pytest.raises(ToolError, match="no keep_probe / ignore"):
        server.check_path_clearance(
            points="[[0,0,0],[0.1,0,0]]",
            diameter=0.004,
            keep_probe=True,
            grid_file=_grid_file(tmp_path),
        )


def test_check_path_clearance_grid_frame_component_reads_one_transform(
    monkeypatch, tmp_path
):
    f = FakeServer()
    # The paths are in a frame shifted by -50 mm in x: mapped back they hit the box at 50 mm.
    f.extra["component_status"] = lambda p: {
        "components": [
            {
                "component": "Harness-1",
                "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0.05, 0, 0, 1],
            }
        ]
    }
    monkeypatch.setattr(server, "_call_raw", f)
    out = server.check_path_clearance(
        points="[[-0.04,0,0],[0.01,0,0]]",
        diameter=0.004,
        frame_component="Harness-1",
        grid_file=_grid_file(tmp_path, CLASH_ON_A),
    )
    pl = _payload(out, "check_path_clearance(grid)")
    assert f.tools() == ["component_status"] and pl["clear"] is False
    assert pl["frame_component"] == "Harness-1"


# --- plan_probe_sizes / check_plan ---------------------------------------------------------------
def test_plan_probe_sizes_predicts_lengths(fake, tmp_path):
    out = server.plan_probe_sizes(
        route="Harness_1-1",
        plan=json.dumps(_plan()),
        probe_out=str(tmp_path / "p.json"),
        terminations='{"*": 5}',
    )
    pl = _payload(out, "plan_probe_sizes")
    b_len = 200.0 - 20.0 + 10.0 * 3.141592653589793 / 2
    assert pl["predicted_lengths"]["W1"] == pytest.approx(
        100.0 + b_len + 20.0, abs=0.01
    )
    assert pl["predicted_lengths"]["W2"] == pytest.approx(125.0, abs=0.01)
    assert pl["predicted_total"]["W2"] == pytest.approx(135.0, abs=0.01)
    probe = json.loads((tmp_path / "p.json").read_text(encoding="utf-8"))
    assert {w["name"] for w in probe["predicted"]} == {"W1", "W2"}


def test_plan_probe_sizes_variants_report_deltas(fake, tmp_path):
    longer = _plan()
    longer["paths"][1]["points"][2] = [
        0.2,
        0.103,
        0,
    ]  # B 3 mm longer: W1 differs, W2 not
    fake.extra["routing_status"] = lambda p: {
        "document": DOC,
        "route": {
            "wires": WIRES,
            "stub_check": {
                "stubs": _stubs((200, 103, 0)) if p["route"] == "R-2" else _stubs()
            },
        },
    }
    out = server.plan_probe_sizes(
        route="R-1",
        plan=json.dumps(_plan()),
        probe_out=str(tmp_path / "p.json"),
        variants=json.dumps([{"name": "right", "route": "R-2", "plan": longer}]),
        tolerance_mm=1.0,
    )
    v = _payload(out, "plan_probe_sizes")["variants"]
    assert v["out_of_tolerance"] == ["W1"]
    assert (
        v["deltas"]["W1"] == pytest.approx(3.0, abs=0.01) and v["deltas"]["W2"] == 0.0
    )


def test_check_plan_grid_ok_and_clash(fake, tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(_plan()), encoding="utf-8")
    out = server.check_plan(
        route="Harness_1-1",
        plan=str(plan),
        probe="grid",
        grid_file=_grid_file(tmp_path),
        covering_rule="[[2, 0.004]]",
    )
    v = _payload(out, "check_plan")
    assert v["verdict"] == "OK" and v["probe"]["clear"] is True, v
    assert v["document"] == DOC and v["sizes"]["predicted_wires"] == 2
    assert fake.tools() == [
        "routing_status",
        "route_path",
    ]  # dry run reused for the fan joins
    assert fake.calls[1][1]["dry_run"] is True
    full = json.loads(Path(v["files"]["check"]).read_text(encoding="utf-8"))
    assert (
        full["verdict"]["verdict"] == "OK" and Path(v["files"]["probe_out"]).is_file()
    )

    out = server.check_plan(
        route="Harness_1-1",
        plan=str(plan),
        probe="grid",
        out_dir=str(tmp_path / "out"),
        grid_file=_grid_file(tmp_path, CLASH_ON_A),
        ignore_ends_mm=2.0,
    )
    v = _payload(out, "check_plan")
    assert v["verdict"] == "PROBLEMS" and v["probe"]["hits"][0]["path"] == "A"
    assert Path(v["files"]["check"]).parent == tmp_path / "out"


def test_check_plan_reports_dry_run_problems(fake, tmp_path):
    fake.dry = dict(
        fake.dry,
        sharp_junctions=1,
        junctions=[{"path": "C", "kink_deg": 90}],
        paths=[{"name": "B", "geometry": {"min_straight_mm": -3.0}}],
    )
    out = server.check_plan(
        route="Harness_1-1",
        plan=json.dumps(_plan()),
        probe="none",
        out_dir=str(tmp_path),
    )
    v = _payload(out, "check_plan")
    assert v["verdict"] == "PROBLEMS"
    assert v["dry_run"]["sharp_junctions"] == 1
    assert v["dry_run"]["no_room"] == [{"path": "B", "min_straight_mm": -3.0}]


def test_check_plan_live_switches_documents_and_back(fake, tmp_path):
    out = server.check_plan(
        route="Harness_1-1",
        plan=json.dumps(_plan()),
        probe="live",
        top_document="Top",
        frame_component="Harness-1",
        out_dir=str(tmp_path),
        document="Harness",
    )
    v = _payload(out, "check_plan")
    acts = [p["title"] for t, p in fake.calls if t == "activate_document"]
    assert acts == ["Harness", "Top", DOC]
    order = fake.tools()
    assert order.index("check_path_clearance") < len(order) - 1
    assert order[-1] == "activate_document" and v["verdict"] == "OK"


def test_check_plan_live_ignores_the_routes_own_cable(fake, tmp_path):
    def ignored(**kw):
        fake.calls.clear()
        server.check_plan(
            route="Harness_1-1",
            plan=json.dumps(_plan()),
            probe="live",
            out_dir=str(tmp_path),
            **kw,
        )
        probes = [p for t, p in fake.calls if t == "check_path_clearance"]
        assert probes
        ign = probes[0].get("ignore")
        return json.loads(ign) if isinstance(ign, str) else list(ign or [])

    assert ignored(ignore='["Plug-1"]') == ["Plug-1", "Harness_1-1"]
    assert ignored(ignore='["Harness_1-1"]') == ["Harness_1-1"]
    assert ignored(ignore='["Plug-1"]', ignore_own_route=False) == ["Plug-1"]


def test_check_plan_live_switches_back_after_a_failed_probe(monkeypatch, tmp_path):
    f = FakeServer()

    def fail(p):
        raise RuntimeError("probe crashed")

    f.extra["component_status"] = fail
    monkeypatch.setattr(server, "_call_raw", f)
    with pytest.raises(ToolError, match="probe crashed"):
        server.check_plan(
            route="R-1",
            plan=json.dumps(_plan()),
            probe="live",
            top_document="Top",
            frame_component="Harness-1",
            out_dir=str(tmp_path),
        )
    assert [p["title"] for t, p in f.calls if t == "activate_document"] == ["Top", DOC]


def test_check_plan_rejects_bad_input_before_any_call(monkeypatch, tmp_path):
    _no_calls(monkeypatch)
    bad = _plan()
    bad["paths"][1]["bend_radii"] = [0.01, 0.01]
    with pytest.raises(ToolError, match="nothing was checked"):
        server.check_plan(route="R-1", plan=json.dumps(bad), probe="none")
    with pytest.raises(ToolError, match="needs grid_file"):
        server.check_plan(route="R-1", plan=json.dumps(_plan()), probe="grid")


# --- routing_status terminations_table -----------------------------------------------------------
def test_routing_status_terminations_table_auto(fake, tmp_path):
    table = tmp_path / "terms.csv"
    table.write_text(
        "Housing,Allowance_mm,Strip_mm\nPLUG-A,7.5,3\nPLUG-B,9,4\n", encoding="utf-8"
    )
    fake.extra["component_status"] = lambda p: {
        "components": [
            {"component": "Plug-1", "file": "C:/lib/plug-a.sldprt", "reference": "P1"},
            {"component": "Plug-2", "file": "C:/lib/plug-b.sldprt", "reference": "P2"},
            {"component": "Plug-3", "file": "C:/lib/other.sldprt", "reference": "P3"},
        ]
    }
    out = server.routing_status(
        route="R-1", terminations_table=str(table), terminations='{"P3": 1.0}'
    )
    sent = json.loads(fake.calls[-1][1]["terminations"])
    assert sent["P1"]["allowance_mm"] == 7.5 and sent["P2"]["allowance_mm"] == 9.0
    assert sent["P3"] == 1.0  # explicit entries win
    assert fake.tools() == ["routing_status", "component_status", "routing_status"]
    assert '"terminations_source"' in out and '"unmatched"' in out


# --- route_follow --------------------------------------------------------------------------------
def test_route_follow_max_follow_move_stops_before_the_reimport(fake, tmp_path):
    fake.stubs = _stubs((205, 100, 0))  # Plug-2 moved 5 mm
    out = server.route_follow(
        route="R-1",
        plan=json.dumps(_plan()),
        from_to="x.xlsx",
        reimport=True,
        draw=True,
        max_follow_move=0.002,
        plan_out=str(tmp_path / "f.json"),
    )
    pl = _payload(out, "route_follow")
    assert fake.tools() == ["routing_status"]  # no export, no import, no draw
    stop = pl["stopped_by_max_follow_move"]
    assert stop["checked"].startswith("before the re-import") and pl["drawn"] is False
    assert stop["over"][0]["path"] == "B" and stop["over"][0][
        "move_mm"
    ] == pytest.approx(5.0)
    assert pl["document"] == DOC


def test_route_follow_max_follow_move_after_follow_without_reimport(fake, tmp_path):
    fake.stubs = _stubs((205, 100, 0))
    out = server.route_follow(
        route="R-1",
        plan=json.dumps(_plan()),
        reimport=False,
        draw=True,
        max_follow_move=0.002,
        plan_out=str(tmp_path / "f.json"),
    )
    pl = _payload(out, "route_follow")
    assert "route_path" not in fake.tools() and pl["drawn"] is False
    assert pl["stopped_by_max_follow_move"]["checked"] == "after the follow step"
    out = server.route_follow(
        route="R-1",
        plan=json.dumps(_plan()),
        reimport=False,
        draw=False,
        max_follow_move=0.01,
        plan_out=str(tmp_path / "f.json"),
    )
    assert "stopped_by_max_follow_move" not in _payload(out, "route_follow")


def test_route_follow_document_must_be_open(fake):
    with pytest.raises(ToolError, match="not open"):
        server.route_follow(
            route="R-1",
            plan=json.dumps(_plan()),
            reimport=False,
            document="C:/cad/Other.SLDASM",
        )
    assert fake.tools() == ["activate_document"]
    assert fake.calls[0][1]["title"] == "Other.SLDASM"


# --- route_bundle_lengths ------------------------------------------------------------------------
def test_route_bundle_lengths_tool(monkeypatch, tmp_path):
    f = FakeServer()
    f.extra["routing_status"] = lambda p: _y_payload()
    monkeypatch.setattr(server, "_call_raw", f)
    out = server.route_bundle_lengths(
        route="Harness_1-Top-1",
        bundles=json.dumps(Y_BUNDLES),
        exclude_wires="",
        csv_path=str(tmp_path / "b.csv"),
    )
    pl = _payload(out, "route_bundle_lengths")
    by = {b["name"]: b for b in pl["bundles"]}
    assert by["B1"]["length_mm"] == pytest.approx(110.0)
    assert (tmp_path / "b.csv").is_file() and f.tools() == ["routing_status"]
    with pytest.raises(ToolError, match="route_bundle_lengths"):
        server.route_bundle_lengths(route="", bundles=json.dumps(Y_BUNDLES))


# --- start_job auto_answer / sw_activity / answer_dialog -----------------------------------------
OTHER_PROMPT = ("Rebuild Errors", ["Something odd"], [("OK", 1), ("Help", 0)])


def test_start_job_auto_answer_clicks_once_and_lists_unknown_dialogs(monkeypatch):
    api = scene([SAVE_PROMPT, OTHER_PROMPT])

    def close(hwnd):
        api.windows[100].alive = False

    api.on_click = close
    monkeypatch.setattr(swa, "default_api", lambda: api)

    def slow_tool() -> str:
        deadline = time.time() + 5
        while api.windows[100].alive and time.time() < deadline:
            time.sleep(0.01)
        time.sleep(0.3)  # the watcher sees the other prompt meanwhile
        return "tool finished"

    monkeypatch.setitem(server._TOOL_FUNCS, "slow_tool", slow_tool)
    rules = [
        {"contains": "Save changes to", "button": "No"},
        {"contains": "Rebuild Errors", "button": "Close"},
    ]  # no such button: never clicked
    out = server.start_job(
        "slow_tool", auto_answer=json.dumps(rules), watch_every_s=0.05
    )
    job_id = out.split("job_id=")[1].split(" ")[0]
    status = server.job_status(job_id, wait_s=10)
    assert status.startswith("DONE") and "tool finished" in status
    job = server._jobs[job_id]
    assert api.clicked == [151]  # 'No' of the save prompt, once
    assert len(job["answered"]) == 1 and job["answered"][0]["button"] == "No"
    assert any(e["dialog"] == "Rebuild Errors" for e in job["unanswered"].values())
    assert "watch_error" not in job


def test_start_job_validates_auto_answer_and_document(fake):
    with pytest.raises(ToolError, match="non-empty contains and button"):
        server.start_job("verify_state", auto_answer='[{"contains": "x"}]')
    with pytest.raises(ToolError, match="max must be an integer"):
        server.start_job(
            "verify_state", auto_answer='[{"contains": "x", "button": "No", "max": 0}]'
        )
    jobs_before = len(server._jobs)
    with pytest.raises(ToolError, match="not open"):
        server.start_job("verify_state", document="Missing.SLDASM")
    assert len(server._jobs) == jobs_before


def test_start_job_document_is_activated_and_reported(fake, monkeypatch):
    done = threading.Event()
    monkeypatch.setitem(server._TOOL_FUNCS, "quick_tool", lambda: done.set() or "ok")
    out = server.start_job("quick_tool", document="Top")
    assert "document=Top.SLDASM" in out and fake.tools() == ["activate_document"]
    assert done.wait(5)


def test_sw_activity_and_answer_dialog_tools(monkeypatch):
    api = scene([SAVE_PROMPT])
    monkeypatch.setattr(swa, "default_api", lambda: api)
    text = server.sw_activity(cpu_window_s=0)
    assert "Save changes to Route-1?" in text and "[No]" in text
    out = server.answer_dialog("save changes", "Cancel?")
    assert out.startswith("NOT CLICKED | reason=no_button") and api.clicked == []
    out = server.answer_dialog("save changes", "No")
    assert out.startswith("CLICKED 'No'") and api.clicked == [151]
