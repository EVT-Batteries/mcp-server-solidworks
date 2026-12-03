# Decisions: SolidPilot fork

Moved verbatim out of `HANDOVER.md` on 2026-11-30. Append new decisions with their date and who
took them; a decision the agent took without the user stays under "Unreviewed" until confirmed.

| Date | Decision | By |
|---|---|---|
| 2026-11-18 | No SOLIDWORKS 2D flatten for harness drawings for now: `CreateFlattenRoute(drawingOption=true)` throws before the first table when connectors belong to the parent assembly, and moving the connectors into the route sub-assembly did not help (no API parameter for the 2022+ "external connectors" option). 2D drawings come from the ECAD layout, built from the 3D route data. `flatten_route` / `route_drawing` stay as tools (flat-vs-3D length check, quick drawing). | user |

Unreviewed (taken by the agent without the user; confirm or reverse):

- Busy gate: a call that cannot start within 20 s fails with `SOLIDWORKS_BUSY`.
- `create_3d_path` draws with sketch inference, automatic relations and snaps off.
- Defaults: `check_interference` / `component_status` `time_budget_s` 60; `check_path_clearance`
  `max_paths` 24; `route_path` / `routing_status` `max_kink_deg` 15; concentric span 8 mm;
  counts-only results by default for `check_rebuild`, `save_document`, `routing_status`.
- `check_path_clearance` and `route_path` refuse rather than guess (`SELECTION_FAILED`,
  `WRONG_DOCUMENT`, `END_NOT_ON_ROUTE`, `SHARP_JUNCTION`, `INVALID_PARAMETER` above `max_paths`).
- Adapter-side `.xlsx` reading with the standard library (no openpyxl dependency).
- 2026-12-01, phases / activity / profiling: profiling is asked per request (`profile: true`,
  sent when the adapter has `SOLIDPILOT_PROFILE=1`), so the execution server needs no setting;
  profile files go to `<TEMP>/solidpilot_profile` by default (outside the repository, since they
  hold component and route names); `job_status` (RUNNING) and `sw_activity` read the execution
  server's `GET /api/tool/activity` (they never called the server before; the endpoint never
  touches the SolidWorks worker); `waiting_on_dialog` reports "open N s (first seen ...)"
  instead of "since N s", and a prompt of the same kind that comes back counts from its new
  start; no SOLIDWORKS event sink in the out-of-process server (TODO.md item 21).
- 2026-12-01, speed rounds 3-4: `check_plan(probe='live')` ignores the route's own drawn cable by
  default (`ignore_own_route=True`, its hits stay in `ignored_hits`); `check_interference`
  finds neighbours by the boxes of a multi-body target's solid bodies (falls back to the
  component box when a body box is not inside it); `route_path` draws with
  `DisplayWhenAdded` / `EnableGraphicsUpdate` off and redraws the view once after (gain
  unproven beyond ~10-20 %); `ISldWorks.CommandInProgress` not used (no measurable gain).
- 2026-12-03, clash checks: `include_hidden` defaults to true on `occupancy_grid`,
  `check_path_clearance`, `check_interference`, `check_plan` and `find_corridor` (a hidden part
  is still there); display-only readers keep false. A whole-assembly `check_interference` now
  passes `IgnoreHiddenBodies=false` and may be slower.
- 2026-12-03, read-only paths: the save guard uses the union of the exe's fragments and the
  adapter's (sent with every request); the adapter refuses a file-writing call when the exe
  lacks one of its fragments (or `/health` is unreadable) and never restarts the exe itself;
  `check_path_clearance`'s probe part (saved under `%TEMP%`) is not guarded; `analyze_drawing`
  of a DWG inside a read-only location is now refused (its DXF export goes next to the source).
- 2026-12-03, `adapter_stale` hashes the contract and every `adapters/claude/*.py` (tests
  excluded), size and modified time first.
- 2026-12-03, `delete_components` keeps refusing nested components (deleting from the top would
  edit the sub-assembly in context and may open a blocking dialog); the error names the parent
  file and the inner path.
- 2026-12-03, `get_selection` stays read-only: a lightweight component is not resolved (its
  index stays -1 with `index_note`); the edge match is limited to 30 s.
- 2026-12-03, `replace_component` matches replaced instances by component ID, then name, then
  nearest transform; the box cache records each sub-assembly's open-document update stamp and
  file write time.
- 2026-12-03, service loop: `max_size_m` limits the loop's extent across the leg; `station_m` is
  the distance to the loop's first corner; a circle loop takes the leg from station - 2R to
  station + 3R (a shallow jog brings the route back onto the leg); `min_radius_m` defaults to
  `bend_radius`; the solver lives in the adapter (`service_loop.py`), not in C#.
- 2026-12-03, `plan_from_route` is a new adapter tool reading `measure_curves(include_geometry)`
  (`as_route` returns only the first chain of a branched sketch); it refuses a file with several
  instances; a split path is sized by its thickest piece; `compare_parts` matches features by
  name (a rename shows as removed + added).
