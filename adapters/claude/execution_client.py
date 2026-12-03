import os
import subprocess
import threading
import time

import httpx
import profiler as _prof
from adapter_log import write as _log
from config import (
    ACTIVITY_ENDPOINT,
    CONNECT_TIMEOUT,
    ENSURE_ENDPOINT,
    ENSURE_TIMEOUT,
    EXECUTE_ENDPOINT,
    EXECUTION_EXE_PATH,
    HEALTH_ENDPOINT,
    HTTP_TIMEOUT,
    RECOVER_POLL_S,
    RESULT_ENDPOINT,
    SERVER_SPAWN_TIMEOUT,
    STATE_ENDPOINT,
    TIMEOUT_RECOVER_WAIT,
)
from mcp.server.mcpserver.exceptions import ToolError


class ExecutionLayerError(ToolError):
    """Raised when the execution layer cannot be reached, times out or answers an HTTP error.

    A ToolError, so the MCP SDK passes its message to the model (any other exception type is
    reduced to a bare "Error executing tool <name>")."""


# ---------------------------------------------------------------------------
# Read-only paths: the execution server's save guard reads SOLIDPILOT_READONLY_PATHS from its OWN
# environment. The adapter starts the exe only when nothing answers /health, so an exe started
# another way (a dev script, another adapter) can run without the fragments. /health reports the
# fragments the exe holds; before a call that writes a file the adapter compares them with its
# own and refuses on a mismatch. It also sends its fragments with every request
# (`readOnlyPaths`), which an exe that knows the field adds to its own.
# ---------------------------------------------------------------------------
READONLY_ENV = "SOLIDPILOT_READONLY_PATHS"

# Tools that write a file through SOLIDWORKS (Save3 / SaveAs3): the document, a copy, a new part,
# an export, the route assembly. close_document only with save=True. check_path_clearance's probe
# part goes to the temp folder and is not listed.
SAVE_TOOLS = frozenset({
    "save_document", "import_step", "save_body_as_part", "export_document", "batch_export",
    "flatten_route", "route_drawing",
})

RESTART_HINT = (
    "The execution server was started with another environment than this adapter. Restart it "
    f"from this adapter: check that no other session uses it (GET {ACTIVITY_ENDPOINT} shows "
    "busy=false, and no one else holds documents open through it), stop it "
    "(PowerShell: Stop-Process -Name SolidworksExecution), then call ensure_ready: the adapter "
    "starts it again with its own environment. Or set the same SOLIDPILOT_READONLY_PATHS for "
    "whatever starts the exe."
)


def is_save_call(tool_name: str, params: dict | None) -> bool:
    """True for a call that can write a file through SOLIDWORKS (SAVE_TOOLS, close_document with
    save=True)."""
    if tool_name in SAVE_TOOLS:
        return True
    return tool_name == "close_document" and bool((params or {}).get("save"))


def adapter_read_only_fragments() -> list[str]:
    """This adapter's read-only path fragments (env SOLIDPILOT_READONLY_PATHS, ';'-separated,
    trimmed, empty ones dropped), as written."""
    raw = os.environ.get(READONLY_ENV) or ""
    return [f.strip() for f in raw.split(";") if f.strip()]


def _norm_fragment(fragment: str) -> str:
    """The form the execution server matches in: '/' as '\\', case-insensitive."""
    return fragment.strip().replace("/", "\\").casefold()


