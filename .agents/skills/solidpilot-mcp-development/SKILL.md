---
name: solidpilot-mcp-development
description: >-
  How to change, build, test and debug the SolidPilot SolidWorks MCP server itself: the Python
  adapter (adapters/claude/server.py), the C# execution server (execution/solidworks, SolidWorks
  COM API) and the tool contract (tool-schemas.json). Use it whenever you add or modify a
  SolidPilot tool, rebuild the execution server, call a tool that the running MCP does not expose
  yet, investigate a tool that fails or returns wrong geometry, look up a SolidWorks API signature,
  or commit changes to the fork - even if the user only says "add a tool to the SolidWorks MCP",
  "the sweep failed" or "the MCP doesn't see the new tool".
---

# SolidPilot MCP Development

## Architecture (short)

- **Adapter** `adapters/claude/server.py`: the MCP server; each `@mcp.tool` forwards to
  `_call(tool, params)` -> HTTP POST `http://localhost:5000/api/tool/execute`. It does not
  hot-reload: a new or changed tool appears only after the MCP server is restarted.
- **Execution server** `execution/solidworks/SolidworksExecution` (C#, .NET Framework 4.8, OWIN):
  `Controllers/ToolController.cs` dispatches on the tool name to `SolidWorksService` partial
  classes under `Services/`. All COM work runs on one STA thread. The adapter starts
  `bin/Debug/SolidworksExecution.exe` on demand (`ensure_ready`, or the next tool call).
- **Contract** `execution/solidworks/contracts/tool-schemas.json`: one entry per tool;
  `adapters/claude/tests/test_schema_contract.py` fails on any drift between it and `server.py`.
- **state_version**: every request carries it and must match the server's
  (`GET /api/tool/state`). Read-only tools return the current version; tools that change the model
  return version + 1 and call `_guard.RegisterCompleted(...)`. It resets to 0 on server restart.
- Details (busy server, timeout recovery, adapter errors, adapter-side tools, caches):
  `references/architecture.md`.

## Rules

- **Never retry while `SOLIDWORKS_BUSY`.** The STA worker takes one call at a time and a call
  that hangs inside COM keeps running after the adapter's TIMEOUT. Check `/health`; if
  `swResponding` stays false, ask the user to clear or restart SolidWorks. A modal dialog from
  another add-in also blocks a call with 0 % CPU but `swResponding` true (that tells a dialog
  from a hang): ask the user to look at the SolidWorks window.
- **Look up every SolidWorks API in the installed interop assembly** before writing code
  (plausible names and overloads often do not exist); snippet in `references/build-and-test.md`.
- **Use swconst enum values as inlined `int` constants** (`(int)swX_e.swY` casts are fine); never
  a swconst type at runtime: that DLL is not shipped in `bin/Debug`.
- **Never save over shared or released CAD.** Test geometry tools on a new unsaved part
  (`open_new_part`, then `close_document(save=False)`) or on local copies; check the active
  document's title before `save_document`. Paths matching a fragment of the env variable
  `SOLIDPILOT_READONLY_PATHS` are refused.
- **Verify numerically, not just "COMPLETED"**: read back what SolidWorks built (swept tube
  volume = pi*r^2*L; a route's solved length = length from its points; compare `measure_curves` /
  `analyze_model` before and after). Inspect with `screenshot(view=..., caption=...)`.
- **After any structural change in an assembly** (deleted features, moved, replaced or removed
  components) run `check_rebuild` on the top assembly, fix, re-check, and only then save.
- **Use `EditRebuild3`, not `ForceRebuild3(false)`**, on a top assembly unless a force is asked
  for (a force marks every loaded reference modified and the next save rewrites them all).
- **Take mate face indices only from `analyze_assembly(faces, component=...)`**, never from the
  part document of a multi-body part (the body order differs).
- **Write `System.Environment` in the C# server** (`Environment` is ambiguous with
  `SolidWorks.Interop.sldworks.Environment`).
- **Never name a PowerShell helper `sp`** (built-in alias) or print with `Write-Output` inside a
  helper that returns a value.
- **Keep this fork project-agnostic**: code, tool descriptions, contract, tests, README,
  `TODO.md`, `HANDOVER.md` and this skill name no project, company, user, path or part number
  (neutral names such as `Plug-1`); workspace settings go in configuration, not code. `git grep`
  the fork for project, company and user names before handing over or committing.

