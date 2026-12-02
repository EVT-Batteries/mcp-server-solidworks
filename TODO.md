# Fork of SolidPilot: what was added, and what to do next

This fork adds tools for routed geometry (cables, wire
bundles, tubes), measurement and assembly health to upstream SolidPilot. They were built and
tested against SolidWorks 2026 SP2 (34.2.1); "Known limits" names what is not verified live
yet. The routing tools (`import_from_to`, `route_path`, `route_follow`, `route_covering`, ...)
are described in the README's Routing section. Development rules,
build steps and API lessons: [`.agents/skills/solidpilot-mcp-development/SKILL.md`](.agents/skills/solidpilot-mcp-development/SKILL.md)
and its `references/` (`build-and-test.md`, `api-lessons-*.md`).

## Added

| Tool | What it does |
|---|---|
| `measure_curves` | Read-only true 3D lengths of sweep paths and 3D sketches (lines, arcs, splines, ellipses), in a part or across every component of an assembly. With `include_geometry`, also each segment's 3D points, in assembly coordinates in an assembly. |
| `screenshot` | PNG of the active view (`SaveBMP`; the document is never written), with an optional standard orientation, zoom to fit and a caption band. |
| `create_3d_path` | 3D sketch route from XYZ points: a polyline with exact tangent bends and one radius per corner, or a spline. Given an existing sketch, it redraws it in place and its sweep follows. It reports the expected length and warns when the solved sketch differs from it. |
| `sweep_circular` | Circular-profile sweep of a diameter along a path sketch. Re-running it on an existing sweep changes its diameter. |
| `place_component` | Sets an existing component's transform and fixed state. |
| `check_rebuild` | SolidWorks' "What's Wrong" for the active document and every loaded sub-assembly and part. For each error or warning: the code and its meaning, and for a broken mate, the components it references. |
| `component_status` | Read-only status of components, nested ones by instance path: suppressed / lightweight / resolved, hidden, fixed, missing file, suppressed parent, referenced configuration, transform, and the mates referencing them with their errors. Filters by path substring and state. |
| `set_component_state` | Suppresses, resolves or makes lightweight components, shows or hides them, and sets the configuration they reference, in the active configuration; returns their status and mates after the rebuild. |
| `manage_configurations` | Lists, adds, activates, renames or deletes configurations, and sets their description and "suppress new components". |
| `check_interference` | Interference detection (`InterferenceDetectionManager`) for named components against the leaf parts whose bounding box comes near them, or for the whole assembly: overlapping pairs with volume and overlap box. With `clearance`, the minimum distance (SolidWorks Measure) to each neighbour and every pair closer than it (an interfering pair counts as 0). |
| `import_step` | STEP / IGES / Parasolid to a `.SLDPRT`: imports, saves, closes the import document and reopens the saved part, so part queries work at once; reports bodies and bounding box, refuses to overwrite unless asked. |
| `occupancy_grid` | Read-only voxel occupancy (RLE) of a box region from real tessellated geometry (solid and surface bodies), with `frame_component`, `ignore`, Euclidean `dilate`, and `out_path` export. |
| `plan_probe_sizes` | Walks a route's from-to wires through a bundle plan, sizes each path by a covering rule, and writes a probe file for `check_path_clearance(paths_file=...)`. |
| `find_corridor` | Pure-Python bend-radius-feasible corridor planner (`corridor.py`) over an `occupancy_grid` (or saved `grid_file`), returning ranked filleted polylines and `probe_paths`. |
| `check_plan` | One call per route plan iteration: `route_path` dry run (only the problems: sharp junctions, no room, cycles), `plan_probe_sizes`, then a probe offline against a saved grid or live in the top document (batched, then back to the route's document); one compact verdict, full JSON and probe file in `out_dir`. |
| `route_bundle_lengths` | Read-only: one length per bundle of a harness drawing from a routed route, so each wire's bundles sum to its cut length: segment groups by wire set (`exact_set`), connector end legs (`end_leg`), least squares with a weak segment prior (`lsq`); matrix rank, residuals, warnings, optional CSV. |
| `sw_activity` / `answer_dialog` | Adapter-side, through the Windows API (never queued behind a running SolidWorks call): main window title, UI responsiveness, CPU load, open dialogs with text and buttons, optional window grab; clicks the exactly named button of the one matching dialog. |
| Phases, activity, profiling mode | The execution server marks the phases of each call (`Infrastructure/Profiler.cs`): `GET /api/tool/activity` gives the running call, its phase and for how long (shown by `job_status` and `sw_activity` as `server=...`), and with `SOLIDPILOT_PROFILE=1` the adapter writes one JSON line per tool call with the server's spans (`profiler.py`, summary: `profile_summary.py`). Written and unit-tested offline; not yet built into `bin/Debug` nor run live. |

Changes to upstream tools:
- `insert_component` also inserts sub-assemblies (`.sldasm`). Its description now says that
  x / y / z place the part's bounding-box centre, not its origin. It normalizes the file path
  (AddComponent5 returned null for `C:/dir/part.sldprt` when the part was not loaded). `config`
  is checked against the file's configurations (`CONFIGURATION_NOT_FOUND`, nothing inserted),
  applied, and read back as `applied_configuration`.
- `add_mate`, `analyze_assembly(faces|edges)` and `place_component` find components inside
  sub-assemblies by instance path (`Sub-1/Part-1`), or by a unique tail of it. An unknown name
  fails with the closest instance paths (same base name, substring or a small edit distance).
- `add_mate` compares What's Wrong before and after the mate: when AddMate5 reports an error
  (5 = over-defined) or the rebuild shows new problems, it deletes the new mate, rebuilds and
  fails with `MATE_OVER_DEFINED` / `ADD_MATE_ERROR` / `MATE_REBUILD_ERROR` naming them
  (`keep_on_error=True` keeps the mate and reports it).
- **Lightweight support**: `open_document(lightweight=True|False)` (OpenDoc7 with a document
  specification) reports `lightweight_components=N`; `analyze_assembly(faces|edges)`, `add_mate`
  and `check_interference` resolve the lightweight components they need (and their lightweight
  parents) and list them as `resolved_from_lightweight`; `analyze_assembly` components carry
  `lightweight: true`; `check_rebuild` and `measure_curves` say which components were not
  checked because they are lightweight and take `resolve_lightweight=True`; component
  suppression is read with `GetSuppression2` (`IsSuppressed()` is true for some lightweight parts).
- **Errors reach the model**: every adapter tool is registered through a wrapper that turns any
  exception into an MCP `ToolError` with its text (the SDK reduced all others to "Error executing
  tool <name>"); FAILED responses carry their code and message; a timeout names the tool and the
  budget and says SolidWorks may still finish the call; a lost connection says so. Assembly-wide
  tools wait `LONG_HTTP_TIMEOUT` (900 s default, `.env`) instead of `HTTP_TIMEOUT` (30 s).
  Covered by `adapters/claude/tests/test_error_passing.py`.
- `route_follow` checks the plan's shape before any model call (every path named and unique,
  2+ points of 3 numbers, `bend_radii` count = corners, `lead_points` keys naming plan paths) and
  fails with every error listed and nothing changed. `max_follow_move` (m) stops before any draw
  when a free end would move further (checked before the re-import against the connectors'
  current stub ends, and again after the follow step); `document` activates the route's assembly
  first and the result names the document acted on.
- `start_job(document=...)` activates the document the job acts on before it starts;
  `auto_answer=[{contains, button, max}]` runs a watcher thread beside the job that clicks the
  exactly named button of the one matching SOLIDWORKS dialog (Windows API, never the execution
  server) and `job_status` lists each click (`answered`) and dialogs no rule answered
  (`waiting_on_dialog`: how long each has been open, and per rule its uses and why its last try
  did not click).
- `import_from_to(replaces=...)` closes the replaced route documents without a save prompt
  (marked read-only with "don't prompt to save read-only referenced documents" set for the call,
  then `QuitDoc`) and reports `closed_without_saving`; nothing is ever saved.
- `routing_status`: every wire carries `segments` (`[]` = no route segment, `segments_error` when
  SOLIDWORKS threw), so wires without a path are always found; `terminations_table` (CSV per
  housing / part number) with `terminations_map` (`auto`: by part file name, configuration or
  instance name) fills `terminations` and reports `terminations_source`.
- `route_covering(action='export')` writes a side file and replaces `file_path` only with a
  non-empty list; an empty export keeps the existing file (`file_kept`) and reports
  `wires_without_path` (wires with no route segment) and a warning.
- `check_path_clearance` applies `limit` to `ignored_hits` too (`ignored_hits_count`,
  `ignored_hits_truncated`, `ignored_hits_by_component` when cut). `grid_file` probes offline
  against a saved occupancy grid (`grid_probe.py`: filleted path sampled every `step_mm`,
  `ignore_ends_mm`, `frame_transform` or `frame_component`): per path clear, minimum clearance,
  hit runs by leg and distance along the filleted curve, outside-grid runs; no SOLIDWORKS call.
- `plan_probe_sizes` also predicts each wire's routed length before drawing (`wire_lengths.py`:
  filleted paths + fan legs + stubs, `predicted_lengths`, `predicted_total` with `terminations`)
  and compares builds of one harness (`variants` [{name, route, plan}], `tolerance_mm`).