def read_only_mismatch(health: dict) -> str | None:
    """Why the execution server's read-only fragments (from /health or /ensure_ready) do not cover
    this adapter's, or None when they do. Fragments the server holds beyond the adapter's only
    make its guard stricter and are no mismatch. A server too old to report them counts as a
    mismatch only when the adapter has fragments."""
    mine = {_norm_fragment(f): f for f in adapter_read_only_fragments()}
    if not mine:
        return None
    if not isinstance(health, dict) or "readOnlyPaths" not in health:
        return ("the execution server does not report its read-only paths (built before /health "
                f"listed them), so its save guard may run without this adapter's {len(mine)} "
                "fragment(s)")
    theirs = {_norm_fragment(str(f)) for f in health.get("readOnlyPaths") or []}
    missing = [mine[k] for k in mine if k not in theirs]
    if not missing:
        return None
    pid = f" (pid {health['serverPid']})" if health.get("serverPid") else ""
    return (f"the execution server{pid} lacks {len(missing)} of this adapter's {len(mine)} "
            f"read-only path fragment(s) {missing}; it holds {len(theirs)}")


def check_read_only_paths(tool_name: str) -> None:
    """Before a call that writes a file: refuse it (ExecutionLayerError, the call is not sent)
    when the execution server's read-only fragments do not cover this adapter's. A server that
    does not answer passes: the call itself then starts it from this adapter, with this
    environment. Never restarts the server (another session may hold documents through it)."""
    if not adapter_read_only_fragments():
        return
    try:
        with _http_client(timeout=HTTP_TIMEOUT) as client:
            response = client.get(HEALTH_ENDPOINT)
        health = response.json() if response.status_code == 200 else None
    except httpx.ConnectError:
        return
    except Exception as ex:  # noqa: BLE001 - unknown means refused, never a silent save
        health, why = None, f"{type(ex).__name__}: {ex}"
    else:
        why = None if isinstance(health, dict) else f"HTTP {response.status_code} from /health"
    if why is not None:
        _log(f"!! {tool_name} refused: read-only paths not verified ({why})")
        raise ExecutionLayerError(
            f"READ_ONLY_PATHS_UNVERIFIED | {tool_name} was NOT sent: the execution server's "
            f"read-only paths could not be read ({why}). Check /health (ensure_ready), then retry.")
    mismatch = read_only_mismatch(health)
    if mismatch:
        _log(f"!! {tool_name} refused: {mismatch}")
        raise ExecutionLayerError(
            f"READ_ONLY_PATHS_MISMATCH | {tool_name} was NOT sent: {mismatch}. {RESTART_HINT}")


def server_notes(info: dict) -> str:
    """ensure_ready's account of the execution server's environment: read_only_paths ok / none,
    or a WARNING with the restart hint on a mismatch; the running exe's build time, and a NOTE
    when it is not the exe this adapter would start (an A/B run, another checkout)."""
    mismatch = read_only_mismatch(info)
    mine = adapter_read_only_fragments()
    theirs = info.get("readOnlyPaths") or []
    if mismatch:
        text = (f" | WARNING READ_ONLY_PATHS_MISMATCH: {mismatch}. Calls that write files "
                f"({', '.join(sorted(SAVE_TOOLS))}, close_document(save=True)) are refused "
                f"until it is restarted. {RESTART_HINT}")
    elif mine:
        text = f" | read_only_paths=ok ({len(mine)} fragment(s))"
    elif theirs:
        text = f" | read_only_paths=server only ({len(theirs)} fragment(s), none set for this adapter)"
    else:
        text = " | read_only_paths=none (SOLIDPILOT_READONLY_PATHS is not set)"
    exe = info.get("exePath")
    if exe:
        text += f" | exe_built={info.get('exeBuiltUtc')}"
        try:
            same = os.path.normcase(os.path.abspath(exe)) == os.path.normcase(
                os.path.abspath(EXECUTION_EXE_PATH))
        except (TypeError, ValueError):
            same = True
        if not same:
            text += f" | NOTE the execution server runs {exe}, not this adapter's {EXECUTION_EXE_PATH}"
    return text


