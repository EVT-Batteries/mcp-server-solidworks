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
