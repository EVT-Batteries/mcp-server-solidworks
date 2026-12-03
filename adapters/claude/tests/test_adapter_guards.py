"""Adapter guards around the execution server, with the HTTP layer and Windows faked:

- read-only paths: a call that writes a file is refused, unsent, when the execution server does
  not hold this adapter's SOLIDPILOT_READONLY_PATHS fragments; every request carries them;
- stale adapter: a failing call and ensure_ready say when the contract / adapter code changed on
  disk since the adapter started;
- a TIMEOUT error lists the open SOLIDWORKS dialogs.
"""

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent))
sys.path.insert(0, str(_HERE))
from test_sw_activity import SAVE_PROMPT, scene

import adapter_stamp
import execution_client as ec
import server
import sw_activity as swa

RO = "C:/Shared/Released;Vendor Library"


@pytest.fixture(autouse=True)
def _keep_server_globals(monkeypatch):
    """ensure_ready sets the adapter's attached pid and state version: restore them after."""
    monkeypatch.setattr(server, "_attached_pid", server._attached_pid)
    monkeypatch.setattr(server, "_state_version", server._state_version)


class _Resp:
    def __init__(self, status: int, body):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class _FakeServer:
    """Stands in for ec._http_client: GET /health answers `health` (or raises it), GET result
    answers 404, POST execute answers COMPLETED (or raises `post_error`). Records the calls."""

    def __init__(self, health=None, post_error: Exception | None = None):
        self.health = health
        self.post_error = post_error
        self.gets: list[str] = []
        self.posts: list[dict] = []

    def __call__(self, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url):
        self.gets.append(url)
        if url.endswith("/health"):
            if isinstance(self.health, Exception):
                raise self.health
            return _Resp(200, self.health)
        return _Resp(404, {})

    def post(self, url, json=None):
        self.posts.append(json)
        if self.post_error is not None:
            raise self.post_error
        return _Resp(
            200,
            {
                "status": "COMPLETED",
                "stateVersion": json["stateVersion"],
                "cadState": {"features": []},
            },
        )


def _health(fragments=None, **extra) -> dict:
    body = {"status": "UP", "stateVersion": 0, "comAttached": True}
    if fragments is not None:
        body["readOnlyPaths"] = fragments
    body.update(extra)
    return body


# --- read-only paths: comparison -----------------------------------------------------------------
def test_mismatch_rules(monkeypatch):
    assert (
        ec.read_only_mismatch(_health(None)) is None
    )  # adapter has none: nothing to lose
    monkeypatch.setenv("SOLIDPILOT_READONLY_PATHS", RO)
    assert ec.adapter_read_only_fragments() == ["C:/Shared/Released", "Vendor Library"]
    assert "does not report" in ec.read_only_mismatch(_health(None))  # older exe
    # Same fragments, written with '\' and another case: no mismatch; extra ones are stricter.
    assert (
        ec.read_only_mismatch(_health(["c:\\shared\\released", "VENDOR LIBRARY", "X"]))
        is None
    )
    why = ec.read_only_mismatch(_health(["Vendor Library"], serverPid=42))
    assert (
        "lacks 1 of this adapter's 2" in why
        and "C:/Shared/Released" in why
        and "pid 42" in why
    )
    assert "lacks 2" in ec.read_only_mismatch(_health([]))


def test_save_calls():
    for tool in ec.SAVE_TOOLS:
        assert ec.is_save_call(tool, {})
    assert ec.is_save_call("close_document", {"save": True})
    assert not ec.is_save_call("close_document", {"save": False})
    assert not ec.is_save_call("close_document", {})
    assert not ec.is_save_call("verify_state", {})
    assert not ec.is_save_call(
        "check_path_clearance", {}
    )  # probe part in the temp folder


# --- read-only paths: the call path --------------------------------------------------------------
def test_save_refused_unsent_on_mismatch(monkeypatch):
    monkeypatch.setenv("SOLIDPILOT_READONLY_PATHS", RO)
    fake = _FakeServer(health=_health(None))
    monkeypatch.setattr(ec, "_http_client", fake)
    with pytest.raises(ec.ExecutionLayerError, match="READ_ONLY_PATHS_MISMATCH") as err:
        ec.call_tool("save_document", "op-1", 3, {"file_path": ""})
    assert "was NOT sent" in str(err.value) and "Stop-Process" in str(err.value)
    assert fake.posts == []
    with pytest.raises(ec.ExecutionLayerError, match="READ_ONLY_PATHS_MISMATCH"):
        ec.call_tool("close_document", "op-2", 3, {"save": True})
    assert fake.posts == []