# A TIMEOUT error lists the open SOLIDWORKS dialogs (adapter-side Windows read, sw_activity.py):
# a call that waits on a prompt shows the prompt in its error, without a second tool call.
def _open_dialogs_note() -> str:
    """' | open_dialogs=...' (or '| open_dialogs=none'); a failure is reported in the note and
    never raised, so it cannot hide the TIMEOUT it is appended to."""
    try:
        import sw_activity as _swa

        return _swa.open_dialogs_note()
    except Exception as ex:  # noqa: BLE001 - a diagnostic must never replace the real error
        return f" | open_dialogs=unknown ({type(ex).__name__}: {ex})"


# Serializes auto-start so two concurrent tool calls hitting a down server don't each
# spawn a duplicate exe.
_spawn_lock = threading.Lock()
_health_fail_logged = False


def _http_client(**kwargs) -> httpx.Client:
    """Talk to the local execution server: no system proxy, and a CONNECT phase of its own.

    1. `trust_env=False` — httpx trust_env=True reads HKCU Internet Settings and will send
       http://localhost:5000 through a LAN proxy (Clash/V2Ray), which hangs or returns
       HTTP 502. Windows ProxyOverride (localhost / <local>) is not honoured by httpx, so
       we never inherit env/registry proxies here.

    2. The connect phase gets CONNECT_TIMEOUT, not the caller's number. Which exception a
       down server raises is a RACE between that budget and the OS's refusal: win it and
       httpx raises ConnectError, lose it and ConnectTimeout. `_request_with_autostart`
       catches only ConnectError, so with a small caller timeout the auto-start would
       silently never fire. Splitting the phases makes the exception type a property of the
       code instead of a property of someone's .env (KNOWN-LIMITATIONS #31).
    """
    kwargs.setdefault("trust_env", False)
    timeout = kwargs.get("timeout")
    if isinstance(timeout, (int, float)):
        # A caller passing its own httpx.Timeout has said exactly what it wants — leave it.
        kwargs["timeout"] = httpx.Timeout(timeout, connect=CONNECT_TIMEOUT)
    return httpx.Client(**kwargs)


def _log_health_failure(detail: str) -> None:
    """Log the first failure of an outage, then stay quiet until /health answers again.

    _ensure_server_up polls the probe twice a second, so an unconditional log would bury
    adapter.log under one line per poll.
    """
    global _health_fail_logged
    if not _health_fail_logged:
        _log(f"!! /health probe failed: {detail}")
        _health_fail_logged = True


def _server_is_up() -> bool:
    """Cheap liveness probe — True if /health answers 200.

    Both failure shapes are logged (once per outage), because they are the two halves of
    the same bug: a system proxy that hijacks the localhost route either hangs — which
    surfaces as an exception — or answers 502 itself, which raises nothing at all.
    """
    global _health_fail_logged
    try:
        with _http_client(timeout=2.0) as client:
            status = client.get(HEALTH_ENDPOINT).status_code
    except Exception as ex:
        _log_health_failure(f"{type(ex).__name__}: {ex}")
        return False
    if status != 200:
        _log_health_failure(f"HTTP {status} from {HEALTH_ENDPOINT}")
        return False
    _health_fail_logged = False
    return True


def _ensure_server_up() -> None:
    """Start the execution-server exe if it isn't already answering /health.

    Guarded against duplicate spawns: re-checks /health inside the lock, spawns at most
    one headless/detached process, then polls /health until it's up. The server is meant
    to outlive this call (it persists while SolidWorks is open), so it is launched detached.
    Raises ExecutionLayerError if it can't be brought up (missing exe, or never came up).
    """
    with _spawn_lock:
        if _server_is_up():
            return
        if not os.path.isfile(EXECUTION_EXE_PATH):
            _log(f"!! cannot auto-start server — exe not found at {EXECUTION_EXE_PATH}")
            raise ExecutionLayerError(
                "solidworks-execution is not running and its exe was not found at "
                f"{EXECUTION_EXE_PATH}. Build the server or set EXECUTION_EXE_PATH."
            )
        _log(f"-> auto-starting execution server: {EXECUTION_EXE_PATH}")
        # DETACHED_PROCESS | CREATE_NO_WINDOW: survive the adapter, no console window flash.
        creationflags = 0x00000008 | 0x08000000
        try:
            subprocess.Popen(
                [EXECUTION_EXE_PATH],
                cwd=os.path.dirname(EXECUTION_EXE_PATH),
                creationflags=creationflags,
                close_fds=True,
            )
        except Exception as ex:
            _log(f"!! server spawn failed: {ex}")
            raise ExecutionLayerError(f"Failed to start solidworks-execution: {ex}")

        deadline = time.monotonic() + SERVER_SPAWN_TIMEOUT
        while time.monotonic() < deadline:
            if _server_is_up():
                _log("<- execution server is up")
                return
            time.sleep(0.5)
        _log("!! execution server did not answer /health within timeout")
        raise ExecutionLayerError(
            f"Started solidworks-execution but it did not answer {HEALTH_ENDPOINT} "
            f"within {SERVER_SPAWN_TIMEOUT}s."
        )