- `ensure_ready` reports `attached_pid` in its contract too.

Each tool is registered in the contract (`tool-schemas.json`), the adapter and the README, and the
adapter tests pass (87 tools, 164 offline tests in `adapters/claude/tests/`: contract and resource
surface, error passing, assembly math, corridor planner, fillet math and plan check, grid probe,
wire-length prediction and termination tables, bundle lengths, SOLIDWORKS activity / dialogs on a
fake Windows layer, and the adapter-side tools with an injected execution server).

## Known limits

- **The C# tools have live checks only.** They were verified against live SolidWorks: sweep
  volumes equal to pi * r^2 * L, solved route lengths equal to the expected ones,
  `check_rebuild` clean after the changes; `check_interference` on two plugs overlapping by
  3.24 mm (888 mm3 found) and a 32.4 mm gap (measured); `add_mate` on two fixed plugs (error 5,
  mate deleted, assembly clean); `import_step` on a part STEP and an assembly STEP; a scratch
  assembly opened lightweight (faces, interference, rebuild and measure paths). The offline
  suites cover the adapter side only (see above).
- **Not yet verified live**: `import_from_to(replaces)` without save prompts,
  `start_job(auto_answer)` clicking a real SOLIDWORKS prompt, `route_follow(max_follow_move)`,
  an empty covering export naming `wires_without_path` (HANDOVER "Live verification").
