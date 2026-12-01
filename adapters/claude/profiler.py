"""Opt-in profiling of the adapter's tool calls: one JSON line per tool call.

Off unless the adapter's environment (or adapters/claude/.env) has SOLIDPILOT_PROFILE=1; then
every tool call appends one line to <SOLIDPILOT_PROFILE_DIR>/profile_<start time>_<pid>.jsonl
(default directory: <TEMP>/solidpilot_profile; one file per adapter start). Off, each hook is one
attribute test.

A line (kind "tool"): tool, args (a digest: file paths cut to their base name, long strings and
JSON arguments summarised), start (ISO, local), dur_ms, status ok | error (+ error), job (the
start_job id when run in a job), steps [{n, t, ms}] (adapter-side phases, t = ms after the start)
and calls: the execution-server calls it made, each {tool, op, t, http_ms, status, error_code?,
step?, queue_ms, exec_ms, spans [{n, d, t, ms, c?, x?}], tallies?} where queue_ms / exec_ms /
spans / tallies come from the execution server (Infrastructure/Profiler.cs; absent from a server
built before it). An execution call made outside a tool call is written as its own line (kind
"exec"). Summarise with profile_summary.py.

Never raises into a tool call: a write error switches profiling off for the rest of the run
(reported once in adapter.log)."""

from __future__ import annotations

import contextvars
import inspect
import json
import os
import re
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import config  # noqa: F401  (loads adapters/claude/.env before the environment is read)
from adapter_log import write as _log

SCHEMA_VERSION = 1
MAX_STRING = 80
MAX_KEYS = 24
MAX_ERROR = 300


def _on(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


ENABLED: bool = _on(os.getenv("SOLIDPILOT_PROFILE"))
PROFILE_DIR: Path = Path(
    os.getenv("SOLIDPILOT_PROFILE_DIR")
    or Path(tempfile.gettempdir()) / "solidpilot_profile"
)

_lock = threading.Lock()
_file: Path | None = None
_record: contextvars.ContextVar = contextvars.ContextVar(
    "solidpilot_profile_record", default=None
)
_job: contextvars.ContextVar = contextvars.ContextVar(
    "solidpilot_profile_job", default=None
)
_step: contextvars.ContextVar = contextvars.ContextVar(
    "solidpilot_profile_step", default=None
)

_ABSOLUTE_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/)")


def configure(enabled: bool, directory: str | os.PathLike | None = None) -> None:
    """Switch profiling on or off at run time and start a new file (tests, scripts)."""
    global ENABLED, PROFILE_DIR, _file
    with _lock:
        ENABLED = enabled
        if directory is not None:
            PROFILE_DIR = Path(directory)
        _file = None


def profile_path() -> Path | None:
    """The JSONL file of this run (None until the first line is written)."""
    return _file


def set_job(job_id: str | None) -> None:
    """The start_job id of the calls made from this thread (context) on."""
    _job.set(job_id)


# ---------------------------------------------------------------------------
# Argument digest
# ---------------------------------------------------------------------------
def _digest_string(text: str, depth: int) -> object:
    s = text.strip()
    if not s:
        return ""
    if s[0] in "[{" and depth < 2:
        try:
            return digest(json.loads(s), depth + 1)
        except ValueError:
            pass
    if "\\" in s or _ABSOLUTE_PATH.match(s):
        # A file path: its base name only (no folders, no user or project names).
        return re.split(r"[\\/]", s.rstrip("\\/"))[-1][:MAX_STRING]
    if len(s) > MAX_STRING:
        return f"{s[: MAX_STRING - 20]}...({len(s)} chars)"
    return s


def digest(value: object, depth: int = 0) -> object:
    """A short, path-free picture of a tool argument: numbers and flags as they are, strings cut
    (file paths to their base name, JSON strings parsed and summarised), containers by size."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return float(f"{value:.6g}")
    if isinstance(value, str):
        return _digest_string(value, depth)
    if isinstance(value, dict):
        if depth >= 2:
            return f"object[{len(value)}]"
        out = {str(k): digest(v, depth + 1) for k, v in list(value.items())[:MAX_KEYS]}
        if len(value) > MAX_KEYS:
            out["..."] = f"{len(value) - MAX_KEYS} more keys"
        return out
    if isinstance(value, (list, tuple)):
        return f"list[{len(value)}]"
    return type(value).__name__


def digest_args(fn, args: tuple, kwargs: dict) -> dict:
    """Digest of a call's arguments by parameter name; defaults that were not passed are left out."""
    try:
        bound = inspect.signature(fn).bind_partial(*args, **kwargs).arguments
    except (TypeError, ValueError):
        bound = dict(kwargs)
        if args:
            bound["_args"] = list(args)
    return {k: digest(v) for k, v in bound.items()}


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------
def _write(record: dict) -> None:
    global _file, ENABLED
    try:
        line = json.dumps(
            record, separators=(",", ":"), ensure_ascii=False, default=str
        )
        with _lock:
            if _file is None:
                PROFILE_DIR.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                _file = PROFILE_DIR / f"profile_{stamp}_{os.getpid()}.jsonl"
                _log(f"profiling to {_file}")
            elif not _file.parent.is_dir():
                # The folder was deleted while the adapter ran (profile files hold model
                # names and get cleaned up): recreate it rather than stop profiling.
                _file.parent.mkdir(parents=True, exist_ok=True)
                _log(f"profiling to {_file} (folder recreated)")
            with _file.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception as exc:  # noqa: BLE001 - profiling must never break a tool call
        ENABLED = False
        _log(f"!! profiling switched off: {type(exc).__name__}: {exc}")


