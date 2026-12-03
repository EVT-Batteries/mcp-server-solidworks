# Handover: SolidPilot fork (harness-routing tools)

Live snapshot of 2026-12-01 (the text before the 2026-11-30 rewrite: `git show ac4f3d8:HANDOVER.md`; the
session-by-session history before the first compaction: `git show a209439:HANDOVER.md`). This file
stays project-agnostic like the code (no design, workspace, company or user names).

- What the fork added, known limits and the ranked next-improvement list: [`TODO.md`](TODO.md)
  ("Added", "Known limits", "Next improvements").
- Development rules, build steps and API lessons:
  [`.agents/skills/solidpilot-mcp-development/SKILL.md`](.agents/skills/solidpilot-mcp-development/SKILL.md).
- Decisions (one user decision, five unreviewed agent decisions): [`docs/DECISIONS.md`](docs/DECISIONS.md).
- Live test results already passed: [`HANDOVER_LOG.md`](HANDOVER_LOG.md) (archive: grep it).

## Current State

Branch `feature/sw-routing-addin`, HEAD `35988eb`, working tree clean: speed rounds 3
(`49a4a4f`: one route read per call, draw without display updates) and 4 (`5f6843f`:
per-body neighbour boxes, `ignore_own_route`, `tool_call.py`), self-wrap coverings and the
bundle check (`996989f`) are committed with the rebuilt `bin/Debug` (last exe in `ed1ed12`)
and were loaded by the restart of 2026-12-02. SOLIDWORKS 2026 SP5.2.

Tools built and live-tested (details in TODO.md "Added" and in each tool's description in
`tool-schemas.json`): routing import and drawing (`import_from_to`, `route_path`, `route_follow`,
`route_covering`, `routing_status`, `add_routing_point`, `make_routing_clip`, `flatten_route`,
`route_drawing`, `route_bundle_lengths`); per-cavity connectors (`connector_cavities`,
`add_connector_pins`); clash and planning (`check_plan`, `check_path_clearance`,
`check_interference`, `occupancy_grid`, `find_corridor`, `plan_probe_sizes`); assembly work
(`component_status`, `set_component_state`, `place_component`, `seat_on_stud`,
`insert_component`, `delete_components`, `check_rebuild`, `save_document`, `screenshot`); jobs and
monitoring (`start_job`, `job_status`, `sw_activity`, `answer_dialog`, `ensure_ready`);
infrastructure (busy gate `SOLIDWORKS_BUSY` after 20 s, timeout recovery by operation id
`GET /api/tool/result/{operationId}`, stale-instance attach `AttachPreferred` / `attachedPid`,
face cache keyed on `GetUpdateStamp()`).

Offline checks last run (2026-12-01): 175 pytest passing (contract sync, plan validation and
fillet geometry, corridor smoke test, profiler and summary); the C# sources compile with `csc` at
C# 7.3 into a scratch folder (no MSBuild run, `bin/` and `obj/` untouched).
`route_follow` with `reimport` + `draw` as one call runs live through `start_job` (4.5 to 19 min
per configuration on a 40-wire harness with four configurations, each run writing its
`status_path` file). A 50-wire refresh with `max_follow_move` 0.0005 ran three times on a local
copy (2026-12-01): no prompt (`answered: []`), not stopped. Not verified yet: a stop by
`max_follow_move` (under "Still to run live").
Not yet exercised live: the draw path of `route_path` kink checks (`SHARP_JUNCTION`).

## Active / Blocked

### Unreviewed decisions (confirm or reverse; `docs/DECISIONS.md`)

Busy gate at 20 s; `create_3d_path` with inference, automatic relations and snaps off; the default
budgets and limits (`time_budget_s` 60, `max_paths` 24, `max_kink_deg` 15, concentric span 8 mm,
counts-only results); refuse rather than guess; adapter-side `.xlsx` reading without openpyxl.
Speed rounds 3-4 (2026-12-01): `ignore_own_route` on by default, per-body neighbour boxes, draw
without display updates.

### Speed work: rounds 3 and 4 (committed)

