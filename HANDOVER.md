# Handover: SolidPilot fork (harness-routing tools)

Compacted 2026-11-30 from 575 lines. Full pre-compaction text (session-by-session history, per-session
test numbers): `git show a209439:HANDOVER.md`.

What the fork added, known limits and the ranked next-improvement list: [`TODO.md`](TODO.md)
("Added", "Known limits", "Next improvements"). Development rules, build steps and API lessons:
[`.agents/skills/solidpilot-mcp-development/SKILL.md`](.agents/skills/solidpilot-mcp-development/SKILL.md).
This file holds only the current state, decisions, open items not yet in TODO.md and resume pointers.

## Current state

Tools built and live-tested (details in TODO.md "Added" and in each tool's description in
`tool-schemas.json`):

- Routing import and drawing: `import_from_to(replaces, configurations)`, `route_path` (`dry_run`,
  `paths`, `fan_out` with smooth / turn / concentric / converge legs, kink limits, `wire_paths`),
  `route_follow` (re-route after a mechanical change; `reimport` + `draw`), `route_covering`,
  `routing_status` (segments, stubs, terminations, kinks, `from_to_check`), `add_routing_point`,
  `make_routing_clip`, `flatten_route`, `route_drawing`.
- Per-cavity connectors: `connector_cavities` (read-only), `add_connector_pins`.
- Clash and planning: `check_path_clearance`, `check_interference` (multi-body, surface-only
  warnings), `occupancy_grid`, `find_corridor`, `plan_probe_sizes`.
- Assembly work: `component_status` (region filter, box cache), `set_component_state`,
  `place_component(world_transform | world_offset, configurations)`, `seat_on_stud`,
  `delete_components`, `check_rebuild` (sub-features, route hints), `save_document(documents=[...])`,
  `screenshot(focus, isolate)`.
- Infrastructure: busy gate (`SOLIDWORKS_BUSY` after 20 s), timeout recovery by operation id
  (`GET /api/tool/result/{operationId}`), stale-instance attach (`AttachPreferred`, `attachedPid`),
  face cache keyed on `GetUpdateStamp()`.

Offline checks last run: 43 pytest passing (contract sync for 81 tools, corridor smoke test).
Not yet exercised live: `route_follow` with `reimport` / `draw` as one call (its steps are the tools
the replaced client drivers called), the draw path of `route_path` kink checks (`SHARP_JUNCTION`).

## Decisions

| Date | Decision | By |
|---|---|---|
| 2026-11-18 | No SOLIDWORKS 2D flatten for harness drawings for now: `CreateFlattenRoute(drawingOption=true)` throws before the first table when connectors belong to the parent assembly, and moving the connectors into the route sub-assembly did not help (no API parameter for the 2022+ "external connectors" option). 2D drawings come from the ECAD layout, built from the 3D route data. `flatten_route` / `route_drawing` stay as tools (flat-vs-3D length check, quick drawing). | user |

Unreviewed (taken by the agent without the user; confirm or reverse):

- Busy gate: a call that cannot start within 20 s fails with `SOLIDWORKS_BUSY`.
- `create_3d_path` draws with sketch inference, automatic relations and snaps off.
- Defaults: `check_interference` / `component_status` budgets (`time_budget_s` 60, `max_paths` 24,
  `max_kink_deg` 15, concentric span 8 mm); counts-only results by default for `check_rebuild`,
  `save_document`, `routing_status`.
- `check_path_clearance` and `route_path` refuse rather than guess (`SELECTION_FAILED`,
  `WRONG_DOCUMENT`, `END_NOT_ON_ROUTE`, `SHARP_JUNCTION`, `INVALID_PARAMETER` above `max_paths`).
- Adapter-side `.xlsx` reading with the standard library (no openpyxl dependency).

## Open items (not already in TODO.md)

Routing and lengths:

- `route_path(target_length / vary)`: solve one free parameter (service-loop radius, node station) for
  a target wire length. Proposal for equal-length service loops: optional `service_loop`
  `{after_point, station_m, turn_toward, step, target_length_m, min_radius_m}`: a flat full circle
  (square of side 2R, corners rounded 0.95 R) on one leg, R bisected on the theoretical filleted-
  polyline length (about 6.9 m of route per m of R), drawn once, solved length checked; error when R
  falls below `min_radius_m`. Test: 1 m straight route with a loop for 1.05 m to 1e-6, no two
  non-adjacent segments closer than `step`.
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
- `route_covering(export)`: say why a list is empty; placement check per mated connector (which face
  of the plug sits in the header).
- `route_follow`: validate the plan before the import; `max_follow_move` stop before the draw;
  re-import without save prompts (close replaced documents without saving, report a blocking
  dialog); take the document title to act on instead of the front document.

Clash checks and planning:

- `check_interference(clearance)`: once ran over 30 min after components moved a few mm (suspect the
  per-neighbour Measure on a surface-only or large neighbour); add a time budget. Distances come back
  null for a route cable inside a sub-assembly: report "not measured". Many-body components cost one
  Measure per body pair.
- `check_path_clearance` leaves the assembly marked modified and the temporary part file locked until
  a later call deletes it; a path with a sweep that fails is listed in `unswept_paths`.
- `plan_probe_sizes` creates graph nodes only at path endpoints (not mid-path branch starts);
  `find_corridor` uses one `bend_radius` per search; check whether moving nested components always
  bumps the top assembly's `GetUpdateStamp()`.
- `check_interference` / `check_path_clearance` / read-only route readers: report `marked_modified`
  or leave no modified flag; `save_document` still rewrote rebuild-only references on a large
  assembly (check `swSaveAsOptions_SaveReferenced`).
- Face cache: the first listing of a face-heavy part (93 s for 2,890 faces) is the floor; a disk cache
  keyed by path + save time would carry it across restarts. Monitor a long call with a watchdog that
  reports an open PropertyManager or modal dialog (the MCP `screenshot` queues behind it).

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
- 2D drawings (`route_drawing`): title block from custom properties, wire colours on flat legs,
  connector blocks, dimensions instead of notes, connector tables beside their connectors, formboard
  sheet split.

## Lessons worth keeping (also check the skill before re-deriving)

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

## Resume

1. Read this file, then `TODO.md` "Next improvements" (ranked) and the skill for build and test steps.
2. Rebuild the execution server per the skill; commit the rebuilt `bin/Debug` files with the source.
3. Pick from "Open items": the most used by the workspace skills is the equal-length service loop /
   target-length solve, then `as_branches` + `bundles`, then `edit_sketch_entities`.
4. Run the offline pytest suite (contract sync) before handing over; `git grep` the fork for project,
   company and user names before every commit.