def _ms(seconds: float) -> float:
    return round(seconds * 1000.0, 1)


class _Null:
    """The context manager every hook returns while profiling is off."""

    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


_NULL = _Null()


class _ToolCall:
    """One tool call: the record its execution calls and steps attach to."""

    def __init__(self, name: str, fn, args: tuple, kwargs: dict):
        self.record = {
            "v": SCHEMA_VERSION,
            "kind": "tool",
            "tool": name,
            "args": digest_args(fn, args, kwargs),
            "start": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        }
        self.t0 = 0.0
        self.token = None

    def __enter__(self):
        self.record["_t0"] = self.t0 = time.perf_counter()
        self.record["calls"] = []
        self.record["steps"] = []
        self.token = _record.set(self.record)
        return self.record

    def __exit__(self, exc_type, exc, tb):
        rec = self.record
        _record.reset(self.token)
        rec.pop("_t0", None)
        rec["dur_ms"] = _ms(time.perf_counter() - self.t0)
        rec["status"] = "ok" if exc_type is None else "error"
        if exc is not None:
            rec["error"] = (str(exc) or repr(exc))[:MAX_ERROR]
        job = _job.get()
        if job:
            rec["job"] = job
        calls = rec["calls"]
        rec["http_ms"] = round(sum(c.get("http_ms") or 0.0 for c in calls), 1)
        rec["exec_ms"] = round(sum(c.get("exec_ms") or 0.0 for c in calls), 1)
        rec["queue_ms"] = round(sum(c.get("queue_ms") or 0.0 for c in calls), 1)
        if not rec["steps"]:
            del rec["steps"]
        _write(rec)
        return False


def tool_call(name: str, fn, args: tuple, kwargs: dict):
    """Context manager around one tool call. A tool called from inside another tool's call
    (a composite) adds to that call's record instead of starting its own."""
    if not ENABLED or _record.get() is not None:
        return _NULL
    try:
        return _ToolCall(name, fn, args, kwargs)
    except Exception as exc:  # noqa: BLE001
        _log(f"!! profiling: {type(exc).__name__}: {exc}")
        return _NULL


class _Step:
    """An adapter-side phase of the current tool call (a composite's step, an offline probe)."""

    def __init__(self, name: str):
        self.name = name
        self.t0 = 0.0
        self.token = None

    def __enter__(self):
        self.t0 = time.perf_counter()
        self.token = _step.set(self.name)

    def __exit__(self, exc_type, exc, tb):
        _step.reset(self.token)
        rec = _record.get()
        if rec is not None:
            rec["steps"].append(
                {
                    "n": self.name,
                    "t": _ms(self.t0 - rec["_t0"]),
                    "ms": _ms(time.perf_counter() - self.t0),
                }
            )
        return False


def step(name: str):
    """Context manager: an adapter-side phase of the tool call being profiled (no-op otherwise).
    Execution calls made inside it carry its name (`step`)."""
    if not ENABLED or _record.get() is None:
        return _NULL
    return _Step(name)


class _ExecCall:
    """One call to the execution server (POST /api/tool/execute)."""

    def __init__(self, tool: str, operation_id: str, params: dict | None):
        self.entry: dict = {"tool": tool, "op": str(operation_id)[:8]}
        self.params = params
        self.parent = _record.get()
        self.t0 = 0.0
        self.start = ""

    def __enter__(self):
        self.t0 = time.perf_counter()
        self.start = datetime.now().astimezone().isoformat(timespec="milliseconds")
        if self.parent is not None:
            self.entry["t"] = _ms(self.t0 - self.parent["_t0"])
            current = _step.get()
            if current:
                self.entry["step"] = current
        return self

    def done(self, response: dict) -> None:
        """Record the response and take the server's profile out of it."""
        if not isinstance(response, dict):
            return
        entry = self.entry
        entry["status"] = response.get("status")
        code = (response.get("error") or {}).get("code")
        if code:
            entry["error_code"] = code
        if response.get("recoveredAfterTimeoutS") is not None:
            entry["recovered_after_timeout_s"] = response["recoveredAfterTimeoutS"]
        server = response.pop("profile", None)
        if isinstance(server, dict):
            for key in ("queue_ms", "exec_ms", "spans", "tallies", "dropped"):
                if server.get(key) is not None:
                    entry[key] = server[key]

    def __exit__(self, exc_type, exc, tb):
        entry = self.entry
        entry["http_ms"] = _ms(time.perf_counter() - self.t0)
        if exc is not None:
            entry["status"] = "ERROR"
            entry["error"] = (str(exc) or repr(exc))[:MAX_ERROR]
        if self.parent is not None:
            self.parent["calls"].append(entry)
        else:
            record = {"v": SCHEMA_VERSION, "kind": "exec", "start": self.start, **entry}
            if isinstance(self.params, dict):
                record["args"] = {
                    str(k): digest(v) for k, v in list(self.params.items())[:MAX_KEYS]
                }
            job = _job.get()
            if job:
                record["job"] = job
            _write(record)
        return False


def exec_call(tool: str, operation_id: str, params: dict | None = None) -> _ExecCall:
    """Context manager around one execution-server call; call `.done(response)` on its value.
    Only used while ENABLED (the caller tests it: the request then asks for the server's spans)."""
    return _ExecCall(tool, operation_id, params)
