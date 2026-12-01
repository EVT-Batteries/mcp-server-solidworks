"""Call a SolidPilot tool from a Python process, outside the MCP (development and benchmarks).

Runs the working-tree adapter code, so a tool or a parameter added since the MCP started works
before an MCP restart (the running adapter drops parameters it does not know, silently).

usage (from adapters/claude):
  uv run --no-project --with-requirements requirements.txt python tool_call.py \
      <tool> '<json kwargs>' [--exec] [--profile DIR] [--repeat N] [--out FILE] [--chars N]

  <tool>          an adapter tool name (composites such as route_follow included), or with
                  --exec an execution-server tool
  --exec          call the execution server directly; the JSON holds the server's own params
  --profile DIR   write a profile file into DIR (summarise: profile_summary.py DIR)
  --repeat N      run the call N times, timing each (benchmarks)
  --out FILE      write the last result to FILE (UTF-8; with --exec the payload JSON)
  --chars N       print at most N characters of each result (default 400, 0 = none)

SOLIDWORKS takes one call at a time: do not run this while the MCP or another process drives it.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import execution_client as ec
import profiler


def _exec_call(tool: str, params: dict) -> tuple[str, str]:
    """(status line, payload) of one execution-server call."""
    body = ec.call_tool(
        tool, str(uuid.uuid4()), ec.get_state(), params, timeout=4 * 3600
    )
    feats = (body.get("cadState") or {}).get("features") or []
    payload = str(feats[0]) if feats else json.dumps(body, ensure_ascii=False)
    status = body.get("status", "?")
    err = body.get("error") or {}
    if err:
        status += f" {err.get('code', '')}: {err.get('message', '')}"
    return status, payload


def _adapter_call(tool: str, kwargs: dict) -> tuple[str, str]:
    import logging

    import server

    logging.getLogger("httpx").setLevel(logging.WARNING)  # server.py logs every request
    fn = server._TOOL_FUNCS.get(tool)
    if fn is None:
        raise SystemExit(f"no adapter tool '{tool}' (see server._TOOL_FUNCS)")
    server._state_version = ec.get_state()
    try:
        text = fn(**kwargs)
    except Exception as exc:  # noqa: BLE001 - report the tool's own error
        return f"ERROR {type(exc).__name__}", str(exc)
    return "DONE", str(text)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tool")
    ap.add_argument("args", nargs="?", default="{}")
    ap.add_argument("--exec", action="store_true", dest="direct")
    ap.add_argument("--profile", type=Path)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--chars", type=int, default=400)
    a = ap.parse_args()
    kwargs = json.loads(a.args)
    if not isinstance(kwargs, dict):
        raise SystemExit("args must be a JSON object")
    if a.profile:
        profiler.configure(True, a.profile)
    payload = ""
    for i in range(max(1, a.repeat)):
        t0 = time.perf_counter()
        status, payload = (_exec_call if a.direct else _adapter_call)(a.tool, kwargs)
        print(f"[{i + 1}] {a.tool}: {status} ({time.perf_counter() - t0:.1f} s)")
        if a.chars:
            print(payload[: a.chars])
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(payload, encoding="utf-8")
    if a.profile:
        print("profile:", profiler.profile_path())


if __name__ == "__main__":
    main()