def _request_with_autostart(do_request, label: str):
    """Run an httpx request; on ConnectError, auto-start the server once and retry.

    Makes every tool call self-heal the "server is down" case transparently. Timeouts are
    NOT caught here (they propagate to each caller's own timeout handling).
    """
    try:
        return do_request()
    except httpx.ConnectError:
        _log(f"<- {label} CONNECT_ERROR — attempting server auto-start")
        _ensure_server_up()  # raises ExecutionLayerError if it can't bring the server up
        try:
            return do_request()
        except httpx.ConnectError:
            _log(f"<- {label} CONNECT_ERROR after auto-start")
            raise ExecutionLayerError(
                "Cannot connect to solidworks-execution even after auto-start. "
                f"Is {HEALTH_ENDPOINT} reachable?"
            )


def get_health() -> dict:
    """GET /health — server status + COM attach state (does not touch state_version)."""
    try:
        with _http_client(timeout=HTTP_TIMEOUT) as client:
            response = client.get(HEALTH_ENDPOINT)
    except httpx.ConnectError:
        _log("<- health CONNECT_ERROR (server down?)")
        raise ExecutionLayerError(
            f"Cannot connect to solidworks-execution. Is the server running on {HEALTH_ENDPOINT}?"
        )
    except httpx.TimeoutException:
        _log("<- health TIMEOUT")
        raise ExecutionLayerError(f"Health request timed out after {HTTP_TIMEOUT}s.")
    if response.status_code != 200:
        raise ExecutionLayerError(f"Unexpected HTTP {response.status_code} from /health: {response.text}")
    body = response.json()
    _log(f"<- health status={body.get('status')} comAttached={body.get('comAttached')} sv={body.get('stateVersion')}")
    return body


def get_state() -> int:
    """
    GET /api/tool/state — fetch the current authoritative state_version.

    Used to resync after a desync (e.g. execution server restarted on rebuild).
    Read-only on the server: no state_version check, no increment.
    """
    _log("-> get_state (resync)")

    def _do():
        with _http_client(timeout=HTTP_TIMEOUT) as client:
            return client.get(STATE_ENDPOINT)

    try:
        response = _request_with_autostart(_do, "get_state")
    except httpx.TimeoutException:
        _log("<- get_state TIMEOUT")
        raise ExecutionLayerError(
            f"Resync request to solidworks-execution timed out after {HTTP_TIMEOUT}s."
        )

    if response.status_code != 200:
        raise ExecutionLayerError(
            f"Unexpected HTTP {response.status_code} from /state: {response.text}"
        )

    sv = int(response.json().get("stateVersion", 0))
    _log(f"<- get_state sv={sv}")
    return sv


