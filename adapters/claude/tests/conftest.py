"""Shared test setup: no test reaches a running execution server by accident."""

import sys

import pytest


@pytest.fixture(autouse=True)
def _no_live_activity(monkeypatch):
    """job_status / sw_activity read the execution server's activity (GET api/tool/activity):
    answer 'no server' unless a test injects its own."""
    server = sys.modules.get("server")
    if server is not None:
        monkeypatch.setattr(server, "_get_activity", lambda *args, **kwargs: None)
