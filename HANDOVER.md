# Handover: SolidPilot fork (harness-routing tools)

Live snapshot of 2026-12-03 (the text before the 2026-11-30 rewrite: `git show ac4f3d8:HANDOVER.md`; the
session-by-session history before the first compaction: `git show a209439:HANDOVER.md`). This file
stays project-agnostic like the code (no design, workspace, company or user names).

- What the fork added, known limits and the ranked next-improvement list: [`TODO.md`](TODO.md)
  ("Added", "Known limits", "Next improvements").
- Development rules, build steps and API lessons:
  [`.agents/skills/solidpilot-mcp-development/SKILL.md`](.agents/skills/solidpilot-mcp-development/SKILL.md).
- Decisions (one user decision, five unreviewed agent decisions): [`docs/DECISIONS.md`](docs/DECISIONS.md).
- Live test results already passed: [`HANDOVER_LOG.md`](HANDOVER_LOG.md) (archive: grep it).

## Current State

Branch `feature/sw-routing-addin`, HEAD `d62ff14` plus the uncommitted 2026-12-03 batch, with
`bin/Debug` rebuilt from it (old exe kept in `%TEMP%/sp_old_20261203`; the new exe is running):
read-only path union guard and six newly guarded file writers, `adapter_stale`, dialogs in
TIMEOUT errors; hidden components in clash checks (default on, `hidden_skipped`), the COM-free
voxel rasteriser with triangle diagnostics, grid-probe cache; `replace_component` read-back,
box cache aware of sub-assembly changes, `component_status(out_path)`, part material,
`compare_parts(detail='features')`; `get_selection` component + world point, `screenshot`
`zoomed_on`, `compact` on `check_rebuild` / `measure_curves`; `create_3d_path` sketch exit on
failure, `service_loop` / `dry_run`; branch nodes partway along a path; new adapter tool
`plan_from_route` (88 tools). Details: TODO.md "Added". The MCP adapter must be restarted to
see the new parameters and tool. SOLIDWORKS 2026 SP5.2.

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

Offline checks last run (2026-12-03): 257 pytest passing; `build.ps1` compile check and
`-Install` passed. Live (2026-12-03, new unsaved part, closed without saving): the new exe's
`/health` reports its read-only fragment and build time; `create_3d_path` with a circle
`service_loop` (1 m straight, target 1.05 m, step 8 mm, min radius 5 mm) drew 1.050000 m and
`sweep_circular` (4 mm) swept it.
`route_follow` with `reimport` + `draw` as one call runs live through `start_job` (4.5 to 19 min
per configuration on a 40-wire harness with four configurations, each run writing its
`status_path` file). A 50-wire refresh with `max_follow_move` 0.0005 ran three times on a local
copy (2026-12-01): no prompt (`answered: []`), not stopped. A stop by `max_follow_move` passed
live 2026-12-03 (after the follow step and before the re-import; HANDOVER_LOG).
Not yet exercised live: the draw path of `route_path` kink checks (`SHARP_JUNCTION`).

## Active / Blocked

### Unreviewed decisions (confirm or reverse; `docs/DECISIONS.md`)

Busy gate at 20 s; `create_3d_path` with inference, automatic relations and snaps off; the default
budgets and limits (`time_budget_s` 60, `max_paths` 24, `max_kink_deg` 15, concentric span 8 mm,
counts-only results); refuse rather than guess; adapter-side `.xlsx` reading without openpyxl.
Speed rounds 3-4 (2026-12-01): `ignore_own_route` on by default, per-body neighbour boxes, draw
without display updates. Batch of 2026-12-03: `include_hidden` default true on the five clash
tools; read-only fragment union and refusal on mismatch (`analyze_drawing` of a DWG in a
read-only location now refused); nested deletes stay refused; service-loop geometry
(`max_size_m`, station = first corner, leg used from station - 2R to + 3R); `plan_from_route`
as a new tool.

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

- an empty covering export on a route with detached stubs names `wires_without_path` (a
  connector moved 3 mm without a re-import still exported its covering: the wires keep their
  segments; build the case after a replace-import whose stubs land off the route);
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