def get_activity(timeout: float = 1.0) -> dict | None:
    """GET /api/tool/activity: what the execution server's SolidWorks worker is doing now (the
    running call, its phase and how long it has been in it, the phase that ended last, calls
    waiting). Answered without touching SolidWorks, also while a call runs. None when the server
    is down, too old to have the endpoint, or slow: never raises, never starts the server."""
    try:
        with _http_client(timeout=httpx.Timeout(timeout, connect=min(timeout, 0.5))) as client:
            response = client.get(ACTIVITY_ENDPOINT)
        body = response.json() if response.status_code == 200 else None
    except Exception:  # noqa: BLE001 - a status read must never fail its caller
        return None
    return body if isinstance(body, dict) and "busy" in body else None


def call_tool(tool_name: str, operation_id: str, state_version: int, params: dict,
              timeout: float | None = None) -> dict:
    """
    POST /api/tool/execute on the solidworks-execution layer.

    Returns the parsed JSON response body on HTTP 200.
    Raises ExecutionLayerError on HTTP 400 or unexpected status codes, and on a timeout
    (`timeout` seconds, default HTTP_TIMEOUT).

    With profiling on (SOLIDPILOT_PROFILE=1) the request asks the server for the call's phase
    spans; they go to the profile file and are taken out of the returned body.

    A call that writes a file (is_save_call) is first checked against the server's read-only
    paths and refused, unsent, on a mismatch (check_read_only_paths).
    """
    if is_save_call(tool_name, params):
        check_read_only_paths(tool_name)
    if not _prof.ENABLED:
        return _call_tool(tool_name, operation_id, state_version, params, timeout, False)
    with _prof.exec_call(tool_name, operation_id, params) as call:
        body = _call_tool(tool_name, operation_id, state_version, params, timeout, True)
        call.done(body)
        return body


def _call_tool(tool_name: str, operation_id: str, state_version: int, params: dict,
               timeout: float | None, profile: bool) -> dict:
    budget = timeout or HTTP_TIMEOUT
    payload = {
        "operationId": operation_id,
        "tool": tool_name,
        "stateVersion": state_version,
        "params": params,
    }
    if profile:   # an execution server built before the profiler ignores the field
        payload["profile"] = True
    read_only = adapter_read_only_fragments()
    if read_only:   # the server's save guard adds them to its own (older servers ignore the field)
        payload["readOnlyPaths"] = ";".join(read_only)

    _log(f"-> {tool_name} op={operation_id} sv={state_version}")

    def _do():
        with _http_client(timeout=budget) as client:
            return client.post(EXECUTE_ENDPOINT, json=payload)

    try:
        response = _request_with_autostart(_do, tool_name)
    except httpx.TimeoutException:
        _log(f"<- {tool_name} TIMEOUT after {budget}s: waiting for its result")
        recovered, why = recover_result(tool_name, operation_id)
        if recovered is not None:
            return recovered
        raise ExecutionLayerError(
            f"TIMEOUT | {tool_name} got no answer from solidworks-execution within {budget:g} s "
            f"and its result could not be fetched afterwards ({why}). "
            "SolidWorks may still be working on it (calls run one at a time, so the next "
            "call waits for it): wait, then check the result (verify_state, component_status, "
            "check_rebuild) before retrying, since a model-changing call may still complete. "
            "Raise HTTP_TIMEOUT / LONG_HTTP_TIMEOUT / TIMEOUT_RECOVER_WAIT in "
            "adapters/claude/.env for long calls, or narrow the call (e.g. name the components)."
            + _open_dialogs_note()
        )
    except httpx.HTTPError as ex:
        _log(f"<- {tool_name} HTTP_ERROR {type(ex).__name__}: {ex}")
        raise ExecutionLayerError(
            f"CONNECTION_LOST | {tool_name}: {type(ex).__name__}: {ex}. The execution server "
            "may have crashed or been restarted; call ensure_ready, then check the model state."
        )

    if response.status_code == 400:
        try:
            body = response.json()
        except ValueError:
            body = {}
        _log(f"<- {tool_name} HTTP_400 {body.get('error', '')}")
        raise ExecutionLayerError(f"Bad request: {body.get('error', response.text)}")

    if response.status_code != 200:
        _log(f"<- {tool_name} HTTP_{response.status_code}")
        raise ExecutionLayerError(
            f"Unexpected HTTP {response.status_code} from execution layer: {response.text}"
        )

    body = response.json()
    err = (body.get("error") or {}).get("code")
    _log(f"<- {tool_name} {body.get('status')}{(' ' + err) if err else ''} sv={body.get('stateVersion')}")
    return body