Profiling mode (skill `references/build-and-test.md`, "Profiling a session") measured a 50-wire
`route_follow(reimport, draw)` with its harness open alone, on a local copy: 582 s, 298 s after
round 2, 131 s after round 3 (same moves, dry run, wire table byte-identical, coverings, kinks);
about 90 % of what is left is SOLIDWORKS' own drawing and import. Round 4: `check_plan` live
(8 paths, 1,559-component top, repeat call) 122 -> 63 s by per-body neighbour boxes, same
verdict; `check_plan(ignore_own_route)`; `CommandInProgress` tried and reverted (no gain);
`adapters/claude/tool_call.py` runs any tool from the working tree (skill
`references/build-and-test.md`). `routing_status(route)`
5.6-6.9 -> 1.6-1.9 s (A/B against the previous exe, same session). `check_rebuild` of a
1,559-component top: 15.8 s -> 3.4 s. What changed and what is left: TODO.md item 21; API facts
behind it: `references/api-lessons-routing.md` ("Read route sketches in bulk"). Cross-process
costs vary ~15x with what SOLIDWORKS is doing besides (a document being opened in the GUI):
benchmark in a quiet session and A/B against the old exe. Not exercised live: `check_rebuild`'s fallback walk (missing file, unloaded
for another reason than suppression) and `first_instance` on a document with problems in the
document listing. One SOLIDWORKS behaviour seen: a wire whose two ends sit on the same connector
came back `mismatched_from_pin` / `mismatched_to_pin` in two of three identical re-imports
(lengths unchanged): read `status.with_errors` after every `route_follow`. The profiling choices
are listed as unreviewed in `docs/DECISIONS.md` (2026-12-01).

### Fixed offline after the 2026-11-30 live run: recheck after an MCP restart

- `route_bundle_lengths`: refit is automatic (fixed exact bundles left 26 mm on a wire when the
  route had a segment no drawn bundle matched; the refit gives 0.05 mm).
- `routing_status(terminations_table)`: entries keep allowance / strip only, other columns via
  terminations_columns keep (every column of a wide table was copied into each entry).
- `check_plan` live: the reason names the cause (surface-only neighbours were reported as
  "interference or unswept path").
- grid probe `ignore_ends_mm`: only at free path ends (a short link between two junctions was
  skipped whole and reported not clear).
- plans stored per configuration (`{configurations: {name: plan}}`): `<file>#<name>`.

### Still to run live (they change the model: on a local copy, on a real connector move)

- an empty covering export on a route with detached stubs names `wires_without_path`;
- check `route_follow(route=<route>, plan=<plan.json>, reimport=False, draw=False, max_follow_move=0.001,
      document=<route doc title>)` on a route whose connector was moved a few mm -> stopped_by_max_follow_move
      'after the follow step', nothing drawn; `document` in the summary. With document='Nonexistent.SLDASM' ->
      ToolError "not open", no other call.
- check `route_follow(..., reimport=True, draw=True, from_to=..., cable_library=..., max_follow_move=0.001)` with a
      moved connector -> stopped 'before the re-import (nothing changed)': route unchanged (routing_status
      same route name, no coverings file rewritten).
- check Save-prompt check (C# TODO 12 + auto_answer), ONLY on the LOCAL CAD copy, with the route changed but
      unsaved (e.g. a route_path draw not saved): `start_job(tool='import_from_to', args='{"from_to":...,
      "cable_library":...,"replaces":"<route>","route_wires":false}', document='<top>', auto_answer=
      '[{"contains":"Save changes to","button":"No"},{"contains":"Save Modified Documents","button":"Don\'t Save"},
      {"contains":"Discard changes in assembly","button":"Discard changes in assembly"}]')`. Expected with the
      C# fix: no dialog at all -> answered=[], result has closed_without_saving [{document: <route>.SLDASM,
      had_unsaved_changes: true}], deleted_files includes the old route, no "still open" warning; afterwards Tools >
      Options > External References "Don't prompt to save read-only referenced documents" back to its old value;
      old route file not rewritten (deleted, not modified). If a prompt does show, answered lists the click. Watch
      with sw_activity meanwhile. Do NOT save the top. Then: a route still in edit mode is not made read-only and the result warns.