def test_save_sent_with_fragments_when_the_server_holds_them(monkeypatch):
    monkeypatch.setenv("SOLIDPILOT_READONLY_PATHS", RO)
    fake = _FakeServer(health=_health(["C:\\Shared\\Released", "Vendor Library"]))
    monkeypatch.setattr(ec, "_http_client", fake)
    body = ec.call_tool(
        "export_document", "op-1", 3, {"format": "STEP", "file_path": "x.step"}
    )
    assert body["status"] == "COMPLETED"
    assert fake.gets == [ec.HEALTH_ENDPOINT]
    assert fake.posts[0]["readOnlyPaths"] == "C:/Shared/Released;Vendor Library"


def test_other_calls_carry_fragments_without_a_health_check(monkeypatch):
    monkeypatch.setenv("SOLIDPILOT_READONLY_PATHS", RO)
    fake = _FakeServer(health=_health(None))  # would be a mismatch: not checked
    monkeypatch.setattr(ec, "_http_client", fake)
    ec.call_tool("close_document", "op-1", 3, {"save": False})
    ec.call_tool("verify_state", "op-2", 4, {})
    assert fake.gets == []
    assert [p["readOnlyPaths"] for p in fake.posts] == [RO] * 2


def test_no_fragments_no_check_no_field(monkeypatch):
    fake = _FakeServer(health=_health(None))
    monkeypatch.setattr(ec, "_http_client", fake)
    ec.call_tool("save_document", "op-1", 3, {})
    assert fake.gets == [] and "readOnlyPaths" not in fake.posts[0]


def test_down_server_passes_unverified_health_refuses(monkeypatch):
    monkeypatch.setenv("SOLIDPILOT_READONLY_PATHS", RO)
    # Down: the call itself starts the exe from this adapter, with this environment.
    fake = _FakeServer(health=httpx.ConnectError("refused"))
    monkeypatch.setattr(ec, "_http_client", fake)
    ec.call_tool("save_document", "op-1", 3, {})
    assert len(fake.posts) == 1
    # Up but unreadable: refused, never a silent save.
    fake = _FakeServer(health=httpx.ReadTimeout("slow"))
    monkeypatch.setattr(ec, "_http_client", fake)
    with pytest.raises(ec.ExecutionLayerError, match="READ_ONLY_PATHS_UNVERIFIED"):
        ec.call_tool("save_document", "op-2", 3, {})
    assert fake.posts == []


def _tool_error(tool: str, args: dict) -> str:
    try:
        asyncio.run(server.mcp.call_tool(tool, args))
    except ToolError as exc:
        return str(exc)
    raise AssertionError("the tool did not fail")


def test_save_document_tool_reports_the_mismatch(monkeypatch):
    monkeypatch.setenv("SOLIDPILOT_READONLY_PATHS", RO)
    fake = _FakeServer(health=_health(["Vendor Library"]))
    monkeypatch.setattr(ec, "_http_client", fake)
    text = _tool_error("save_document", {})
    assert "READ_ONLY_PATHS_MISMATCH" in text and "C:/Shared/Released" in text, text
    assert fake.posts == []


def test_ensure_ready_reports_read_only_paths(monkeypatch):
    ready = {"status": "UP", "comAttached": True, "stateVersion": 0, "attachedPid": 7}
    monkeypatch.setattr(server, "_ensure_ready", lambda: dict(ready))
    assert "read_only_paths=none" in server._TOOL_FUNCS["ensure_ready"]()
    monkeypatch.setenv("SOLIDPILOT_READONLY_PATHS", RO)
    text = server._TOOL_FUNCS["ensure_ready"]()
    assert text.startswith("READY") and "WARNING READ_ONLY_PATHS_MISMATCH" in text, text
    assert "adapter_stale=false" in text
    ready.update(
        readOnlyPaths=["C:\\Shared\\Released", "Vendor Library"],
        exePath="C:/other/SolidworksExecution.exe",
        exeBuiltUtc="2026-01-01T00:00:00Z",
    )
    text = server._TOOL_FUNCS["ensure_ready"]()
    assert "read_only_paths=ok (2 fragment(s))" in text and "MISMATCH" not in text, text
    assert (
        "exe_built=2026-01-01T00:00:00Z" in text
        and "NOTE the execution server runs" in text
    )


