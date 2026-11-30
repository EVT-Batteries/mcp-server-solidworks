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

## Architecture

- **Adapter** `adapters/claude/server.py`: the MCP server. Each `@mcp.tool` forwards to
  `_call(tool, params)` → HTTP POST `http://localhost:5000/api/tool/execute`. It does not
  hot-reload: a new or changed tool appears only after the MCP server is restarted.
- **Execution server** `execution/solidworks/SolidworksExecution` (C#, .NET Framework 4.8, OWIN):
  `Controllers/ToolController.cs` dispatches on the tool name to `SolidWorksService` methods, a
  partial class split by family under `Services/`. All COM work runs on one STA thread. The adapter
  starts `bin/Debug/SolidworksExecution.exe` on demand (`ensure_ready`, or the next tool call).
  The STA worker takes one call at a time (`Infrastructure/StaExecutor.cs`): a call waits at most
  20 s for it, then fails with `SOLIDWORKS_BUSY` naming the call that holds it and whether the
  SolidWorks window responds; it is not queued and never runs later. `/health` answers `busy`
  within 2 s instead of blocking. This happens when SolidWorks hangs inside a COM call (a
  `Save3` that never returned, 2026-11-11): the adapter's TIMEOUT only ends the HTTP wait, while
  the call keeps running in SolidWorks. Don't retry while busy; check `/health`, and if
  `swResponding` stays false ask the user to clear or restart SolidWorks. SolidWorks writes a
  hang dump under `%LOCALAPPDATA%\SOLIDWORKS\CXPD\<session>\` and shows its own "reported an
  issue" prompt.
- **Timeouts are recovered, not reported (2026-11-25)**: the controller keeps the response of
  the last 64 calls by operation id (read-only ones too) and marks calls in progress;
  `GET /api/tool/result/{operationId}` answers `done` (with the response), `running` or
  `unknown`. When an HTTP wait ends first (`HTTP_TIMEOUT` 30 s for short tools: a
  `place_component` inside a large assembly took longer), `execution_client.call_tool` polls
  that endpoint every `RECOVER_POLL_S` for up to `TIMEOUT_RECOVER_WAIT` (default 1800 s) and
  returns the real result, marked `recovered_after_timeout_s`. It still fails (TIMEOUT, with
  the reason) on an older server (404), an unknown call (server restarted) or a call still
  running at the end of the wait.
- **Contract** `execution/solidworks/contracts/tool-schemas.json`: one entry per tool;
  `adapters/claude/tests/test_schema_contract.py` fails on any drift between it and `server.py`.
- **state_version**: every request carries it and must match the server's (`GET /api/tool/state`).
  Read-only tools return the current version; tools that change the model return version + 1 and
  call `_guard.RegisterCompleted(...)`. The version resets to 0 when the server restarts.

## Adding or changing a tool

1. **Look up every SolidWorks API you use in the installed interop assembly** before writing code
   (names and overloads that look plausible often do not exist):
   ```powershell
   $sw = [Reflection.Assembly]::LoadFrom("C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\api\redist\SolidWorks.Interop.sldworks.dll")
   $sw.GetType("SolidWorks.Interop.sldworks.ISketchManager").GetMembers() | Where-Object Name -match "3D|Spline" | ForEach-Object { "$_" }
   $c = [Reflection.Assembly]::LoadFrom("C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\api\redist\SolidWorks.Interop.swconst.dll")
   [int][Enum]::Parse($c.GetType("SolidWorks.Interop.swconst.swFeatureNameID_e"), "swFmSweep")
   ```
   Use swconst enum values as inlined `int` constants (`(int)swX_e.swY` casts are fine; never a
   swconst type at runtime: that DLL is not shipped in `bin/Debug`).
2. **C#**: put a new tool in its own partial file (`Services/SolidWorksService.<Name>.cs`) to keep
   merges with upstream simple; add `<Compile Include>` (and any new `<Reference>`, e.g.
   `System.Drawing`) to the `.csproj`; add the `case` in `ToolController.Dispatch`. Follow the
   existing method shape: duplicate check, state-version check, `EnsureConnected`, try / catch
   `COMException` → `BuildFailed(code, message)`.
3. **Contract**: add the tool to `tool-schemas.json` (description, params, output shape).
4. **Adapter**: add the `@mcp.tool` in `server.py`. The docstring is all the model sees: units
   (meters), what changes, what the result holds. Variable-length arrays are JSON strings
   (`points: str = "[]"`). Run the contract test:
   `uv run --no-project --python 3.13 --with-requirements adapters/claude/requirements.txt --with pytest python -m pytest -q adapters/claude/tests`
   (contract, HTTP client and error-passing tests).
5. **README**: tool count and the tool's line in its section.
6. **An alternative input to an existing tool** (e.g. `route_path(paths=..., fan_out=...)` next
   to `points`): search the method for every guard on the old input (`dry_run needs points`
   refused a dry run with only the new ones) and send the new parameter from the adapter only
   when it is non-empty, so an older execution server keeps working.

## Building

```powershell
$msb = "C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\MSBuild\Current\Bin\MSBuild.exe"
$sln = "<fork>\execution\solidworks\SolidworksExecution.sln"
& $msb $sln /t:Restore /p:RestorePackagesConfig=true          # once per clone (packages/ is ignored)
& $msb $sln /t:Build /p:Configuration=Debug /p:OutDir=<scratch dir>\   # compile check, server keeps running
Get-Process SolidworksExecution -ErrorAction SilentlyContinue | Stop-Process   # it locks its exe
& $msb $sln /t:Build /p:Configuration=Debug                     # into bin/Debug
```
MSBuild ships with Visual Studio Build Tools; building needs the .NET Framework 4.8 targeting
pack. The commands run from any directory. New or changed tools appear only after an MCP restart
(the adapter does not hot-reload).
After stopping it the server is down: call `ensure_ready` (or any MCP tool) before direct HTTP
calls. `bin/Debug` is tracked in git despite `.gitignore`: commit the rebuilt `.exe` / `.pdb` with
the source change (a rebuild may also refresh `SolidWorks.Interop.sldworks.dll` from the local
SolidWorks install).

## Testing before the MCP is restarted

Call the execution server directly. Fetch the version first, and do not name the helper `sp`
(a built-in PowerShell alias) or print with `Write-Output` inside it (that ends up in the return
value):
```powershell
function SwCall([string]$tool, [hashtable]$params = @{}) {
  $sv = (Invoke-RestMethod http://localhost:5000/api/tool/state).stateVersion
  $body = @{ operationId = [guid]::NewGuid().ToString(); tool = $tool; stateVersion = $sv; params = $params } | ConvertTo-Json -Depth 10
  $r = Invoke-RestMethod -Uri http://localhost:5000/api/tool/execute -Method Post -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))
  if ($r.status -ne "COMPLETED") { Write-Host "!! $tool $($r.status): $($r.error.code) $($r.error.message)" }
  $r
}
```
Results are in `$r.cadState.features` (often one JSON string).

## Testing safely

- Test new geometry tools on a **new unsaved part** (`open_new_part`, then
  `close_document(save=False)`), or on local copies. Never save over shared or released CAD;
  check the active document's title before `save_document`.
- **Verify numerically, not just "COMPLETED"**: read back what SolidWorks built. Examples: a swept
  tube's volume must equal π·r²·L for its measured path length; a polyline route's solved length
  must equal the length computed from its points (`create_3d_path` reports both); compare
  `measure_curves` / `analyze_model` before and after an edit.
- `screenshot(view=..., caption=...)` and read the PNG to inspect the result.
- After any structural change in an assembly (deleted features, moved, replaced or removed
  components) run `check_rebuild` on the top assembly: it reports every rebuild error and warning
  in every loaded sub-assembly and part, and for a broken mate the components it references.
  Fix, re-check, and only then save. Mates of a deleted component are deleted with it; mates whose
  geometry changed stay behind as errors (code 48 "broken") and must be deleted or re-made.

## SolidWorks API lessons

- **Selecting features**: `Extension.SelectByID2(name, "3DSKETCH", ...)` failed on 3D sketches
  that exist; select the `IFeature` object itself with `feature.Select2(append, mark)` (mark 4 =
  sweep path).
- **Exact sketch geometry**: wrap creation in `SketchManager.AddToDB = true` (no inference
  snapping, no automatic relations), then `ISketch.MergePoints(1e-7)` to join shared endpoints.
- **Redrawing an existing sketch**: delete its segments **and its sketch points**
  (`GetSketchPoints2`); dimensioned or related points left behind pull the new geometry onto them
  when the sketch solves, with no error.
- **3D sketch**: `Insert3DSketch(true)` enters and exits; `EditSketch()` on the selected feature
  re-enters; `CreateLine(x1,y1,z1,x2,y2,z2)`, `Create3PointArc(start, end, point on arc)`,
  `CreateSpline2(flat xyz[], true)` take model coordinates in meters.
- **Circular-profile sweep**: `FeatureManager.CreateDefinition(17 /* swFmSweep */)` as
  `ISweepFeatureData`, `CircularProfile = true`, `CircularProfileDiameter = d`, path feature
  selected with mark 4, `CreateFeature(def)`. To edit: `GetDefinition`, `AccessSelections`,
  change, `ModifyDefinition`.
- **Reading sweeps**: `ISweepFeatureData.AccessSelections` → `Path` / `Profile` (always
  `ReleaseSelectionAccess`); segment lengths `ISketchSegment.GetLength()`, edge lengths
  `ICurve.GetLength3(UMin, UMax)` from `IEdge.GetCurveParams3()`.
- **2D sketch point coordinates** are sketch-local: map them with
  `ISketch.ModelToSketchTransform.Inverse()`, then a component's `Transform2` for assembly
  coordinates. `analyze_model(sketch)` reports 2D coordinates only; use
  `measure_curves(include_geometry=True)` for 3D.
- **Deleting a body's base feature** (e.g. a sweep) deletes every feature merged into that body.
- **Inserting components**: `x/y/z` place the part's bounding-box centre; pass an identity
  `transform_json` to put the part origin on the assembly origin. A `.sldasm` is preloaded as an
  assembly (`OpenDoc6` with `swDocASSEMBLY`), so sub-assemblies insert too. Mates referencing
  deleted geometry show as errors in "What's Wrong": delete them and fix the component
  (`place_component`).
- **Nested components**: `add_mate`, `analyze_assembly(faces|edges)` and `place_component` accept
  a component inside a sub-assembly by its instance path from the active assembly
  (`Sub-1/Part-1`, as `components_flat` and `check_rebuild` print it), so a top-level mate can tie
  parts of two different sub-assemblies.
- **Face indices differ between a multi-body part and its component**: `analyze_model(faces)` on
  the part and `analyze_assembly(faces, component)` enumerate bodies in different orders when a
  part has several bodies (an imported board with its connector models), so an index read on the
  part document selects another face in the assembly. Always take mate indices from
  `analyze_assembly(faces, component=...)` and identify the face there by normal, area and point
  (component-local coordinates). Single-body parts number their faces the same in both.
- **STEP imports**: a multi-body STEP opens as an assembly; saving it to a `.sldprt` path makes a
  part, but the open document stays the import. `import_step` saves, closes the import
  (`CloseDoc`) and opens the saved part (`OpenDoc6`). Face queries on large imports (thousands of
  faces) take minutes: run them once and reuse the indices.
- **Add-mate errors**: `AddMate5` returns a mate even when it reports an error through its
  out-parameter (swAddMateError_e: 1 no error, 5 over-defined assembly, ...), and an accepted mate
  can still turn other mates into errors. `add_mate` diffs `GetWhatsWrong` before and after and
  deletes the new mate (select its feature, `DeleteSelection2`) on any problem. A second set of
  mates on a rigid sub-assembly already located by mates over-defines it even when the geometry
  agrees exactly. What's Wrong and `GetErrorCode2` both give code 1 for such a mate.
- **Lightweight components**: `IComponent2.IsSuppressed()` returned true for a lightweight part
  (one of three in a test assembly): read suppression with `GetSuppression2` only. A lightweight
  component has no bodies (`GetBodies3` empty, `GetModelDoc2` often null); `SetSuppression2(3)`
  resolves it and the other instances of its file, and can rename instances, so re-find
  components by `GetID` chain afterwards (`ResolveForGeometry`). Open an assembly lightweight or
  resolved with `GetOpenDocSpec`, `LightWeight`, `UseLightWeightDefault = false`, `OpenDoc7`;
  `GetLightWeightComponentCount` / `ResolveAllLightWeightComponents(false)` for the whole tree.
- **Interference**: `IAssemblyDoc.InterferenceDetectionManager` checks the SELECTED components
  (`IComponent2.Select4`) or the whole assembly; set its options, read `GetInterferences()`
  (`IInterference.Components`, `Volume`, `GetInterferenceBody`), then call `Done()`. Minimum
  distance: select two components, `Extension.CreateMeasure()`, `ArcOption = 1`,
  `Calculate(null)`, `Distance`; it fails on intersecting bodies.
- **Adapter errors**: the MCP SDK (v2) shows the model only the text of a `ToolError`; any other
  exception becomes "Error executing tool <name>". `server.py` wraps `mcp.tool` so every tool
  raises `ToolError`, and `ExecutionLayerError` / `CadOperationError` are `ToolError`s. New tools
  on `@mcp.tool(...)` get the wrapper on their own; add a long-running tool to `LONG_TOOLS`.
- **Moving a sub-assembly up the tree**: read its world transform (`components_flat` of a part it
  contains at identity), delete it from the old parent (its mates go with it), insert it into the
  new parent with that `transform_json`, then mate it; `check_rebuild` every assembly touched.
- **Component state**: `IComponent2.GetSuppression2` / `SetSuppression2` (swComponentSuppressionState_e:
  0 suppressed, 1 lightweight, 2 fully resolved, 3 resolved; SetSuppression2 returns
  swSuppressionError_e, 2 = ok), `Visible` (0 / 1), `ReferencedConfiguration`; all act on the
  active configuration of the assembly that holds the component. Resolving one nested component
  resolves its sub-assembly, not its siblings.
- **Mates of a component**: `IComponent2.GetMates()` returned nothing for nested and lightweight
  components; walk the `MateGroup` sub-features (mate folders included) of the active assembly
  and test each `IMate2.MateEntity(k).ReferenceComponent`. Compare components by their chain of
  `GetID()` values, not by name: a sub-assembly's own tree can name the same instance differently
  from the top (seen after Pack and Go).
- **Configurations**: `AddConfiguration3(name, comment, alt, options)` copies the active one
  (option 128 = don't activate); `ShowConfiguration2` returns false for the configuration that is
  already active; a component inserted in one configuration appears in all of them unless the
  others have `SuppressNewComponentModels`.
- **File paths**: `AddComponent5` returned null for a forward-slash path (`C:/dir/part.sldprt`)
  of a part that was not loaded; normalize with `Path.GetFullPath`.
- **Screenshots**: `IModelDoc2.SaveBMP(path, w, h)` captures the document window (it must be
  visible: activate it first); it never writes the document. The named views
  (`ShowNamedView2`) are Y-up: a Z-up model lies on its side in 'isometric', which reads as "the
  zoom framed the wrong area" when it did not (2026-11-23). `screenshot(up='z')` replaces the
  view rotation R by M·R (`IModelView.Orientation3`, settable; built with
  `IMathUtility.CreateTransform` from the 16-number array) with M taking (x, y, z) to
  (x, z, -y). A caption argument often arrives with a typed backslash-n: it is split there too.
- **Adapter-side tools and parameters** (2026-11-23): `start_job` / `job_status` (a tool run in
  an adapter thread, every HTTP wait `JOB_HTTP_TIMEOUT` through a context variable read by
  `_timeout_for`) and `routing_status(csv_path, compare_to, csv_note)` (the wire table written
  from `_call_raw`) never reach the execution server as such; `tool-schemas.json` lists them
  marked ADAPTER-SIDE so the contract test still covers them. Tests without SolidWorks:
  `tests/test_adapter_helpers.py`. A FAILED response's `cadState.features` (the per-item
  reasons) is appended to the error text, cut to `FAILED_DETAILS_MAX`.
- **Routing (SOLIDWORKS Routing add-in, `Services/SolidWorksService.Routing.cs`)**: interop
  `SolidWorks.Interop.SWRoutingLib` is referenced with `EmbedInteropTypes=True` (no extra DLL in
  `bin/Debug`); use its interfaces (`IRouteManager`, `IElectricalRoute`, `IWire`, `IAutoRoute`,
  `IRoutingComponentManager`), inline its enums. API help: `api\routingapi.chm` (and
  `sldworksapi.chm`) decompile with `hh.exe -decompile <outdir> <file>.chm` run from a folder
  without spaces. Lessons (2026-11-11):
  - `IAssemblyDoc.GetRouteManager()` is null when the add-in is not loaded. Routing
    PropertyManager pages (Route Properties after `StartRoute`, the pages after
    `ImportFromToList`) are accepted with `ISldWorks.RunCommand(-2 /* swCommands_PmOK */, "")`.
  - `AddToRoute`, `GetAutoRoute` and drawing in the route sketch need route edit mode: select
    the route feature (`Route1`, type `FabricatedRoute`; skip the `Route Parts` FtrFolder) via
    `IComponent2.FirstFeature` walk, `IRouteManager.EditRoute()`; leave with `ExitRoute()` +
    `IAssemblyDoc.EditAssembly()`. The route sub-assembly sits at the identity, so route-sketch
    coordinates are top-assembly coordinates.
  - Wires, cut lengths and route properties (`IRouteManager.GetElectricalRoute`) are readable
    only while the route component is edited: select it, `EditAssembly()`, read,
    `EditAssembly()` again. `RouteWires()` the same way.
  - `ImportFromToList` returns false (GUI: "Some header definition(s) are not specified")
    while any from-to header definition is empty; SOLIDWORKS does not keep them (a fresh
    install and even each session drops Cable / Core / Other): fill the empty ones with
    `IRoutingSettings.SetFromToListHeaderDefinitions` before every import. It always creates a
    NEW route sub-assembly (`Harness_<n>`), also with existing connectors (diff the route
    sub-assemblies before/after). With connectors already placed, their `ComponentReference`
    matches the list's From/To Ref and no component library is needed.
  - `InsertConnectionPoint` needs the exit face (mark 1) and a sketch point (mark 1);
    `InsertRoutePoint` with only a sketch point selected creates nothing (opens its dialog).
    Without the Routing add-in loaded `InsertConnectionPoint` returns false and creates nothing,
    with no error (2026-11-23: looked like a geometry problem; the add-in had not loaded in a new
    SolidWorks session): `add_connector_pins` checks `GetAddInObject(Routing CLSID)` first and
    fails with `ROUTING_NOT_LOADED`. A point on an annular end face (the centre in the hole) works
    once the add-in is loaded.
  - A one-pin `fan_out` (2026-11-23): `SmoothFanLegs` put the join on the leg's last bend, whose
    vertex the fillet removes, so a bundle started there failed `END_NOT_ON_ROUTE`; a single used
    cavity now gets its leg extended 3 mm straight past the last point (`single_cavity` in the
    fan report).
  - `IWire.GetRouteErrors` reports `violates_bend_radius` against the wire library's
    `MinBendRadius`, for the innermost wire of the bundle: an arc of exactly the minimum radius
    is flagged (2026-11-12). Sharp corners where bundles meet at a breakout or a stub end are not:
    a node of the route sketch is not an arc, so a wire turning there at any angle (90 deg and
    more seen) routes with no error. `Services/SolidWorksService.RouteBends.cs` computes each
    wire's kink at every node of its path from `IWire.GetRouteSegmentIDs` and
    `IElectricalRoute.GetSketchSegments(id)` (chain each segment's lines / arcs by end points;
    two segments of the wire sharing a terminal point = a node; the segment ids are not
    ordered along the wire, so match by points), and `route_path` checks the same before
    drawing (`SHARP_JUNCTION`).
  - Coverings (2026-11-16, `SolidWorksService.RouteCovering.cs`): `IRouteProperty.CreateCovering`
    then `AddCovering(cov)` attaches a copy; set Name / PartNumber / OuterDiameter / Color on
    `GetCovering()` after adding (set before, OuterDiameter read back 0). `RemoveCovering()` has no
    argument and returns void. Whole segments only: Split Route, Fixed Length Covering, Add Bends
    and Repair Route are not in the Routing API. `AddCovering` / `RemoveCovering` do not set
    SOLIDWORKS' dirty flag (`GetSaveFlag`) on the route sub-assembly, so `save_document` on the
    parent skipped saving coverings (`saved_references: 0`) until `RouteCovering` called
    `IModelDoc2.SetSaveFlag()` on the route document (2026-11-19).
  - Closed cycles in `3DSketch1` (2026-11-19): SOLIDWORKS Routing's `ExitRoute()` / `RouteWires()`
    solver hangs indefinitely at 100% CPU when the 3D route sketch contains a closed loop (e.g.
    two local Y-fillet branches plus a straight backbone bar sharing the same vertices).
    `RouteCycles` in `SolidWorksService.RouteBends.cs` checks the endpoint graph before drawing
    and refuses cyclic sketches with `ROUTE_CYCLE` (and reports `cycles` / `cycle_count` in
    `dry_run`).
  - Lightweight configuration switches (2026-11-19): switching lightweight nested components
    directly to another configuration (`ReferencedConfiguration`) in a large assembly can fail to
    apply the configuration on the first pass and let mates against still-lightweight neighbours
    drift. Resolve all lightweight components first (`check_rebuild(resolve_lightweight=True)`).
  - Lightweight connectors (large-assembly mode keeps 1000+ components lightweight even with
    `OpenDoc7` LightWeight false) cannot be resolved by the wires' Component Reference: Edit Wires
    shows "'From' or 'To' component was not found" and the wire paths are lost (magenta). Resolve
    every component before reading or editing routes.
  - First real harnesses (2026-11-12): `ImportFromToList` also returns false when row 1 of the
    list holds text or a Pin cell is empty (an empty Partno is fine, but that connector gets no
    stub: `AddToRoute` its CPoint). `SetFromToListHeaderDefinitions` never keeps "other" and the
    import does not need it. The route sketch is under-constrained: `AddToRoute` / new geometry
    lets the solver move earlier points by a few um, so `route_path` snaps its end points onto the
    current sketch points and merges at 10 um. The import writes `Harness_<n>-<asm>.SLDASM` plus
    its fromToList / segmentList XML next to the assembly at once; a failed import still uses
    up a number, and a deleted route leaves its files behind (delete them).
- **Surface bodies and large models (2026-11-12)**: sheet bodies (an assembly saved as part with
  "exterior faces") are invisible to `GetBodies2(swSolidBody)`, face / edge queries and
  interference detection; `analyze_model('geometry')` now reports `surface_bodies` and the part
  box (`IPartDoc.GetPartBox(true)`, surfaces included). `ReplaceComponents2` re-attaches mates
  only to matching geometry, so a re-imported model breaks them; `IPartDoc.InsertPart3` (solids
  1, break link 512) adds bodies to the existing file instead, and hidden sheet bodies keep
  carrying mates. Save-as-part geometry is the user preference `swSaveAssemblyAsPartOptions`
  (201; `swSaveAsmAsPartOptions_e` 1 all components, 2 exterior components, 3 exterior faces).
  A replaced instance is renamed after the new file (and may be renumbered). Per-component COM
  loops over a 1000-component assembly (mates of every match, or faces of a 9000-face part) run
  for many minutes: name components, and stop the execution server to abort a read-only call.
  An "exterior components" save keeps every face of each visible component (9,418 faces against
  ~840 for the "exterior faces" skin of the same model: the view lags), and FeatureWorks offers
  feature recognition when the user opens it (answer No). Its bodies are one `BaseBody` feature
  each, so internal bodies can be deleted or suppressed one by one (`analyze_model('bodies')` now
  gives each body's box and lists the sheet bodies, which show which components are visible).
  Suppression is per configuration, but body visibility (`IBody2.HideBody`) is shared by all
  configurations. Deleting features does not shrink the file on a plain save, and a second
  configuration adds to it. `set_component_state` reports mates per changed component after the
  change: over 15 min for 16 instances in a 1,112-component assembly, hence `include_mates=False`.
- **Measure and multi-body components (2026-11-12)**: `IMeasure` on two selected components
  sizes only part of a multi-body component (a Routing tube has one body per segment: 151.5 mm
  reported for a 0.04 mm gap). Measure body to body (`GetBodies3` + `IBody2.Select2`) and keep
  the minimum. A modal dialog from another add-in (SOLIDWORKS CAM on saving an assembly with
  lightweight components) blocks a call with 0 % CPU and `swResponding` true: ask the user to
  look at the SolidWorks window.
- **Saving (2026-11-12)**: `IModelDoc2.Save3` of an assembly does not write its modified
  references (route sub-assemblies, connector parts after a routing import, components rebuilt
  or resolved by checks); on an unmodified document it still rewrites the file. `save_document`
  therefore saves the modified open documents among the assembly's components first
  (`ISldWorks.GetDocuments` + `GetSaveFlag`, parts before assemblies, only under
  `reference_root`, virtual `\VC~~\` documents skipped), skips unmodified documents unless
  `force`, and reports `unsaved_open_documents`. Paths matching a fragment of the env variable
  `SOLIDPILOT_READONLY_PATHS` (inherited from the adapter) are refused. Inside the C# server,
  `Environment` is ambiguous with `SolidWorks.Interop.sldworks.Environment`: write
  `System.Environment`.

- **Large assemblies, view and side effects (2026-11-13)**:
  - **Rebuilds**: `ForceRebuild3(false)` on a top assembly rebuilds every level and marks every
    loaded reference modified, so the next save rewrote ~140 unchanged files (200 MB).
    `EditRebuild3` rebuilds only what is out of date: use it unless asked to force.
  - **Instance paths**: `IComponent2.Name2` of a nested component carries its parent path. Find
    `A-1/B-1` by walking down `GetComponents(true)` / `GetChildren()` comparing the last segment.
    Building `ComponentPath` for all ~1000 components took ~15 s per lookup.
  - **`ViewZoomTo2`** takes the zoom rectangle in VIEW coordinates (the frame of
    `IModelView.Orientation3`, row vectors: v = p·R), not model-space box corners. The scale it
    sets is right, but the centre depends on the pan before it: after a zoom to fit of a large
    assembly the box landed 135 px right of centre in a 1920 px view. Measure instead of trusting
    it: `IModelView.Transform` maps model to window pixels (rotation with y down, translation in
    px, scale in px/m: px = (p·R)·s + t) and `GetClientRect(GetViewHWndx64())` gives the
    graphics area (= the `SaveBMP` size); shift the rectangle by the pixel error / s and zoom
    again (one pass converges). `ViewZoomToSelection` frames nested components poorly too.
  - **Isolating components**: setting `IComponent2.Visible = 0` on leaf components of lightweight
    sub-assemblies did not show in the capture. Setting `Visible = 1` afterwards also un-hid parts
    that the sub-assemblies' display states had hidden. Use `IAssemblyDoc.Isolate()` on the
    selection (`SetIsolateVisibility(0)` = hide the rest) and `ExitIsolate()`. Isolate hides
    components, not sketches: the 3D sketches of route sub-assemblies stay as stray lines. Switch
    `SetUserPreferenceToggle(196 swDisplaySketches / 195 swDisplayCurves, false)` for the capture
    and restore them.
  - **COM from a script**: PowerShell 7 has no `Marshal.GetActiveObject`, and late-bound calls on
    SolidWorks fail (`TYPE_E_ELEMENTNOTFOUND`). For a quick API experiment, compile a small C#
    class with `Add-Type` in Windows PowerShell 5.1 (`powershell.exe -STA`), loading
    `SolidWorks.Interop.sldworks.dll` from the SolidWorks install first (`Assembly.LoadFrom`
    before `Add-Type -ReferencedAssemblies`, or the type fails to load; warnings are errors).
    Routing interfaces (`IWire`, `IElectricalRoute`, `swWireRouteError_e`,
    `swSetRoutePathForWireErrorType_e`) are in `SolidWorks.Interop.SWRoutingLib.dll`.
  - **Route checks must test the real failure, not a proxy**: `route_path`'s loose-end check
    first refused any new end within 20 mm of a route point, which blocked a normal 7.5 mm
    bundle between two breakouts. The failure it guards against is an end on a corner a fillet
    removed: test against the arcs' tangent intersections (`FilletCornersOf`).
  - **`IWire.SetRoutePathForWire(segment ids)`** returns 0 on success, 2 (failed) when
    SOLIDWORKS rejects the path. It refused every wire whose end was itself
    `mismatched_to_component` (a wire attached to the wrong connector after `RouteWires`), even
    with the exact segments of a correctly routed twin; it is not a fix for that case.
  - **Replacing a route**: `import_from_to(replaces=...)` cannot delete a route that is still
    being edited (a failed `route_path` leaves it open): call `route_path(points='[]',
    exit_route=True, route_wires=False)` first. A route assembly SOLIDWORKS still holds may
    survive the file deletion: check `git status` for leftovers.
  - **Saving a large top assembly** writes rebuild-only changes into many references
    (bolts, valves, other harnesses), even with `save_document(documents=[...])`. Close
    everything without saving afterwards, restore those files from version control, and
    reopen to confirm a clean rebuild.
  - **Closing a referenced document**: `CloseDoc` on a part that an open assembly references
    keeps the part in memory with its unsaved changes; reopening it shows them, and saving the
    assembly would write them. To discard test changes, close the assembly without saving too.
  - **Leaving route edit** (`ExitRoute`) makes SOLIDWORKS rewrite the route's
    `-segmentList.xml` (renumbered jog-point IDs) on disk at once. For read-only work, read the
    route sketch through the route component instead: walk its features (and sub-features) for
    the `3DProfileFeature` and take `GetSpecificFeature2()` as `ISketch`. Its coordinates are top
    coordinates, since the route sits at the identity.
  - **Temporary geometry in an assembly** (`check_path_clearance`):
    1. `NewDocument(part template)`, build, `SaveAs3` to `%TEMP%`.
    2. Activate the assembly, `AddComponent5`, then set `Transform2` to the identity (x/y/z only
       centre the bounding box).
    3. Check, then `Select4` + `Extension.DeleteSelection2(0)` and `CloseDoc`.

    The file stays locked until SOLIDWORKS releases the model (delete leftovers on the next
    call), and the assembly stays marked modified.
  - **Exit faces**: terminal tips and ribs often stand a fraction of a mm proud of a connector's
    rear face. Pick the largest planar face within ~1 mm of the outermost one along the exit
    direction, not the outermost face.
- **Connection points per pin (2026-11-14)**: `IFeatureManager.InsertConnectionPoint`'s string
  arguments are the ribbon-cable schematic pin and pipe specification, not the electrical pin.
  The pin is `IConnectionPointFeatureData.ElectricalPinID` (and `PortID`), set on
  `feature.GetDefinition()` then `feature.ModifyDefinition(def, doc, null)`: it returned false
  every time, yet the value was kept (read it back after a rebuild). `Location` / `Direction`
  are `double[]` in part coordinates. A connection point's `GetParents()` did not list its
  point sketch. Face loops: `IFace2.GetLoops()` -> `ILoop2.IsOuter()` / `GetEdges()`;
  `IEdge.GetCurveParams3()` (`CurveParamData.StartPoint` / `EndPoint`) and
  `ICurve.GetTessPts(chord, length, start, end)`; full circles from `ICurve.CircleParams`.
- **Testing a new parameter before the MCP restart**: the running adapter drops parameters it
  does not know without an error (the call succeeds without them). Call the execution server
  directly (`SwCall` above) until the MCP is restarted. Adapter-side code can be run before the
  restart too: import `server` from `adapters/claude` in a Python process (same requirements),
  set `server._state_version = server.get_state()` and call `server._TOOL_FUNCS[name](**kwargs)`.
- **Adapter-side composites and summaries (2026-11-25)**: `route_follow`, `seat_on_stud`, the
  world placement of `place_component` and the filters / compact modes (`analyze_assembly`
  face filters, `check_interference(group_by_pair)`, `component_status(fields)`, `compact` on
  `set_component_state` / `import_from_to` / `route_covering` / `routing_status`,
  `check_path_clearance(frame_component)`) call the execution server through `_call_json` and
  reshape the payload with `_text_with`; their pure parts (transforms, face filters, stud
  seating, plan following) live in `adapters/claude/assembly_math.py`, tested without
  SolidWorks in `tests/test_assembly_math.py`. A multi-step client script that keeps recurring
  in project work (re-import + move plan ends + redraw, per-configuration placement) belongs
  here as one tool with a short summary: each round trip of a long JSON result costs tokens.
  Lessons behind them:
  - A FIXED component of a multi-configuration sub-assembly keeps one position per
    configuration: a move made in one configuration reverted when another configuration
    rebuilt. Set it in every configuration that shows it, then read each back.
  - A Routing stub is drawn where its connection point was at the from-to import and does not
    follow the connector afterwards (no error anywhere). `routing_status(check_stubs)` compares
    each used connection point with the route sketch's points (mapped by the route component's
    transform, so a nested route works too).
  - `analyze_assembly(faces)` on a part with thousands of faces (a contactor model: 2,890)
    takes minutes: filter in the adapter, and cache what a script needs.
- **COM cost is per object, not per call (measured 2026-11-25, large assembly open)**: a call
  returning numbers costs 2-6 ms (`RevisionNumber`, `GetTitle`, `IFace2.GetBox`, `GetArea`), but
  every COM object handed across processes costs ~20-30 ms (`IGetSurface` 23 ms; listing the
  2,890 faces of one part with `IBody2.GetFaces` took 93 s; a full face record in assembly
  context ~195 ms). Probe: a C# class compiled with `Add-Type` in Windows PowerShell 5.1 (-STA)
  timing loops of single calls. So minimise objects, and reuse them:
  `analyze_assembly(faces)` keeps a face cache per (file, referenced configuration), checked
  against `IModelDoc2.GetUpdateStamp()` (`Services/SolidWorksService.FaceCache.cs`): a miss lists
  the faces and their boxes once, full records are built only for the faces a query reaches
  (`prefilter` {near, within, frame, kind, radius_min / max}, sent by the adapter's face filters
  and `seat_on_stud`) and kept; any instance of the same file then answers without per-face COM
  calls. The result reports `face_cache` {status hit / listed, list_s, records_built}.
- **Tessellation in few COM calls (`Services/SolidWorksService.Occupancy.cs`)**:
  `IComponent2.GetTessTriangles` (lightweight only, per the API help),
  `IPartDoc.GetTessTriangles` (one call per file when active configuration matches), and
  `IFace2.GetTessTriangles` per solid/sheet body face as fallback; `ITessellation` is per-vertex
  and too slow across processes. `occupancy_grid` infers the triangle frame against `GetBox` and
  caches triangles per `(file, configuration)` against `GetUpdateStamp()`, while
  `component_status(region=...)` shares the per-assembly box cache.
- **Sized probes, corridor search and draw timings**:
  - Size probes like the drawn route with `plan_probe_sizes(route, plan, covering_rule)` and pass
    its output to `check_path_clearance(paths_file=...)` (auto-batched at `max_paths`).
  - Use `find_corridor` over `occupancy_grid` (or a saved `grid_file`) to propose
    bend-radius-feasible polylines before probing.
  - `route_follow` returns per-step `timings_s` to isolate slow draws vs imports/status.
- **Session-PID cache invalidation & face liveness (2026-11-26)**: static COM/geometry caches
  (`_faceCache`, `_boxCache`, `_tessCache`) persist in `SolidworksExecution.exe` even when
  `SLDWORKS.EXE` restarts. `SyncCachesToSwPid` clears all three caches whenever the attached
  SolidWorks process ID changes, and `ComponentFacesCached` probes `e.Faces[0].Face.GetBox()` on a
  cache hit so stale COM face handles from a closed/reopened document are dropped and re-listed.
- **Auto-resolving on configuration switch (2026-11-26)**: `set_component_state` automatically
  calls `ResolveForGeometry` (by `ComponentIdChain`) before setting `ReferencedConfiguration` when
  target suppression is not suppressed/lightweight, reporting `auto_resolved` and
  `resolved_from_lightweight`.
- **Warnings with code 1 (2026-11-30)**: What's Wrong and `IFeature.GetErrorCode2` give code 1
  ("unknown") for a route (`FabricatedRoute`) warning; the reason is only in the What's Wrong
  dialog, which `RunCommand(809)` did not open for a warnings-only document. `check_rebuild`
  lists the sub-features of such an item (`GetFirstSubFeature` / `GetNextSubFeature`, sketch
  status and relation counts) and gives a route hint; the usual cause is a from-to file rewritten
  after the import (no API re-import: replace-import and redraw). `routing_status(from_to=...)`
  compares the list with the route's `<route file>-fromToList.xml` (the import's copy; its
  modification time stands in for the import date, the real source path and date sit inside
  the route assembly), and `route_follow(reimport=True, draw=True)` refreshes in one call.
- **Deleting components (2026-11-30)**: `IComponent2.Select4(append, null, false)` for each, then
  `IModelDocExtension.DeleteSelection2(0)`; works on suppressed components, deletes their mates,
  removes them from every configuration. Only components of the active assembly itself (a nested
  one belongs to its sub-assembly document).

## Committing

A change is committed as one unit: the source, contract, adapter, README and the rebuilt
`bin/Debug` files (the tracked build must match the source). When to commit and how the message
is written follow the rules of the project that uses this repository.
