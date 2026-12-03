# Architecture, busy server, timeouts, adapter internals

## Layers

- **Adapter** `adapters/claude/server.py`: the MCP server. Each `@mcp.tool` forwards to
  `_call(tool, params)` -> HTTP POST `http://localhost:5000/api/tool/execute`. It does not
  hot-reload: a new or changed tool appears only after the MCP server is restarted.
- **Execution server** `execution/solidworks/SolidworksExecution` (C#, .NET Framework 4.8, OWIN):
  `Controllers/ToolController.cs` dispatches on the tool name to `SolidWorksService` methods, a
  partial class split by family under `Services/`. All COM work runs on one STA thread. The adapter
  starts `bin/Debug/SolidworksExecution.exe` on demand (`ensure_ready`, or the next tool call).
- **Contract** `execution/solidworks/contracts/tool-schemas.json`: one entry per tool;
  `adapters/claude/tests/test_schema_contract.py` fails on any drift between it and `server.py`.
- **state_version**: every request carries it and must match the server's
  (`GET /api/tool/state`). Read-only tools return the current version; tools that change the model
  return version + 1 and call `_guard.RegisterCompleted(...)`. The version resets to 0 when the
  server restarts.

## SOLIDWORKS_BUSY

The STA worker takes one call at a time (`Infrastructure/StaExecutor.cs`): a call waits at most
20 s for it, then fails with `SOLIDWORKS_BUSY` naming the call that holds it and whether the
SolidWorks window responds; it is not queued and never runs later. `/health` answers `busy`
within 2 s instead of blocking. This happens when SolidWorks hangs inside a COM call (e.g. a
`Save3` that never returns): the adapter's TIMEOUT only ends the HTTP wait, while the call keeps
running in SolidWorks.

- Don't retry while busy; check `/health`, and if `swResponding` stays false ask the user to clear
  or restart SolidWorks.
- SolidWorks writes a hang dump under `%LOCALAPPDATA%\SOLIDWORKS\CXPD\<session>\` and shows its
  own "reported an issue" prompt.
- A modal dialog from another add-in (e.g. SOLIDWORKS CAM on saving an assembly with lightweight
  components) blocks a call with 0 % CPU and `swResponding` true: ask the user to look at the
  SolidWorks window.
- A long call cannot be watched with the MCP `screenshot` tool: it queues behind the call. Grab
  the SOLIDWORKS window from Windows instead (`PrintWindow` on the main window handle).

## Attaching to SolidWorks

`Services/SolidWorksService.Attach.cs`. The execution server holds a COM reference to the
SolidWorks it drives, so a SOLIDWORKS window the user closes stays alive: it keeps the
`SldWorks.Application` active-object registration but loses its `SolidWorks_PID_<pid>` ROT
entry, and `Marshal.GetActiveObject` keeps returning it. Every tool then drives an invisible
instance (no Routing add-in: `ROUTING_NOT_LOADED`; documents open there). Every live SolidWorks
registers `SolidWorks_PID_<pid>` in the ROT, so `AttachPreferred()` checks the GetActiveObject
instance's PID against those entries; when it has none and another instance has one, it binds the
most recently started registered instance through its ROT moniker and releases the stale
reference. `ensure_ready` / `/health` report `attachedPid`, `instanceWarning` (more than one
SLDWORKS process) and `attachNote`; the adapter prints the last two only after an MCP restart.

## Timeouts are recovered, not reported

The controller keeps the response of the last 64 calls by operation id (read-only ones too) and
marks calls in progress; `GET /api/tool/result/{operationId}` answers `done` (with the response),
`running` or `unknown`. When an HTTP wait ends first (`HTTP_TIMEOUT` 30 s for short tools: a
`place_component` inside a large assembly can take longer), `execution_client.call_tool` polls
that endpoint every `RECOVER_POLL_S` for up to `TIMEOUT_RECOVER_WAIT` (default 1800 s) and
returns the real result, marked `recovered_after_timeout_s`. It still fails (TIMEOUT, with the
reason) on an older server (404), an unknown call (server restarted) or a call still running at
the end of the wait.

## Phases, activity and the profiling mode

`Infrastructure/Profiler.cs` records the phases of the call running on the STA thread. A tool
method marks them; the same marks serve two readers.

- **Marking** (STA thread only, calls from other threads are ignored):
  `using (Profiler.Span("name")) { ... }` for a nested block; `Profiler.Phase("ExitRoute");` for
  a linear step (it ends the previous `Phase` of the same block, `Phase(null)` only ends);
  `using (Profiler.Tally("GetModelDoc2")) ...` for the per-item cost of a loop (summed by name,
  no span). Name a phase after the COM call it waits on when it is one call. A helper that uses
  `Phase` opens its own `Span` first (or its phases end the caller's), and a nested tool method
  (`check_path_clearance` calling `CheckInterference`) is called inside a `Span`. `.Count` =
  items handled, the second argument = a short detail (a path or configuration name, never a
  file path). A span left open by an early return is closed by the block around it.
- **Activity (always on)**: `GET /api/tool/activity` answers at once, without the STA thread:
  `{busy, tool, operationId, runningS, phase, phasePath, phaseDetail, phaseS, lastPhase,
  lastPhaseMs, lastPhaseEndedS, spansDone, waiting, workerCall, lastCall {tool, ms, endedS}}`.
  `job_status` (RUNNING) and `sw_activity` print it as `server=...`; `job_status` adds the
  composite's own `step` / `last_step` (`_StepTimer`). Reading it: `spansDone` growing = the
  call moves; one COM phase growing = SOLIDWORKS computes or waits on a dialog, and only
  `sw_activity` (dialogs, `ui_responding`, CPU) tells those two apart; `between phases` = the
  server's own code runs.
- **Profiling (opt-in)**: `SOLIDPILOT_PROFILE=1` in the adapter's environment (the MCP entry's
  `env`, or `adapters/claude/.env`), optional `SOLIDPILOT_PROFILE_DIR` (default
  `<TEMP>/solidpilot_profile`). The adapter then sends `profile: true` with every request, the
  server returns `profile {queue_ms, exec_ms, spans, tallies}` in the response, and
  `adapters/claude/profiler.py` writes one JSON line per MCP tool call (one file per adapter
  start): tool, argument digest (file paths cut to their base name), start, `dur_ms`, status,
  job id, adapter `steps`, and `calls` (each execution-server call with its spans). Off, the
  hooks cost one attribute test and the server collects nothing. `SOLIDPILOT_PROFILE=1` in the
  server's own environment profiles every request (direct HTTP calls without the profile flag).
  `python adapters/claude/profile_summary.py [file | dir]` prints per-tool, per-server-call,
  per-phase (total and self), per-tally and per-step totals, counts, p50 and max.
- An execution server built before the profiler ignores `profile` and has no activity endpoint
  (the adapter then prints no `server=` note and writes lines without spans).

## Adapter errors

The MCP SDK (v2) shows the model only the text of a `ToolError`; any other exception becomes
"Error executing tool <name>". `server.py` wraps `mcp.tool` so every tool raises `ToolError`, and
`ExecutionLayerError` / `CadOperationError` are `ToolError`s. New tools on `@mcp.tool(...)` get
the wrapper on their own; add a long-running tool to `LONG_TOOLS`. A FAILED response's
`cadState.features` (the per-item reasons) is appended to the error text, cut to
`FAILED_DETAILS_MAX`. The wrapper appends `adapter_stale=true: <files> changed` when the
contract or an adapter `.py` changed since start (`adapter_stamp.py`), and the final TIMEOUT
error appends `open_dialogs=...` (`sw_activity.open_dialogs_note()`, never hiding the timeout).
Calls that write a file read `/health` first and are refused (`READ_ONLY_PATHS_MISMATCH` /
`_UNVERIFIED`) when the exe lacks one of the adapter's `SOLIDPILOT_READONLY_PATHS` fragments;
every request also carries the adapter's fragments (`readOnlyPaths`) and the C# guard uses both.

## Adapter-side tools and parameters

- `start_job` / `job_status` (a tool run in an adapter thread, every HTTP wait
  `JOB_HTTP_TIMEOUT` through a context variable read by `_timeout_for`) and
  `routing_status(csv_path, compare_to, csv_note)` (the wire table written from `_call_raw`)
  never reach the execution server as such; `tool-schemas.json` lists them marked ADAPTER-SIDE so
  the contract test still covers them. Tests without SolidWorks: `tests/test_adapter_helpers.py`.
- **Composites and summaries**: `route_follow`, `seat_on_stud`, the world placement of
  `place_component` and the filters / compact modes (`analyze_assembly` face filters,
  `check_interference(group_by_pair)`, `component_status(fields)`, `compact` on
  `set_component_state` / `import_from_to` / `route_covering` / `routing_status`,
  `check_path_clearance(frame_component)`) call the execution server through `_call_json` and
  reshape the payload with `_text_with`; their pure parts (transforms, face filters, stud
  seating, plan following) live in `adapters/claude/assembly_math.py`, tested without SolidWorks
  in `tests/test_assembly_math.py`.
- A multi-step client script that keeps recurring (re-import + move plan ends + redraw,
  per-configuration placement) belongs in the adapter as one tool with a short summary: each
  round trip of a long JSON result costs tokens.
- `route_follow` returns per-step `timings_s` to isolate slow draws vs imports / status.

## Caches in the execution server

- The component box cache is keyed on the top's `GetUpdateStamp()` and also records the
  sub-assemblies above the cached components (open-document update stamp + file write time per
  file): moving nested components does not bump the top's stamp, so a change there rebuilds the
  boxes (`box_cache` 'built (sub-assembly changed: ...)'). The voxel rasteriser is COM-free
  (`Services/VoxelRaster.cs`): test it with `csc` in a scratch console, no SOLIDWORKS needed.

- Static COM / geometry caches (`_faceCache`, `_boxCache`, `_tessCache`) persist in
  `SolidworksExecution.exe` even when `SLDWORKS.EXE` restarts. `SyncCachesToSwPid` clears all
  three whenever the attached SolidWorks process ID changes, and `ComponentFacesCached` probes
  `e.Faces[0].Face.GetBox()` on a cache hit so stale COM face handles from a closed / reopened
  document are dropped and re-listed.
- **COM cost is per object, not per call**: a call returning numbers costs 2-6 ms
  (`RevisionNumber`, `GetTitle`, `IFace2.GetBox`, `GetArea`), but every COM object handed across
  processes costs ~20-30 ms (listing the 2,890 faces of one part with `IBody2.GetFaces` took
  93 s; a full face record in assembly context ~195 ms). Probe with a C# class compiled with
  `Add-Type` in Windows PowerShell 5.1 (-STA) timing loops of single calls. So minimise objects,
  and reuse them.
- `analyze_assembly(faces)` keeps a face cache per (file, referenced configuration), checked
  against `IModelDoc2.GetUpdateStamp()` (`Services/SolidWorksService.FaceCache.cs`): a miss lists
  the faces and their boxes once, full records are built only for the faces a query reaches
  (`prefilter` {near, within, frame, kind, radius_min / max}, sent by the adapter's face filters
  and `seat_on_stud`) and kept; any instance of the same file then answers without per-face COM
  calls. The result reports `face_cache` {status hit / listed, list_s, records_built}. Face
  queries on parts with thousands of faces take minutes: filter in the adapter, cache what a
  script needs.
- **Tessellation in few COM calls** (`Services/SolidWorksService.Occupancy.cs`):
  `IComponent2.GetTessTriangles` (lightweight only, per the API help),
  `IPartDoc.GetTessTriangles` (one call per file when the active configuration matches), and
  `IFace2.GetTessTriangles` per solid / sheet body face as fallback; `ITessellation` is
  per-vertex and too slow across processes. `occupancy_grid` infers the triangle frame against
  `GetBox` and caches triangles per `(file, configuration)` against `GetUpdateStamp()`, while
  `component_status(region=...)` shares the per-assembly box cache.

## Sized probes and corridor search

- Size probes like the drawn route with `plan_probe_sizes(route, plan, covering_rule)` and pass
  its output to `check_path_clearance(paths_file=...)` (auto-batched at `max_paths`).
- Use `find_corridor` over `occupancy_grid` (or a saved `grid_file`) to propose
  bend-radius-feasible polylines before probing.
- Route checks must test the real failure, not a proxy: `route_path`'s loose-end check first
  refused any new end within 20 mm of a route point, which blocked a normal 7.5 mm bundle between
  two breakouts. The failure it guards against is an end on a corner a fillet removed: test
  against the arcs' tangent intersections (`FilletCornersOf`).

## set_component_state

`set_component_state` automatically calls `ResolveForGeometry` (by `ComponentIdChain`) before
setting `ReferencedConfiguration` when the target suppression is not suppressed / lightweight,
reporting `auto_resolved` and `resolved_from_lightweight`. It reports mates per changed component
after the change, which took over 15 min for 16 instances in a 1,112-component assembly, hence
`include_mates=False`.
