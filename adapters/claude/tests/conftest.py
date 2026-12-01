"""Shared test setup: no test reaches a running execution server by accident."""

import sys

import pytest


@pytest.fixture(autouse=True)
def _private_adapter_log(monkeypatch, tmp_path):
    """Tests log into their own folder, never into the real adapter.log: their fake calls
    (`-> place_component op=op-1`) read there like another session driving SOLIDWORKS."""
    import adapter_log

    monkeypatch.setattr(adapter_log, "LOG_PATH", str(tmp_path / "adapter.log"))


@pytest.fixture(autouse=True)
def _no_live_activity(monkeypatch):
    """job_status / sw_activity read the execution server's activity (GET api/tool/activity):
    answer 'no server' unless a test injects its own."""
    server = sys.modules.get("server")
    if server is not None:
        monkeypatch.setattr(server, "_get_activity", lambda *args, **kwargs: None)