- **Predicted lengths are close, not exact.** Junctions between paths (stub end, fan join,
  breakout) carry no arc, as SOLIDWORKS draws them; a converging fan leg with two bends is
  estimated (its second bend taken equal to the first, error a fraction of a mm,
  `predicted_estimated`).
- **The grid probe is accurate to about one voxel.** A voxel is occupied when any surface touches
  it, and a grid truncated by its time budget or with skipped lightweight components shows their
  space as free: confirm the final route with the live `check_path_clearance`.
- **Dialog reading is Win32 only.** `sw_activity` reads standard Windows dialogs; SOLIDWORKS
  draws some prompts' text itself (only title and buttons show) and non-Win32 dialogs show a
  title only. A window grab may show an old frame while SOLIDWORKS's UI thread is blocked.
  An `auto_answer` rule therefore matches such a prompt only through its title (the
  application's name, the same for every prompt) or its button captions (`contains: "Yes|No"`
  fits every Yes / No prompt), never through the question it asks; and a rule clicks `max`
  times (default once), so the same prompt coming back stays unanswered.
- **Fixed-coordinate routes.** A route is drawn from fixed coordinates; it is not linked to the
  parts it connects. When a part moves, the route has to be redrawn (`route_follow`, or
  `create_3d_path` for a plain sketch).
- **Slow face queries on large parts.** `analyze_model(faces)` and `analyze_assembly(faces)`
  enumerate every face, which takes minutes on large imported parts (thousands of faces), even
  with `near`.
- **Face indices differ between part and component.** On a multi-body part, the indices from
  `analyze_model(faces)` do not match those from `analyze_assembly(faces, component)`, so a mate
  needs the assembly-side index.
- **Paths are polyline or spline only.** `create_3d_path` cannot mix splines and straight legs in
  one sketch, and it adds no dimensions or relations: a redrawn route is not parametric.
