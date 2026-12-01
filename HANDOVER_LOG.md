<!-- ARCHIVE ONLY: Never Read this file in full. Append short session summaries or use Grep for specific run IDs/dates. -->
# Handover log: SolidPilot fork

Earlier history: `git show a209439:HANDOVER.md` (session by session, per-session test numbers).

## 2026-11-30: live verification on SOLIDWORKS 2026 SP5.2 (read-only tools)

Passed live: `ensure_ready` attached_pid; `sw_activity` (title, CPU, ui_responding, dialogs, the
progress dialog of a long open read while it ran, PNG grab); `answer_dialog` no match (nothing
clicked); `insert_component(config)` (applied, unknown name refused with the list, none = the
file's active one); `start_job(document, auto_answer)` (unknown document refused, nothing
started); `routing_status` segments on every wire and `terminations_table` with auto matching
(by part file); `plan_probe_sizes` predicted_lengths equal to the drawn cut lengths (0.01 mm, so
cut_length includes the stubs); `check_plan` probe none and live (switches back to the route
document; 6 paths, 328 neighbours, ~4.5 min on a ~1400-component top); `occupancy_grid` +
`check_path_clearance(grid_file)` (4 paths in ms); `route_bundle_lengths` against a hand solve.