def recover_result(tool_name: str, operation_id: str,
                   wait_s: float | None = None) -> tuple[dict | None, str]:
    """After an HTTP timeout: poll GET /api/tool/result/<operation id> until the call is done.

    The execution server keeps running a call whose HTTP wait ended (the work is on its STA
    thread) and stores the response of the last calls by operation id. Returns (response, "")
    when the call finished within `wait_s` (default TIMEOUT_RECOVER_WAIT), else (None, reason):
    the server has no such endpoint (older build) or does not know the call, or it is still
    running when the wait ends."""
    wait = TIMEOUT_RECOVER_WAIT if wait_s is None else wait_s
    start = time.monotonic()
    unknown = 0
    while True:
        try:
            with _http_client(timeout=10) as client:
                r = client.get(f"{RESULT_ENDPOINT}/{operation_id}")
        except httpx.HTTPError as ex:
            return None, f"result endpoint unreachable: {type(ex).__name__}"
        if r.status_code == 404:
            return None, "the execution server has no result endpoint (older build)"
        try:
            body = r.json() if r.status_code == 200 else {}
        except ValueError:
            body = {}
        state = body.get("state")
        elapsed = time.monotonic() - start
        if state == "done" and isinstance(body.get("response"), dict):
            resp = body["response"]
            resp["recoveredAfterTimeoutS"] = round(elapsed, 1)
            err = (resp.get("error") or {}).get("code")
            _log(f"<- {tool_name} {resp.get('status')}{(' ' + err) if err else ''} "
                 f"(fetched {elapsed:.0f} s after the timeout)")
            return resp, ""
        if state == "unknown":
            unknown += 1
            if unknown >= 3:
                return None, "the execution server does not know this call (restarted?)"
        else:
            unknown = 0
        if elapsed >= wait:
            return None, f"still running after {wait:g} s more (state {state})"
        time.sleep(RECOVER_POLL_S)


def ensure_ready() -> dict:
    """POST /ensure_ready — bring the whole stack up and report readiness.

    Two layers: (1) make sure the execution server itself is running (auto-spawn it if
    down — a down server can't answer /ensure_ready); (2) the server attaches to SolidWorks,
    launching it via COM if it's closed. Uses a long timeout because a cold SolidWorks launch
    can take tens of seconds. Returns the parsed readiness dict; does NOT open any document.
    """
    _log("-> ensure_ready")
    # A down server can't answer /ensure_ready, so spawn it up front (idempotent / guarded).
    if not _server_is_up():
        _ensure_server_up()

    def _do():
        with _http_client(timeout=ENSURE_TIMEOUT) as client:
            return client.post(ENSURE_ENDPOINT)

    try:
        response = _request_with_autostart(_do, "ensure_ready")
    except httpx.TimeoutException:
        _log("<- ensure_ready TIMEOUT")
        raise ExecutionLayerError(
            f"ensure_ready timed out after {ENSURE_TIMEOUT}s (a SolidWorks cold launch can be slow)."
        )

    if response.status_code != 200:
        _log(f"<- ensure_ready HTTP_{response.status_code}")
        raise ExecutionLayerError(
            f"Unexpected HTTP {response.status_code} from /ensure_ready: {response.text}"
        )

    body = response.json()
    _log(
        f"<- ensure_ready comAttached={body.get('comAttached')} "
        f"swLaunched={body.get('swLaunched')} doc={body.get('activeDocument')}"
    )
    return body