- **`check_rebuild` skips suppressed components.** It cannot check them, because they are not
  loaded.
- **Mates held by a sub-assembly are not seen from the top.** `component_status` finds the mates
  of the active assembly (including top-level mates to nested parts), but walking a
  sub-assembly's mate group through the component (`IComponent2.FirstFeature`) returned none,
  even when resolved; opening the sub-assembly works. Inside the sub-assembly's own tree the
  instance names can also differ from the names the top shows (seen after Pack and Go:
  `plug_copy-5` vs `plug-1`), so the tool compares component ID chains (`GetID`).
  `fixed` is likewise only reliable for components of the active assembly.
- **Configurations**: `set_component_state` acts on the active configuration only, and a component
  inserted in one configuration appears in all of them unless `suppress_new_components` is set.
  There is no per-configuration dimension or feature suppression tool yet.
- **Slow on large assemblies**: `component_status` with mates on a fully resolved sub-assembly of
  a ~1000-component assembly took over 10 minutes; the MCP adapter's timeout is shorter, so run
  such calls with `start_job` or narrow them with `components`. Read-only calls are slow there
  for one reason: every component object handed across processes costs 20-30 ms, and
  `component_status`, `routing_status`, `check_rebuild`, `import_from_to` and the component
  lookup by name each list the assembly's components again (some two or three times per call).
- **Timeouts do not cancel.** After an adapter timeout the execution server keeps working on the
  call (one STA thread, calls queue behind it); the error says so, but the caller has to check the
  model state before retrying a model-changing call.
- **Instance names are not stable.** The same component was `Sub-1/plug-2` while its
  sub-assembly was lightweight and `Sub-1/plug_copy-2` once resolved (a Pack and Go copy with
  renamed files).
  Names taken from an earlier listing can stop resolving after a state change; the not-found
  error lists the closest paths, and tools that resolve components re-find them by ID chain.
- **Resolving one instance resolves its file.** Resolving a lightweight component also resolves
  the other instances of the same file (SolidWorks loads the model once).
- **What's Wrong gives code 1 ("unknown") for a rejected mate**, and so does
  `IFeature.GetErrorCode2`; the AddMate5 error status carries the reason (5 = over-defined).
- **`open_document` on a STEP** still leaves the import document active (part queries fail
  with `WRONG_DOCUMENT_TYPE`): use `import_step`.
- **Inconsistent parameter names.** `edit_feature` takes `feature_name`, other tools `name` or
  `component`; a wrong name fails with MISSING_PARAMETER only.
- **Interference check limits.** Neighbours are found by bounding box, so a long diagonal
  bundle has a large box and many neighbours (slower, not wrong). The clearance distance uses
  SolidWorks Measure, one pair at a time (slow with many neighbours). A whole-assembly check on
  ~1000 components takes minutes: name the components.

## Next improvements

Most useful first. Py = adapter only, C# = needs the execution server and live SOLIDWORKS.