# --- stale adapter -------------------------------------------------------------------------------
def test_stamp_detects_content_changes_only(tmp_path):
    a, b = tmp_path / "tool-schemas.json", tmp_path / "server.py"
    a.write_text("{}", encoding="utf-8")
    b.write_text("x = 1\n", encoding="utf-8")
    stamp = adapter_stamp.Stamp([a, b, tmp_path / "missing.py"])
    assert stamp.changed() == [] and stamp.note() == ""
    b.write_text("x = 1\n", encoding="utf-8")  # rewritten, same content
    assert stamp.changed() == []
    a.write_text('{"tools": []}', encoding="utf-8")
    assert stamp.changed() == ["tool-schemas.json"]
    b.unlink()
    assert stamp.changed() == ["tool-schemas.json", "server.py (deleted)"]
    assert "adapter_stale=true: tool-schemas.json, server.py (deleted)" in stamp.note()


def test_default_paths_cover_the_contract_and_server():
    names = {p.name for p in adapter_stamp.default_paths()}
    assert adapter_stamp.CONTRACT_PATH.is_file()
    assert {"tool-schemas.json", "server.py", "execution_client.py"} <= names


def test_failing_call_and_ensure_ready_report_a_stale_adapter(monkeypatch, tmp_path):
    contract = tmp_path / "tool-schemas.json"
    contract.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "_STAMP", adapter_stamp.Stamp([contract]))

    def failed(tool, op, sv, params, timeout=None):
        return {
            "status": "FAILED",
            "stateVersion": sv,
            "error": {"code": "SOME_ERROR", "message": "it broke"},
        }

    monkeypatch.setattr(server, "call_tool", failed)
    assert "adapter_stale" not in _tool_error("verify_state", {})
    contract.write_text('{"changed": true}', encoding="utf-8")
    text = _tool_error("verify_state", {})
    assert "SOME_ERROR" in text and "adapter_stale=true: tool-schemas.json" in text, (
        text
    )
    assert "Restart (reconnect)" in text

    monkeypatch.setattr(
        server,
        "_ensure_ready",
        lambda: {"status": "UP", "comAttached": True, "stateVersion": 0},
    )
    assert "adapter_stale=true" in server._TOOL_FUNCS["ensure_ready"]()


# --- TIMEOUT lists the open dialogs --------------------------------------------------------------
def test_timeout_lists_open_dialogs(monkeypatch):
    api = scene([SAVE_PROMPT])
    monkeypatch.setattr(swa, "default_api", lambda: api)
    monkeypatch.setattr(
        ec, "_http_client", _FakeServer(post_error=httpx.ReadTimeout("slow"))
    )
    with pytest.raises(ec.ExecutionLayerError) as err:
        ec.call_tool("place_component", "op-1", 3, {}, timeout=1)
    text = str(err.value)
    assert text.startswith("TIMEOUT | place_component"), text
    assert (
        "open_dialogs=1 (ui_responding=True): 'SOLIDWORKS' text: Save changes to Route-1? "
        "buttons: [Yes] [No] [Cancel]"
    ) in text, text
    assert api.clicked == []  # read only: nothing clicked


def test_timeout_dialog_listing_never_hides_the_timeout(monkeypatch):
    def broken():
        raise OSError("EnumWindows failed")

    monkeypatch.setattr(swa, "default_api", broken)
    monkeypatch.setattr(
        ec, "_http_client", _FakeServer(post_error=httpx.ReadTimeout("slow"))
    )
    with pytest.raises(ec.ExecutionLayerError) as err:
        ec.call_tool("place_component", "op-1", 3, {}, timeout=1)
    text = str(err.value)
    assert text.startswith("TIMEOUT | place_component") and "older build" in text, text
    assert "open_dialogs=unknown (OSError: EnumWindows failed)" in text, text


def test_open_dialogs_note_without_dialogs_or_process():
    assert (
        swa.open_dialogs_note(api=scene([]))
        == " | open_dialogs=none (ui_responding=True)"
    )
    assert "no SOLIDWORKS process" in swa.open_dialogs_note()  # conftest: no processes
    many = scene([SAVE_PROMPT] * 3)
    note = swa.open_dialogs_note(api=many, max_dialogs=2)
    assert note.startswith(" | open_dialogs=3 ") and "; ... 1 more" in note, note
