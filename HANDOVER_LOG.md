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

## 2026-12-03: `occupancy_grid` "flat-face gap" was not a gap

Reported 2026-12-02: a "5 mm sheet 1.5 m long" came out as 12 voxels in a 40 x 25 mm patch at
1 mm. Live on the new exe (local copy of a ~1,560-component top): the sheet's box is 5 mm deep,
but the part is a 2 mm stamped sheet with channels (faces 2 mm apart, channels 5 mm deep) and a
notch at one end. Patches at 1 mm in world and in a rotated sub-assembly frame show the sheet
complete where it exists (its 2 mm cover sheet, 68 large triangles, fills both of its layers in
a 100 x 100 mm patch), the channels as U shapes, and nothing in the notch.
`check_path_clearance` live with three 2 mm vertical probes agrees: two in the notch hit
nothing, the control hits both sheets. The same triangles came back from the lightweight and
the resolved tessellation (`lightweight_local` / `part`), and the d62ff14 rasteriser was already
the same exact triangle / box test. Cause of the report: a patch inside the box, below the sheet
or in the notch, read as "plate missing". Lesson: read a thin part's real faces (`analyze_assembly
faces` or a y-z section of the grid) before calling a grid gap; a part's box is not its material.

## 2026-12-03: read-only guard and hidden parts, live

- Read-only guard (scratch part in a folder named after the guarded fragment): save-as into it,
  in-place `save_document`, `close_document(save=True)` (document stays open, the message points
  to save=False) and `export_document` STEP into it all `SAVE_REFUSED`; the file stayed
  byte-identical. `adapter_stale`: one line appended to an adapter module -> the next failing
  call and `ensure_ready` say `adapter_stale=true` naming the file; content restored (same
  bytes, new mtime) -> false again. Watch out: `sed -i` under Git Bash rewrote the CRLF working
  copy as LF, which counts as changed until the CRLF bytes are back.
- Hidden parts (a part of a hidden sub-assembly overlapping a visible bolt by 44 mm3):
  `check_interference` from the bolt finds it by default and with `include_hidden=False` reports
  no hit plus `hidden_skipped` naming the hidden sub-assembly; `check_path_clearance` and
  `occupancy_grid` (rotated frame) likewise drop the hidden part and name its parent.
- Seen on the way: `occupancy_grid` `box_mismatch` 9.6 mm on a connector part read from the part
  document (`part` source) after a probe resolved it; voxels unchanged (31) against the lightweight
  read. Probably its box includes routing connection points; not followed up.

## 2026-12-03: scratch-assembly, part and plan checks, live

- `replace_component(all_instances=False)` on two instances: `replaced_count` 1, `was` the old
  name, `matched_by: component_id` (GetID survives the replace), `transform_change` 0,
  `still_old_file` the other instance.
- Box cache: built -> hit; a part moved inside the sub-assembly opened alone and saved, top
  reopened -> 'built (sub-assembly changed: <sub>.SLDASM)' with the new box, then 'hit'.
- `analyze_model('mass_properties')`: no material -> density 1000 with `material_note`; 1060
  Alloy -> 2700, `mass_kg` = volume x density. `component_status(out_path)` written and summarised.
- `compare_parts(detail='features')`: suppression and extrude depth reported, but the depth's
  dimension came back as removed + added: full names carry the document ('D1@Boss-Extrude1@<file>.Part').
  Fixed in the adapter (`feature_diff._dim_key`), offline test added; recheck live after a restart.
- `screenshot(focus, isolate, zoom_box)` -> `zoomed_on: zoom_box` (the image framed the whole
  20 mm part for a 10 mm zoom box: not followed up); `insert_component(config=<non-active>)` ->
  `applied_configuration`; nested `delete_components(dry_run)` -> NESTED_COMPONENT naming the
  parent file and what to do; `check_rebuild(compact)` and `measure_curves(include_geometry,
  compact)` on a small routed assembly (`open_ends` also lists ends meeting another segment's
  inside, not only free ends).
- `create_3d_path(service_loop style 'u', step 0.03, min_radius 0.01)`: 0.5 m -> 0.600000 m, arms
  30 mm apart, depth 58.6 mm.
- `plan_from_route(route, fan_out)` on a 2-wire route: fan join recovered within 0.0004 mm,
  every plan point within 0.001 mm of the original plan, radii equal; `check_plan(probe='none')`
  OK. `plan_from_route(lengths=True)` on two sketches with a branch partway along a leg: wire
  lengths equal the hand sums from the drawn segment lengths to 0.01 mm.

## 2026-12-03: `route_follow(max_follow_move, document)`, live on a local copy (nothing saved)

- A wire-end connector moved 3 mm: `reimport=False, draw=False, max_follow_move=0.001,
  document=<harness>` -> `stopped_by_max_follow_move` 'after the follow step', nothing drawn,
  `document` in the summary; `document='Nonexistent.SLDASM'` -> DOCUMENT_NOT_FOUND, nothing done.
  `reimport=True, draw=True` (through `start_job` with the save-prompt rules) -> stopped 'before
  the re-import (nothing changed)' in 4 s, `answered: []`, route name unchanged, no coverings file
  written.
- The FAN connector moved 3 mm instead: no stop. Its plan fixes the fan `join`, so no free path
  end moves (`moves: []`); the fan legs bend to the old join and the dry run reports it
  (`sharp_junctions: 1`, 37.2 deg). `max_follow_move` does not cover a fan connector with a fixed
  join; the dry run does.
- Pass a scratch `plan_out`: the default writes `<plan>.followed.json` next to the plan file.