## Adding or changing a tool

1. **API lookup** (rule above; snippet in `references/build-and-test.md`).
2. **C#**: put a new tool in its own partial file (`Services/SolidWorksService.<Name>.cs`) to keep
   merges with upstream simple; add `<Compile Include>` (and any new `<Reference>`, e.g.
   `System.Drawing`) to the `.csproj`; add the `case` in `ToolController.Dispatch`. Follow the
   existing method shape: duplicate check, state-version check, `EnsureConnected`, try / catch
   `COMException` -> `BuildFailed(code, message)`. Mark the slow steps with `Profiler.Phase` /
   `Span` / `Tally` (rules in `references/architecture.md`): `job_status` shows the phase a
   running call is in, and the profiling mode times them.
3. **Contract**: add the tool to `tool-schemas.json` (description, params, output shape).
4. **Adapter**: add the `@mcp.tool` in `server.py`. The docstring is all the model sees: units
   (meters), what changes, what the result holds. Variable-length arrays are JSON strings
   (`points: str = "[]"`). Add a long-running tool to `LONG_TOOLS`. Run the Python tests
   (command in `references/build-and-test.md`).
5. **README**: tool count and the tool's line in its section.
6. **An alternative input to an existing tool** (e.g. `route_path(paths=..., fan_out=...)` next
   to `points`): search the method for every guard on the old input (`dry_run needs points`
   refused a dry run with only the new ones) and send the new parameter from the adapter only
   when it is non-empty, so an older execution server keeps working.
7. **A multi-step client script that keeps recurring** belongs in the adapter as one tool with a
   short summary; pure math goes in `adapters/claude/assembly_math.py` with tests.

## Build and test (happy path)

```powershell
$msb = "C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\MSBuild\Current\Bin\MSBuild.exe"
$sln = "<fork>\execution\solidworks\SolidworksExecution.sln"
& $msb $sln /t:Build /p:Configuration=Debug /p:OutDir=<scratch dir>\   # compile check, server keeps running
Get-Process SolidworksExecution -ErrorAction SilentlyContinue | Stop-Process   # it locks its exe
& $msb $sln /t:Build /p:Configuration=Debug                     # into bin/Debug
```

- Package restore (once per clone), the targeting pack and the Python test command are in
  `references/build-and-test.md`.
- After stopping the server it is down: call `ensure_ready` (or any MCP tool) before direct HTTP
  calls. A new or changed tool appears only after an MCP restart.
- Before the restart, run a tool from the working tree with `adapters/claude/tool_call.py`
  (adapter tool, or `--exec` for the execution server; `--profile`, `--repeat`): the running
  adapter silently drops parameters it does not know. Details in `references/build-and-test.md`.
- `bin/Debug` is tracked in git despite `.gitignore`.

## Committing

A change is committed as one unit: the source, contract, adapter, README and the rebuilt
`bin/Debug` files (the tracked build must match the source). When to commit and how the message
is written follow the rules of the project that uses this repository.

## References (read when)

| File | Read when |
|---|---|
| `references/architecture.md` | A call fails with `SOLIDWORKS_BUSY` or TIMEOUT; tools drive the wrong (closed) SolidWorks instance; touching adapter errors, adapter-side tools / composites, face / box / tessellation caches, `state_version`, probe sizing, `set_component_state`; adding phases to a tool, reading `job_status` `server=` notes, the profile file format |
| `references/build-and-test.md` | Looking up an API signature, restoring packages, building, running Python tests, calling the server before an MCP restart, scripting COM from PowerShell or Python, testing safely, temporary geometry in an assembly; finding where a slow tool spends its time (profiling a session, benchmark) |
| `references/api-lessons-geometry.md` | Sketches (2D / 3D), sweeps, feature selection, rebuild warnings with code 1, interference / measure, probe sweeps, surface bodies, screenshots, zoom, isolating components |
| `references/api-lessons-assemblies.md` | Inserting, nesting, replacing or deleting components; face indices; mates; lightweight / suppression / configurations; large or surface-body models; saving |
| `references/api-lessons-routing.md` | Anything in the SOLIDWORKS Routing add-in: route edit mode, from-to import, connection points, fan-outs, bends, cycles, flatten and drawings, clips, coverings |
