"""Profiling mode (profiler.py, profile_summary.py) and the job / activity notes built on the
execution server's activity endpoint. No SOLIDWORKS, no execution server: both are faked."""

import json
import sys
import time
from pathlib import Path

import pytest

_ADAPTER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ADAPTER_DIR))

import execution_client as ec
import profile_summary
import profiler
import server

SERVER_PROFILE = {
    "tool": "route_path",
    "queue_ms": 5.0,
    "exec_ms": 1000.0,
    "spans": [
        {"n": "resolve_route", "d": 0, "t": 0.0, "ms": 100.0},
        {"n": "draw_polyline", "d": 0, "t": 100.0, "ms": 300.0, "c": 4, "x": "Trunk-1"},
        {"n": "route_wires", "d": 0, "t": 400.0, "ms": 500.0},
        {"n": "RouteWires", "d": 1, "t": 410.0, "ms": 450.0},
    ],
    "tallies": {"GetModelDoc2": {"c": 10, "ms": 250.0, "max_ms": 40.0}},
}


@pytest.fixture
def profiling(tmp_path):
    folder = tmp_path / "profiles"  # tmp_path also holds the test's adapter.log
    profiler.configure(True, folder)
    yield folder
    profiler.configure(False)


def _lines(folder: Path) -> list:
    files = list(folder.glob("profile_*.jsonl"))
    assert len(files) == 1
    return [json.loads(x) for x in files[0].read_text(encoding="utf-8").splitlines()]


def test_digest_drops_folders_and_summarises_long_arguments():
    assert (
        profiler.digest(r"C:\Users\someone\Project X\Plug-1.SLDPRT") == "Plug-1.SLDPRT"
    )
    assert profiler.digest("/srv/cad/Harness.SLDASM") == "Harness.SLDASM"
    assert (
        profiler.digest("Sub-1/Plug-1") == "Sub-1/Plug-1"
    )  # an instance path, not a file
    assert profiler.digest("[[0,0,0],[0.1,0,0]]") == "list[2]"
    assert profiler.digest(
        '{"route": "Harness_1-1", "from_to": "D:\\\\x\\\\list.xlsx"}'
    ) == {"route": "Harness_1-1", "from_to": "list.xlsx"}
    long = profiler.digest("x" * 500)
    assert len(long) < 100 and "(500 chars)" in long
    assert profiler.digest(0.1234567891) == 0.123457 and profiler.digest(True) is True


def test_off_writes_nothing_and_sends_no_profile_flag(tmp_path, monkeypatch):
    profiler.configure(False, tmp_path)
    seen = {}

    def fake(tool, op, sv, params, timeout, profile):
        seen["profile"] = profile
        return {"status": "COMPLETED", "stateVersion": 1}

    monkeypatch.setattr(ec, "_call_tool", fake)
    assert ec.call_tool("verify_state", "op-1", 0, {})["status"] == "COMPLETED"
    with profiler.tool_call("verify_state", lambda: None, (), {}) as rec:
        assert rec is None
    assert seen["profile"] is False and not list(tmp_path.glob("*.jsonl"))


def test_deleted_profile_folder_is_recreated(profiling, monkeypatch):
    # Profile files hold model names and get deleted while the adapter runs: the next line
    # recreates the folder and file instead of switching profiling off.
    monkeypatch.setattr(
        ec,
        "_call_tool",
        lambda *a: {"status": "COMPLETED", "stateVersion": 1},
    )
    ec.call_tool("verify_state", "op-1", 0, {})
    first = profiler.profile_path()
    assert first is not None and first.exists()
    first.unlink()
    profiling.rmdir()
    ec.call_tool("verify_state", "op-2", 0, {})
    assert profiler.ENABLED and profiler.profile_path() == first and first.exists()
    assert len(_lines(profiling)) == 1


def test_tool_call_line_carries_server_spans(profiling, monkeypatch):
    def fake(tool, op, sv, params, timeout, profile):
        assert profile is True
        return {
            "status": "COMPLETED",
            "stateVersion": 1,
            "profile": dict(SERVER_PROFILE),
        }

    monkeypatch.setattr(ec, "_call_tool", fake)

    def tool(route: str, paths: str = "[]", file_path: str = "") -> str:
        with profiler.step("draw"):
            body = ec.call_tool("route_path", "0123456789abcdef", 3, {"route": route})
        assert "profile" not in body  # taken out before the tool sees the response
        return "done"

    with profiler.tool_call(
        "route_follow",
        tool,
        (),
        {"route": "Harness_1-1", "file_path": r"C:\a\b\plan.json"},
    ):
        tool("Harness_1-1", file_path=r"C:\a\b\plan.json")

    (rec,) = _lines(profiling)
    assert (
        rec["kind"] == "tool"
        and rec["tool"] == "route_follow"
        and rec["status"] == "ok"
    )
    assert rec["args"] == {"route": "Harness_1-1", "file_path": "plan.json"}
    assert rec["exec_ms"] == 1000.0 and rec["queue_ms"] == 5.0 and rec["dur_ms"] >= 0
    (call,) = rec["calls"]
    assert (
        call["tool"] == "route_path"
        and call["op"] == "01234567"
        and call["step"] == "draw"
    )
    assert (
        call["spans"] == SERVER_PROFILE["spans"]
        and call["tallies"] == SERVER_PROFILE["tallies"]
    )
    assert [s["n"] for s in rec["steps"]] == ["draw"]