Batch of 2026-12-03, still open (the rest passed live 2026-12-03: HANDOVER_LOG):

- Read-only guard: an exe started by hand without the variable -> `save_document` refused
  `READ_ONLY_PATHS_MISMATCH`; a modal dialog during a short TIMEOUT -> the error lists it.
- `analyze_model('mass_properties')` on two configurations with different materials
  (`materials_by_configuration`): no tool sets a material per configuration
  (`set_part_material` writes all of them); set one by hand in a scratch part.
- `compare_parts(detail='features')` after an MCP restart: a changed dimension between two files
  must come back as `dimensions_changed` (adapter fix of 2026-12-03, offline-tested).
- `get_selection` with the user picking a face / edge on a nested part, a second instance, a
  lightweight component and a tree component.
- `create_3d_path`: a failure after the sketch opened leaves no active sketch (no input found
  that throws there; see the empty-sketch bug below).

Found live 2026-12-03 (fix next):

- **`check_plan` / `route_path` dry run miss a T-branch that starts partway along a straight
  leg**: `JunctionKinks` (`SolidWorksService.RouteBends.cs`) groups end points only, so a path end
  on the inside of another path's leg (or of a route sketch line) finds no partner and is skipped
  as "a new free node": a branch leaving at 90 deg gave `sharp_junctions: 0`, no `junctions`
  entry. Fix: for an end with no end-point partner, also test the interiors of the call's
  polyline legs and the sketch's lines (distance <= NodeTolerance, strictly inside) and take
  both directions of that leg as partners. A plan read back by `plan_from_route` is not
  affected (it splits the leg at the branch).
- **`create_3d_path` returns COMPLETED with an empty sketch when SOLIDWORKS draws nothing**
  (points 1,000 km out): `length_m` 0, an empty `3DSketch<n>` left in the part, only a warning.
  Fail instead (nothing drawn) and delete the empty sketch.

### Open items (not already in TODO.md)

Routing and lengths:

- (2026-12-09, real assembly) **Dry run null reference with a wide `max_kink_deg`**: a plan whose
  branch meets a trunk at ~90 deg (a deliberate T-breakout: two wires of the branch head for
  opposite ends of the trunk) dry-runs fine at the default 15 deg (one `SHARP_JUNCTION`), but
  `check_plan(max_kink_deg=89.8 / 90 / 91)` fails in step `dry_run` and `route_follow(max_kink_deg=91)`
  in step `follow` with "Object reference not set to an instance of an object" (on a freshly
  imported route and on a drawn one). Looks like the junction bookkeeping once a near-90 deg
  junction is *accepted* (the `straightest` neighbour lookup?). Worked around: dry run over the
  execution server at the default, then `route_path(allow_sharp_junctions=True)` directly, then
  `route_covering` and `routing_status` by hand. Ideas: fix the null reference; give
  `route_follow` / `check_plan` an `allow_sharp_junctions` (or a list of accepted junctions) so a
  deliberate T needs no hand-run draw.
- (2026-12-10) **`component_status(include_mates=True)` returned `mates: []` for two sub-assembly
  components that had four mates** (a bolt sub-assembly mated by its nested washer / screw parts to
  a module, the assembly opened in its own window). The mates only showed as errors in
  `check_rebuild` after the components were moved and fixed. Likely cause: mates whose entities sit
  on a nested part of the component are not attributed to it. Idea: attribute a mate to every
  ancestor of its referenced components, and have `place_component(fixed=True)` warn when mates
  still reference the component or its children.
- (2026-12-09) **A component inserted into a sub-assembly opened in its own window does not show
  in the open top assembly** (`component_status`, `occupancy_grid`, probes) after saving the
  sub-assembly and even after `check_rebuild(rebuild=True)` of the top; re-applying the instance's
  configuration (`set_component_state(<sub>-1, referenced_configuration=<its config>)`) refreshed
  it. Idea: `insert_component` / `save_document` report "open parents may be stale" or refresh them.
- (2026-12-09) `route_bundle_lengths` `exact_set`: when a wire left out of the fit
  (`exclude_wires`) still runs through segments of the route, a bundle whose membership lacks that
  wire can lock onto a segment by coincidence of the remaining wire set (a 20 mm riser piece taken
  as a 57 mm bundle): exact matches should compare wire sets without the excluded wires on both
  sides, or report the coincidence.