0. **Read-only paths can be missing from a running execution server** (Py + C#, safety). The
   save guard (`SaveBlockReason`) and `file_dependencies`' `read_only_location` read
   `SOLIDPILOT_READONLY_PATHS` from the execution server's own environment. The adapter only
   starts the exe when nothing answers `/health`, so an exe started any other way (a benchmark or
   dev script, another adapter with another environment) runs without the variable and the guard
   is silently off. Seen once: `file_dependencies` on a released file reported
   `in_read_only_location: 0`; after stopping the exe and `ensure_ready`, 1. Fix: `/health`
   returns the fragments the server holds; `ensure_ready` and every save-type call compare them
   with the adapter's environment and restart the exe (when idle) or refuse to save on a
   mismatch; or the adapter sends the fragments with each save request. The same holds for any
   other setting read from the exe's environment.
0b. **`out_path` on `component_status`, feature diff in `compare_parts`** (Py, C#).
   `component_status` of a 370-component sub-assembly with transforms is about 58 kB: give it
   `out_path` like the other large readers (before / after position diffs around a part swap).
   `compare_parts(detail='features')`: list the feature-tree differences of two versions of a
   part (added / removed / suppressed features, changed dimensions by name, old -> new) instead
   of two full `analyze_model(features)` dumps compared by hand.
0c. **Hidden components in clash checks** (Py + C#, safety). Users hide large parts (an
   enclosure) for a better view, but a hidden part is still there. `occupancy_grid`,
   `check_path_clearance` and `check_interference` skip hidden components unless
   `include_hidden=True`, and say nothing about what they skipped. `check_plan(probe='live')` and
   `find_corridor`'s own grid hard-code `include_hidden=False` (no parameter), so a plan can pass
   both through a hidden wall. Fix: `include_hidden` on `check_plan` and `find_corridor` (passed
   through), and every clash reader reports the hidden components it skipped in or near its region
   (count and the largest few by box). Consider defaulting `include_hidden` to true for the
   clash checks, keeping false for display-only readers.
0d. **Read a part's material** (C#). No tool reads it: `analyze_model(mass_properties)` gives volume,
   area and centre of gravity only, and only `set_part_material` (a write) touches the material.
   Add the material name and database, density and mass to `mass_properties`
   (`IPartDoc.GetMaterialPropertyName2`, `IMassProperty`), per configuration when they differ, so
   a new part can copy a neighbour's material without asking the user.

1. **Find faces by geometry in `add_mate`** (C#). Select a mate face by normal, a point on it and
   a tolerance instead of an index: no slow full face dump, no part / component index mismatch.
   The face readers already filter (`analyze_assembly` faces by kind, axis, `near`, `within`).
2. **Insert a plug at a mating connector** (C# + Py). One tool that takes a plug model and a
   mating connector, finds both mating faces, inserts the plug flush on the header (or computes
   its pose) and returns its wire-exit point. Done by hand so far: read both models' faces,
   screenshot both to tell the mating end and the latch side, build the plug-to-receptacle
   rotation, chain it with the receptacle's world transform and the harness instance's inverse
   (row-vector transforms), insert fixed, verify the world pose. The pose needs no mate (a rigid
   harness located elsewhere cannot take one).
3. **Clearance violations located on the path** (C#). `check_path_clearance` locates each
   interference on the probe path (leg, distance along it, near corner); its
   `clearance_violations` (closer than `clearance`, no overlap) are not located yet: report the
   closest points from Measure as a leg and station too, and offer the same for a drawn route's
   bundle components.
4. **Corridor planner follow-ups (`find_corridor`)** (Py, C# check). Support per-corner radii and
   multi-branch junctions; test whether `IComponent2.GetTessTriangles` returns data for
   lightweight components in large-assembly mode and whether `IPartDoc.GetTessTriangles` covers
   hidden / surface-only bodies without falling back to per-face tessellation.
5. **Region boxes follow-ups (`component_status(region)`)** (C#). Verify whether moving nested
   components always bumps the top assembly's `GetUpdateStamp()`, and consider sharing the
   tessellation / box cache with face queries.
6. **Branch nodes partway along a path** (Py). The wire walk of `plan_probe_sizes`, its predicted
   lengths and `check_plan` make graph nodes only at path end points: a branch starting partway
   along another path is not joined to it.
7. **Route by named points** (C#). Feed `create_3d_path` named points (a connection-point table),
   or anchor routes to sketch points or reference points on the connector components, so that
   moving a part updates its routes without redrawing.
8. **Tests of the C# tools**. The fillet math is tested offline on its Python twin
   (`corridor.py`); `create_3d_path`'s own C# fillet and the response shapes of the C# tools
   still have live checks only (a C# unit test project or recorded responses).
9. **Target length / service loop in `create_3d_path`** (C#). Variants of one harness must have
   equal bundle lengths; `plan_probe_sizes(variants=...)` now gives the per-wire spread before
   drawing, but the caller still bisects a loop size with about 30 draws per bundle. An optional
   `service_loop` `{after_point, station_m, turn_toward, step, target_length_m, min_radius_m,
   style}` inserts the loop on the chosen leg, solves its size for the target, draws once,
   checks the solved length, and fails when the extra length is too small for a loop whose bends
   keep `min_radius_m`. `style='circle'` (default; harness practice forbids U detours): four
   corners of a square of side 2R rounded with ~0.95 R, crossing over the incoming leg `step`
   higher; the length grows ~6.9 mm per mm of R, so solve R by bisection on the fillet math (no
   draw per step). `style='u'`: depth d in closed form, 2d - 4r(2 - pi/2) added for four 90°
   bends of radius r. Test: a 1 m straight route lengthened to 1.05 m within 1e-6, no two
   non-adjacent segments closer than `step`.
10. **Change report** (Py + C# reads). Compare a local copy against the released files
    (read-only) and list per document the added / removed / suppressed components, changed
    transforms, mates and configurations: the input for handing changes back to the CAD owner
    (building on `compare_assemblies` / `compare_parts`).
11. **Fast `check_rebuild` mode** (C#). Report counts only and stop at the first error, for large
    assemblies.
12. **Mates by name, consistent parameter names** (C#). Delete several mates by name in one call,
    mark a mate suppressed instead of deleting it, and align parameter names across tools
    (`feature_name` / `name` / `component`). Components are deleted with `delete_components`.
13. **Sub-assembly mates from the top** (C#). Make `component_status` read mates held inside
    sub-assemblies without opening them (e.g. open the sub-assembly document invisibly, map its
    components to the top by ID chain), and speed up the mate scan (cache the mate list per
    assembly per call).
14. **Configuration-aware status** (C#). Report a component's suppression in every configuration
    of its parent at once, and set it for several configurations in one call.
15. **Clip map** (Py, maybe a small C# read). `clip_map(clips, frame_component, plan, diameters,
    configurations, apply_sizes)`: per clip its route points in the frame, the smallest size
    configuration >= the bundle diameter, the plan path passing it (height, lateral offset,
    angle, held), and the spread of the clip-to-connector offset across configurations.
16. **Interference with a temporary configuration swap** (Py). `check_interference(
    use_configurations={file_fragment: config}, restore=true)`: switch surface-only parts to
    their solid configuration, check, switch back, report the restore.
17. **Route plan from an existing route** (Py). `measure_curves(as_route=True)` returns each
    sketch's corner points and radii; still missing: a `{fan_out, paths}` plan with branches split
    at nodes and stub ends dropped, ready for `route_path` / `route_follow` / `check_plan`.
18. **`connector_cavities` numbering and search** (C#). `numbering` takes a start corner and row /
    column order; add schemes (counter-clockwise, serpentine), `max_depth` for recessed rows,
    `min_size` relative to the terminal, and `digits=true` to list small faces near the rear face
    with their loop count (moulded numbers).
19. **Lengths of sketch-only routes** (Py). `route_bundle_lengths` and the cut lengths need a
    Routing route; for a plain `create_3d_path` harness, `measure_curves` could sum a chain of
    sketches connector to connector, so wire lengths come out directly.
20. Smaller: the `route_path` dry run should simulate the new route-point ends that earlier paths
    of the same call create (C#); `screenshot(isolate)` still shows other routes' tubes; fan legs
    could report their filleted length and pin from the C# fan code (removes the estimate in
    predicted lengths); `component_status` could read a part-number property for the
    `terminations_map='auto'` match; a TIMEOUT error could list the open SOLIDWORKS dialogs
    (`sw_activity`) by itself; `route_follow` `timings_s` could add an open-document count if a
    cheap server call reports it.
21. **Speed on large assemblies** (C#; measure each with the profiling mode before and after,
    `references/build-and-test.md` "Profiling a session"). Every cross-process call costs ~1-5 ms,
    and every COM object a call returns costs about as much again (an object array of 656 sketch
    segments: ~3-4 s on its first read). Done, results unchanged: `ComponentPath` from `Name2`
    (`component_status` of a 1,559-component assembly 58.8 -> 13.9 s); `check_rebuild` lists
    documents instead of components (top 32 / 15.8 -> 3.4 s, falls back to the walk on a missing
    file, a non-suppressed unloaded component or `verbose`); route sketches read in bulk
    (`SketchRead.cs`) and connection points cached per part (document object + update stamp);
    `ReadElectricalRoute` reads the route sketch once and each route segment's sketch segments
    once per call, shared by the wire bends, the segment table (line lengths from the bulk read,
    `GetLength` for arcs only) and the stub check (`RouteReadData`); one `RouteComponents`
    helper for the four route-assembly listings, skipping `.sldprt` components by file name;
    `route_path` draws with `DisplayWhenAdded` and `EnableGraphicsUpdate` off (one view redraw
    after; 73-95 s in five runs against one 103 s run without: gain unproven beyond ~10-20 %);
    the neighbour search of `check_interference` uses per-body boxes of a multi-body target (the
    `check_path_clearance` probe part: one sweep per path), so 8 probed paths of a
    1,559-component assembly check 50 neighbours instead of 200 (`GetInterferences` 63 -> 18.5 s,
    `check_plan` live repeat 122 -> 63 s, same verdict); `check_plan(ignore_own_route)`;
    `ISldWorks.CommandInProgress = true` around the draw gave no measurable gain (A/B, two runs
    each: reverted). A/B in a clean session, same documents: `routing_status(route)` of a 50-wire route
    with its harness open alone 5.6-6.9 -> 1.6-1.9 s, from a 1,559-component top 5.7-7.8 ->
    3.4-8.6 s (noise: `stub_connectors` 0.7-2.5 s on identical calls); the 50-wire
    `route_follow(reimport, draw)` 582 -> 298 -> 165 -> 131 s, wire table byte-identical. Left
    in that run (SOLIDWORKS' own work, ~90 %): `draw_polyline` 74 s for 491 points,
    `ImportFromToList` + `PmOK` 21 s, `MergePoints` 8 s (one per polyline), `ExitRoute` 4 s.
    What is left is mostly SOLIDWORKS' own work. Next, measured first: (a) a cold
    `check_plan` live with the per-body boxes (fewer neighbours should also mean fewer
    lightweight resolves: measured 35 instead of 68, but 93 s, so the first call stays ~3 min:
    SOLIDWORKS loading); (b) `cleanup_probe` of `check_path_clearance` (`DeleteSelection2` 4.3 s
    + `CloseDoc` 3.9 s): keeping the probe part open between calls would save ~5 s per probe;
    (c) the grid probe re-reads and decodes its
    `grid_file` on every call (keep the decoded grid per path + modification time in the
    adapter). Measured and left: `MergePoints` after each polyline (8 s per 136 polylines, it
    joins the next polyline's snapped ends), component listings (1-2 s in a quiet session),
    the construction flag in the `GetLines2` header (undocumented, ~1 s per read). Prompts: read a SOLIDWORKS-drawn message through
    UI Automation / MSAA so `auto_answer` can match the question; let a rule name the button
    set it accepts. Heartbeat from inside SOLIDWORKS (`DSldWorksEvents`: `CommandOpenPreNotify`
    / `CommandCloseNotify`, `ActiveDocChangeNotify`; document `RegenNotify` / `RegenPostNotify`)
    only through an in-process add-in: sunk by this out-of-process server, every event is a
    blocking cross-process call into its STA thread (an `OnIdleNotify` sink would stall the
    SOLIDWORKS UI whenever the server computes).
22b. **Routing help follow-ups** (reference `api-lessons-routing.md`, last section).
    - `routing_status`: read `swSlackPercentage` and the route's slack custom property and warn
      when non-zero (it inflates `GetCuttingLength`).
    - Test whether `InsertConnectionPoint(EndLengthAdjustment=...)` is the electrical
      "Additional internal wire length" (no property on `IConnectionPointFeatureData`: set at
      creation only); report it per connection point if readable.
    - Test `IWire.From/ToComponentReference` / `From/ToPinReference` setters on a mismatched wire
      (instead of a re-import), `InsertRoutePoint` with a planar face selected, and
      `swAutomaticallyAddDimensionToRouteStubs` for stubs that follow a moved connector.
    - Coverings made through the API cannot be covering parts ("Appear in drawing"), so
      interference ignores them: optional tool building temporary covered-OD solids along the
      covered segments for a final `check_interference`.
    - Segment Fixed Length: GUI constraint only, and the native code (`rtFixedLengthRouteSegment
      Helper`) changes spline control points (error `NotFlexible` otherwise): no use on
      line-and-arc routes; keep plan-based equal lengths.
22. **Upstream.** The tools are generic (no project, company or user names in the code). Consider
    proposing them to `eyfel/mcp-server-solidworks` (AGPL-3.0; upstream also asks for a CLA).