### Open items (not already in TODO.md)

Found 2026-12-02 (live use):

- **`occupancy_grid` misses most of a large flat face**: a 5 mm sheet 1.5 m long (few, large
  triangles) came out as 12 voxels in a 40 x 25 mm patch at 1 mm; only its narrow side faces
  rasterize fully. Grid probes (`check_plan(probe='grid')`, `check_path_clearance(grid_file)`)
  then pass through such sheets. Rasterize each triangle completely (e.g. subdivide to the voxel
  size, or a triangle-box overlap test), then recheck a thin plate.
- **`replace_component` reports `replaced_count: 0` and empty lists** although the instance was
  replaced: the new instance takes a new name (`<new file>-<n>`) and the read-back looks for the
  old one. Report by the old instance's transform or component id.

Routing and lengths:

- `route_path(target_length / vary)`: solve one free parameter (service-loop radius, node station) for
  a target wire length. The equal-length service loop itself is TODO.md item 9.
- `routing_status` wires: `Routing.cs` sets a wire's `segments` only when `GetRouteSegmentIDs`
  returns an array (the try / catch swallows the rest), so a wire with no path has no key, and
  `assembly_math.wires_without_path` returns None (nothing concluded) when every wire is detached.
  Always emit `segments: []` (C# one-liner, needs a rebuild).
- Predicted wire lengths in a dry run (route segments a wire runs through plus both stubs); today the
  caller sums `dry_run` geometry with `routing_status` segments.
- `routing_status(route, as_branches=True)` and `route_path(bundles=[...])`: read a network as
  branches (stub-end start, corners, radii, wires) and draw a whole network in one call. Segments for
  routes whose wires were not routed in the session (compute from the route sketch); one route per
  branch from `measure_curves(as_route=True)` on branched sketches.
- `route_path(wire_paths=...)`: SOLIDWORKS refused `SetRoutePathForWire` (code 2) for four wires left
  `mismatched_to_component` by `RouteWires` on one 12-way connector; root cause not found (from-to
  list, connector part, component library checked). Next: renumber pins in a test list or import
  those wires alone. Report `mismatched_*` wires with the component they were attached to if an API
  allows.
- `route_path` could insert lead-in points itself (rotate a sharp end toward the segment its wires
  continue into, fillet the new corner); needs the wire set per polyline. Implicit-fillet criterion:
  accept a node kink theta when the wire radius r fits in both adjacent straights (r tan(theta/2)
  each); length error 2 r tan(theta/2) - r theta stays under 0.3 mm to 45 deg at r 7.
- Fan ideas: `throat_shape` (round throat), ready-made probe list of the outer legs in the dry run;
  `converge_max_deg` has no effect on small 2 x 3 headers.
- `routing_status`: per-wire connector-end length (stub + fan-out) apart from shared segments;
  refuse or warn when the active configuration gives the route's connectors no component reference;
  a tool to copy component references to every configuration.
- Placement check per mated connector (which face of the plug sits in the header): a plug whose
  only connection point is on its mating face can sit backwards with no error anywhere.
- `route_follow`: `max_follow_move` stop before the draw;
  re-import without save prompts (close replaced documents without saving, report a blocking
  dialog); take the document title to act on instead of the front document.

Clash checks and planning:

- `check_interference(clearance)`: once ran over 30 min after components moved a few mm (suspect the
  per-neighbour Measure on a surface-only or large neighbour); add a time budget. Distances come back
  null for a route cable inside a sub-assembly: report "not measured". Many-body components cost one
  Measure per body pair.
- `check_path_clearance` leaves the assembly marked modified and the temporary part file locked until
  a later call deletes it.
- `plan_probe_sizes` creates graph nodes only at path endpoints (not mid-path branch starts);
  `find_corridor` uses one `bend_radius` per search; check whether moving nested components always
  bumps the top assembly's `GetUpdateStamp()`.
- `check_interference` / `check_path_clearance` / read-only route readers: report `marked_modified`
  or leave no modified flag; `save_document` still rewrote rebuild-only references on a large
  assembly (check `swSaveAsOptions_SaveReferenced`).
- Face cache: the first listing of a face-heavy part (93 s for 2,890 faces) is the floor; a disk cache
  keyed by path + save time would carry it across restarts. A long call's phase shows in
  `job_status` (`server=`); still missing: a watchdog that reports an open PropertyManager or modal
  dialog by itself for calls not run through `start_job(auto_answer=...)`.

Part and sketch tools:

- `edit_sketch_entities(sketch, delete=[...], move=[...])` (move points / circle centres, delete
  entities and relations) and a report of mates that reference faces a feature edit removes; moving
  holes needed a pywin32 script bound through the `SolidWorks_PID_<pid>` ROT entry.
- `component_status(configurations="all" | [names])` read-only; `screenshot_files` batch (open, shoot,
  close without saving, never closing documents open before).
- `analyze_model` mode that reads surface bodies (box per face, planes); `insert_component(config=...)`
  does not apply the configuration (use `set_component_state(referenced_configuration=...)` and read
  back); `make_routing_clip` for clip assemblies; `check_rebuild` could read the What's Wrong text from
  the dialog; `delete_components` for nested components; failed `create_3d_path` can leave the 3D
  sketch in edit mode (`SKETCH_ACTIVE`): exit the sketch on every error path or add `exit_sketch`;
  `compact` summaries for `measure_curves(include_geometry)` and `check_rebuild(recursive)`; adapter
  should warn about unknown parameters (stale adapter drops them silently) or compare its contract
  hash with the execution server's.
- Seen in use 2026-12-02: `get_selection` in an **assembly** returns a picked face with `i: -1`
  and its point in the part's own frame, but not the component it belongs to, so a user's pick
  cannot name an instance. Add the owning component's instance path
  (`SelectionMgr.GetSelectedObjectsComponent4`) and the world pick point
  (`GetSelectionPoint2`). And `screenshot`: `focus` (needed for `isolate`) replaces `zoom_box`,
  so a small region of a large assembly cannot be shown isolated and zoomed in one capture;
  let `zoom_box` win when both are given.
- Seen in use 2026-12-02: no tool reads a part's **material** (the user had to give it):
  TODO.md 0d.
- Seen in use 2026-12-02: **stale `component_status` boxes after a nested move**. Components
  moved inside a sub-assembly (sub-assembly opened alone, saved, top reopened) kept their old
  `box_mm` in the top (`box_cache: hit`) while `transform` was right: moving nested components
  does not change the top's `GetUpdateStamp()` (answers the open question under "Clash checks
  and planning"). Key the box cache on the update stamps of the sub-assemblies on the path too,
  or invalidate it when any loaded sub-assembly was saved after the cache was built.
- Seen in use 2026-12-02: **hidden components drop out of clash checks**. `occupancy_grid` left a
  hidden enclosure wall out without a word (the first grid looked open to the wall);
  `check_plan(probe='live')` and `find_corridor` hard-code `include_hidden=False`: TODO.md 0c.
  Until fixed, callers build grids with `include_hidden=True` and probe live with
  `check_path_clearance(include_hidden=True)` instead of `check_plan(probe='live')`.
- 2D drawings (`route_drawing`): title block from custom properties, wire colours on flat legs,
  connector blocks, dimensions instead of notes, connector tables beside their connectors, formboard
  sheet split.

## Next Steps

1. Read this file, then `TODO.md` "Next improvements" (ranked) and the skill for build and test steps.
2. Rebuild the execution server per the skill; commit the rebuilt `bin/Debug` files with the source.
3. Pick from "Open items": the most used by the workspace skills is the equal-length service loop
   (TODO.md item 9) / target-length solve, then `as_branches` + `bundles`, then `edit_sketch_entities`.
4. Run the offline pytest suite (contract sync) before handing over; `git grep` the fork for project,
   company and user names before every commit.

## Active Watchouts

- **The live checks above change the model: run them only on a local copy**, never on released
  CAD, and do not save the top assembly during the save-prompt check.
- **Project-agnostic**: `git grep` the fork for project, company and user names before every
  commit; commit the rebuilt `bin/Debug` files with the source. The user commits.

### API lessons worth keeping (also check the skill before re-deriving)

- Flatten: `CreateFlattenRoute(drawingOption=false)` works (returns 0; 1-4 are errors), saves the route
  assembly in the flat configuration; a drawing view must be created while the route assembly SHOWS
  the flat configuration. `GetConnectorData` finds no parent-assembly connectors: locate each wire end
  through its stub and the farthest end of that segment's flat sketch. Use a `.sldbomtbt` circuit-
  summary template with `InsertBomTable4`; notes anchor top-left.
- Routing clips: `InsertRoutePoint()` needs `RunCommand(-2 /* PmOK */, "")` after it;
  `InsertAxis2(true)` with two sketch points; `SetSystemValue3(value, 3, names)` (2 is ALL
  configurations); `ForceRebuildAll()` before reading back; switch off `swInputDimValOnCreate` (toggle
  10) around `AddDimension2`; `InsertRefPlane(8, d, ...)` plus 256 for the other side. The Routing API
  has no "route through clip": a route passes a clip when its polyline runs through the two route
  points, and SOLIDWORKS ties it only when the clip is a component of the route assembly or its
  parent. Read a clip seat from an `occupancy_grid` height map, not from a concave face.
- Component references are per configuration of the assembly holding the connectors: in a
  configuration with none, `routing_status` finds no connector and the route loses wire segment paths
  until reload. Activate the assembly that holds the route before `routing_status(route=...)` (from
  above it matches every same-reference component and reports false `detached` stubs). Lightweight
  connectors make Edit Wires drop paths: `check_rebuild(resolve_lightweight=True)` first.
- `IRouteProperty.AddCovering` stores a copy: set properties on `GetCovering()` afterwards;
  `RemoveCovering()` takes no argument. The Routing API has no Add Bends, Repair Route, Split Route or
  Fixed Length Covering. Routing's bend check covers arcs only: every node needs a planned shape.
- `EditRoute` without a checked selection opens a PropertyManager and hangs (right after
  `import_from_to`): every call site checks `Select2` (`SELECTION_FAILED`, `WRONG_DOCUMENT`).
- Re-import: no API for "Re-import From/To" (GUI command 2861); a replace-import plus redraw gives the
  same route. A route warns on every rebuild when its from-to list was rewritten after the import:
  write a list only when rows change. What's Wrong code 1 hides its text (dialog only).
- Suppressed components keep the file path of their last load (after Pack and Go they point into the
  original folder): delete unused placeholders instead of suppressing them.
- Stale instance: a closed SOLIDWORKS window can stay registered through `GetActiveObject` without a
  `SolidWorks_PID_<pid>` ROT entry; `AttachPreferred` binds the registered instance instead.
- Cross-process cost: numbers 2-6 ms per call, each COM object 20-30 ms; tessellated geometry
  (`GetTessTriangles`) beats per-face reads. A tool over the 30 s adapter timeout is recovered by
  polling the operation id (`TIMEOUT_RECOVER_WAIT`, default 1800 s).
- Fans: the first leg out of a plug holds the fan-out plus the first bend's tangent r tan(theta/2);
  `ConvergeFanLegs` sizes the fillet from the corner's own deflection. Datasheet cavity views may be
  drawn from the mating face (mirror) and some numbering is counter-clockwise: give such pins to
  `add_connector_pins` explicitly. A solid supplier mating face stops a plug at the pin tips: compare
  shoulder distance with header pocket depth.
- A connection point's `ModifyDefinition` returns false but keeps the pin ID (read back after a
  rebuild); its `GetParents` omits the point sketch.
- `check_interference` on a multi-solid Routing tube measures body to body; `IMeasure` on the component
  gave 151.5 mm for two bundles 0.04 mm apart.