- (2026-12-09, real assembly) `find_corridor` on a saved 1 mm grid returned no candidate for a
  100 mm drop through a crowded region: every attempt was rejected at the first leg ("leg 0 ...
  is 2.0 mm, the corners need 33 mm"), also with `lead` 2 mm. Worked around offline: a Euclidean
  distance transform of the grid (free clearance per voxel), slices of it and a scan for vertical
  columns with clearance >= the bundle radius over a z range. Ideas: let the voxel search start
  after a straight lead it may extend; a read-only `clearance_map` tool (slice / column scan of
  a saved grid) for planning by hand.
- (2026-12-09) `component_status` on an assembly opened in Large Design Review returned
  instance names without their parent path (`Part<1>`), so nested matches were useless; the
  window title showed `[Viewing]`. Idea: `ensure_ready` / `component_status` report the mode and
  warn that paths and edits need a normal open.

- `check_plan` dry run vs a redraw: the fan-join kink check counts the route's own drawn segments as
  the straightest continuation (`straightest: "route"`), so a plan whose first path direction at a
  fan join changed can pass `check_plan` and then fail `route_follow`'s dry run after the re-import
  (no drawn route left): the route is replaced and left undrawn. Proposal: an option to leave the
  route's own sketch out of the dry run (default when the plan replaces the route), or run
  `route_follow`'s post-import dry run before the import. Seen 2026-12-07 (kinks 16.4 / 18.5 deg
  reported as 14.1 by `check_plan`).
- `route_path(target_length / vary)`: solve one free parameter (service-loop radius, node station) for
  a target wire length (`create_3d_path(service_loop)` does it for a plain sketch; TODO.md item 9).
- Predicted wire lengths in a dry run (route segments a wire runs through plus both stubs); today the
  caller sums `dry_run` geometry with `routing_status` segments.
- `routing_status(route, as_branches=True)` and `route_path(bundles=[...])`: read a network as
  branches (stub-end start, corners, radii, wires) and draw a whole network in one call. Segments for
  routes whose wires were not routed in the session (compute from the route sketch);
  `plan_from_route` already reads a branched route sketch back into a plan.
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
- `route_follow`: the re-import without save prompts (close replaced documents without saving,
  report a blocking dialog) still waits for its live check ("Still to run live").

Clash checks and planning:

- `check_interference(clearance)`: once ran over 30 min after components moved a few mm (suspect the
  per-neighbour Measure on a surface-only or large neighbour); add a time budget. Distances come back
  null for a route cable inside a sub-assembly: report "not measured". Many-body components cost one
  Measure per body pair.
- `check_path_clearance` leaves the assembly marked modified and the temporary part file locked until
  a later call deletes it.
- `find_corridor` uses one `bend_radius` per search.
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
- `analyze_model` mode that reads surface bodies (box per face, planes); `make_routing_clip` for
  clip assemblies; `check_rebuild` could read the What's Wrong text from the dialog; sketch exit
  on exceptions in `ConnectorPins.cs` / `PathClearance.cs` (TODO.md 0e); unknown parameters on a
  successful call (TODO.md 0f).
- 2D drawings (`route_drawing`): title block from custom properties, wire colours on flat legs,
  connector blocks, dimensions instead of notes, connector tables beside their connectors, formboard
  sheet split.

## Next Steps

1. Read this file, then `TODO.md` "Next improvements" (ranked) and the skill for build and test steps.
2. Fix the two bugs under "Found live 2026-12-03" (T-branch kink check, empty `create_3d_path`
   sketch), rebuild, restart the MCP, then run what is left under "Still to run live" (the
   save-prompt check deletes and recreates a route file in the local copy: agree it with the
   user first). The `occupancy_grid` flat-face gap was not a gap (HANDOVER_LOG 2026-12-03).
3. Pick from "Open items": the service loop per path in `route_path` plans (TODO.md item 9),
   then `as_branches` + `bundles`, then `edit_sketch_entities`.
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