def test_errors_jobs_and_bare_execution_calls(profiling, monkeypatch):
    monkeypatch.setattr(
        ec,
        "_call_tool",
        lambda *a: {"status": "FAILED", "error": {"code": "SOLIDWORKS_BUSY"}},
    )
    profiler.set_job("job12345")
    try:
        with (
            pytest.raises(RuntimeError),
            profiler.tool_call("check_rebuild", lambda: None, (), {}),
        ):
            ec.call_tool("check_rebuild", "op-2", 0, {})
            raise RuntimeError("boom")
        ec.call_tool(
            "verify_state", "op-3", 0, {"file_path": r"C:\x\y.SLDASM"}
        )  # outside a tool call
    finally:
        profiler.set_job(None)
    tool_rec, exec_rec = _lines(profiling)
    assert (
        tool_rec["status"] == "error"
        and tool_rec["error"] == "boom"
        and tool_rec["job"] == "job12345"
    )
    assert tool_rec["calls"][0]["error_code"] == "SOLIDWORKS_BUSY"
    assert exec_rec["kind"] == "exec" and exec_rec["args"] == {"file_path": "y.SLDASM"}


def test_registered_tools_are_profiled_once_per_call(profiling, monkeypatch):
    monkeypatch.setattr(
        server,
        "call_tool",
        lambda tool, op, sv, params, timeout: {
            "status": "COMPLETED",
            "stateVersion": 1,
            "cadState": {"activeDocument": "A.SLDASM", "features": []},
        },
    )
    server.verify_state()
    (rec,) = _lines(profiling)
    assert (
        rec["tool"] == "verify_state" and rec["status"] == "ok" and rec["calls"] == []
    )


def test_summary_totals_phases_and_tallies(profiling, monkeypatch, capsys):
    monkeypatch.setattr(
        ec,
        "_call_tool",
        lambda *a: {
            "status": "COMPLETED",
            "profile": json.loads(json.dumps(SERVER_PROFILE)),
        },
    )
    for _ in range(3):
        with profiler.tool_call("route_path", lambda: None, (), {}):
            ec.call_tool("route_path", "op", 0, {})
    records, bad = profile_summary.read_records(
        profile_summary.find_files([str(profiling)])
    )
    assert bad == 0 and len(records) == 3
    s = profile_summary.summarise(records)
    (srv,) = s["server_calls"]
    assert (
        srv["tool"] == "route_path"
        and srv["n"] == 3
        and srv["total_s"] == 3.0
        and srv["p50_s"] == 1.0
    )
    phases = {r["phase"]: r for r in s["phases"]}
    assert (
        phases["route_wires"]["total_s"] == 1.5
        and phases["route_wires"]["self_s"] == 0.15
    )
    assert phases["route_wires/RouteWires"]["total_s"] == 1.35
    assert phases["draw_polyline"]["items"] == 12
    assert (
        phases["(unattributed)"]["total_s"] == 0.3
    )  # 1000 - (100 + 300 + 500) per call
    (tally,) = s["tallies"]
    assert tally["items"] == 30 and tally["mean_ms"] == 25.0 and tally["max_ms"] == 40.0
    assert profile_summary.main([str(profiling), "--top", "5"]) == 0
    out = capsys.readouterr().out
    assert "PHASES" in out and "route_wires/RouteWires" in out


def test_job_status_reports_step_and_server_phase(monkeypatch):
    def slow_tool() -> str:
        timer = server._StepTimer("slow_tool")
        with timer.step("draw"):
            time.sleep(0.4)
        return "COMPLETED"

    monkeypatch.setitem(server._TOOL_FUNCS, "slow_tool", slow_tool)
    monkeypatch.setattr(
        server,
        "_get_activity",
        lambda *a, **k: {
            "busy": True,
            "tool": "route_path",
            "runningS": 12.5,
            "phase": "RouteWires",
            "phasePath": "route_wires/RouteWires",
            "phaseS": 9.1,
            "lastPhase": "EditRebuild3",
            "lastPhaseMs": 2300.0,
            "lastPhaseEndedS": 9.1,
            "spansDone": 41,
            "waiting": 1,
        },
    )
    job_id = server.start_job("slow_tool").split("job_id=")[1].split(" |")[0]
    time.sleep(0.1)
    running = server.job_status(job_id)
    assert running.startswith("RUNNING") and "step=draw (" in running
    assert (
        "server=route_path running 12.5 s, phase=route_wires/RouteWires for 9.1 s"
        in running
    )
    assert (
        "last_phase=EditRebuild3 (2.3 s, ended 9.1 s ago)" in running
        and "calls_waiting=1" in running
    )
    done = server.job_status(job_id, wait_s=5)
    assert done.startswith("DONE") and "server=" not in done


def test_waiting_dialog_note_says_how_long_and_why_no_rule_clicked():
    job = {
        "status": "running",
        "started": time.time() - 120.0,
        "answered": [],
        "auto_answer": [
            {
                "contains": "Save changes to",
                "button": "No",
                "max": 1,
                "used": 0,
                "last_miss": "no_dialog",
            },
            {"contains": "Rebuild", "button": "Yes", "max": 1, "used": 1},
        ],
        "unanswered": {
            "k": {
                "dialog": "Prompt",
                "buttons": ["Yes", "No"],
                "first_seen_s": 100.0,
                "open": True,
            }
        },
    }
    note = server._job_dialog_notes(job)
    assert (
        "waiting_on_dialog='Prompt' [Yes, No] open 20 s (first seen 100.0 s into the job)"
        in note
    )
    assert "'Save changes to'->No used 0/1, last try no_dialog" in note
    assert "'Rebuild'->Yes used 1/1" in note
