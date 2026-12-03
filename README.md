# SolidPilot

**AI-driven CAD automation for SolidWorks — an MCP (Model Context Protocol) server.**

<p align="center">
  <img src="sample2.gif" alt="SolidPilot Demo">
</p>

SolidPilot lets an AI model work with SolidWorks at the **CAD feature level**. The goal is for the model to reason in terms of "which CAD intent am I realizing?" instead of "which API method should I call?". Intent is converted into a CAD-neutral intermediate representation, and a deterministic compiler lowers that representation into concrete SolidWorks operations.

SolidPilot is **not** a Claude-only plugin; it is **a general bridge between SolidWorks and AI.** Because MCP is an open standard, any MCP-capable AI client can connect — alongside Claude, OpenClaw, OpenAI-based agents, and local LLMs are also targeted. The architecture was designed for this extensibility **from the start**: the execution and planner layers do not know which client is calling them; a thin adapter per client reuses a shared bridge core. `adapters/claude/` is the current implementation; supporting a new AI client means only adding a new adapter.

> Repository: `mcp-server-solidworks` · Public name: **SolidPilot** · Target version: **SolidWorks 2026 SP3**

---

## Core Idea

The SolidWorks API exposes thousands of methods. Presenting each one to the AI as a separate "tool" explodes context size and token cost — the economic problem that stalls similar projects.

SolidPilot solves this by **raising the level of abstraction**:

- The AI produces intent at the **feature level** (for example, "put a hole in the top face").
- That intent is expressed as a CAD-neutral **Feature Graph IR**.
- A deterministic **compiler** lowers the IR into ordered, concrete SolidWorks operations.
- A single feature therefore maps to many low-level operations, and one model call per request is enough.

Because the IR is the spine, the same machinery runs **backwards**: a 2D technical drawing is design intent expressed in two dimensions, so it can be read into the same IR and built.

### From a 2D drawing file to a solid part

Hand SolidPilot a **.DXF or .DWG** — the file a supplier or a customer actually sends, with no model behind it — and it reconstructs the part:

```
drawing.dwg → analyze_drawing → (draw dialect: views, edge classes, chained contours,
              true-valued dimensions, bend notes) → Feature Graph IR → compiler → SolidWorks
```

The reader decides which of two answers the drawing warrants. When every decision the part needs is **forced by the drawing itself** — today, sheet-metal flat patterns — it lowers the whole part to IR on its own and `analyze_drawing(mode='build')` builds it in one call. When the drawing needs real engineering reading (the normal case for a machined part), it says so and hands over the structured analysis, which the model interprets under a versioned rule set (the `recipe://usage/reverse` resource) and builds through `submit_feature_graph`.

Either way the result is checked, not assumed: expected volume is computed from the drawing's own dimensions *before* building and read back after. Nine real drawings have been reconstructed this way so far — four in-house samples (two of them sheet metal) and five production manufacturing sheets (A4/A3/A1, 1:1 to 1:10, three different title-block templates), each verified against its own title-block weight to within 0.02% or against the original part to exact topology.

---

## Architecture

```mermaid
flowchart TD
    U(["User + AI client<br/>Claude · OpenClaw · OpenAI · local LLM"])

    subgraph ADAPT["adapters/* — MCP bridge · MCP BOUNDARY = top"]
        LOW["38 low-level tools<br/>sketch · extrude · sheet-metal · drawing · assembly · analyze"]
        RIR["rebuild_from_ir · save_analysis · compare_parts/assemblies"]
        SFG["submit_feature_graph<br/>forward single tool"]
    end

    IR["Feature Graph IR<br/>feature-graph.schema.json<br/>(cad-planner · CAD-neutral)"]

    subgraph COMP["compiler/solidworks — deterministic compiler · no LLM"]
        CO["pycompiler<br/>lowering + reference resolver (geometric anchors v0)"]
    end

    subgraph EXE["execution/solidworks — C# .NET 4.8 · the ONLY COM-touching layer"]
        EX["Execution<br/>idempotency · state_version"]
    end

    SW(["SolidWorks · COM"])

    %% Working today (thick)
    U == "MCP: low-level tools (primary today)" ==> LOW
    LOW == "REST" ==> EX
    U == "MCP: rebuild_from_ir (reverse round-trip — WORKS)" ==> RIR
    IR ==> CO
    RIR == "REST" ==> CO
    CO == "REST" ==> EX
    EX == "COM" ==> SW

    %% Reverse discovery step: read an existing part → propose an IR
    EX -. "analyze_model / analyze_drawing (DXF/DWG)" .-> IR

    %% Planned forward collapse (dashed)
    IR -. "forward: submit_feature_graph" .-> SFG
    SFG -. "REST" .-> CO
```

Read the diagram by line style: a **thick line works today**, a **dashed line is planned**. Two MCP doors are live — the low-level tools (the primary path today), and **`rebuild_from_ir`**, which drives the **real** deterministic compiler to reproduce a part — or an assembly — from its Feature Graph IR. The dotted reverse arrow is the discovery step: `analyze_model`/`analyze_drawing` read an existing part so an IR can be proposed for it. The only dashed (still-planned) piece is the *forward* collapse — a single `submit_feature_graph` tool that would replace the low-level surface for building from scratch; it runs through the same compiler.

The system has four layers:

| Layer | Directory | Language | Responsibility |
|---|---|---|---|
| Planner / Intent | `cad-planner/` | AI model + IR schema | Turns user intent into a CAD-neutral Feature Graph IR. Never touches COM, never emits raw tool calls. |
| Compiler | `compiler/solidworks/` | Deterministic (no LLM) | Lowers the IR into ordered tool calls; resolves semantic references (e.g. `top_face`, `center`) against live geometry state. |
| Execution | `execution/solidworks/` | C# (.NET Framework 4.8) | The **only** layer that touches the SolidWorks COM API. The single source of truth for CAD state. |
| Adapter | `adapters/claude/` | Python (MCP SDK v2) | MCP protocol bridge. The MCP boundary sits at the **top** of the system. |

**MCP sits at the top:** it is the boundary where the AI client meets the system, not an internal transport. Everything below the IR is deterministic and communicates over plain REST.

The `adapters/` layer is provider-specific and replaceable. Because the execution and planner layers do not know which client is calling, adding a new AI client (OpenClaw, OpenAI, a local LLM, etc.) means only writing a new adapter — the IR, compiler, and execution layers stay unchanged.

**Current vs. target:** the Feature Graph IR and the deterministic compiler now **exist and work** — the compiler (`compiler/solidworks/pycompiler`, lowering + a v0 reference resolver) has reproduced **real production parts** end-to-end from their IR to a `verified` match (see Project Status). It is reached today through the **`rebuild_from_ir`** tool (the reverse/reproduce direction). What is still ahead is the *forward* collapse: replacing the low-level surface with a single `submit_feature_graph` tool for building from scratch, and a **durable reference resolver** that survives edits (the make-or-break module). Until then the low-level MCP tools remain the primary path for building.

---

## Tool List

The system currently exposes **88 tools** for *doing* and **13 MCP resources** for *reading* — the recipe is served through BOTH `get_recipe(section)` and `recipe://usage/*`, because MCP resources sit in the client's action space and not every host lets a model reach one. A contract test keeps both surfaces honest — the adapter against the execution contract, and every resource URI mentioned in the adapter against what is actually registered (see [CONTRIBUTING.md](CONTRIBUTING.md)). Most tools are low-level CAD operations; a few (`save_analysis`, `rebuild_from_ir`, `submit_feature_graph`, `compare_parts`, `compare_assemblies`) drive the analysis / IR round-trip described below. All lengths are in meters (SolidWorks internal units).

The **resources** carry the rule set and the contracts, not behaviour: `recipe://usage/index` plus one static `recipe://usage/<section>` per rule section, and `schema://feature-graph` + `schema://analysis-artifact`. The split is deliberate — a tool's description is paid on every single turn whether or not it is used, while a resource body costs only when read, so near-static reference material belongs on the resource side.

### Document and lifecycle
- `ensure_ready` — launches SolidWorks via COM and attaches if it is closed (does not open a document). Also reports `read_only_paths` (the execution server's `SOLIDPILOT_READONLY_PATHS` against the adapter's; calls that write files are refused on a mismatch), the exe's build time and `adapter_stale` (adapter code or contract changed on disk since the MCP started).
- `start_job` / `job_status` — run any tool in a background thread of the adapter (HTTP wait `JOB_HTTP_TIMEOUT`, default 4 h) and read its result later: route draws and imports on large assemblies outlast `LONG_HTTP_TIMEOUT`. `document` activates the document the job acts on first; `auto_answer` (`[{contains, button, max}]`) answers known SOLIDWORKS prompts while the job runs (exact caption, unique match only) and `job_status` lists each click and any dialog left waiting (how long it has been open, and why no rule clicked). While a job runs, `job_status` also names the composite's current step and the execution server's running call with the phase it is in and for how long.
- `sw_activity` / `answer_dialog` — adapter-side (Windows API, never queued behind a running SolidWorks call): main window title, UI responsiveness, CPU load and open dialogs of SOLIDWORKS, optional window grab (may lag while SOLIDWORKS is busy), plus the execution server's own account of the running call and its phase; click a named button of the one matching dialog.
- `open_new_part` — opens a new part document.
- `open_document` — opens an existing file from disk (native `.sldprt`/`.sldasm`/`.slddrw`; imports `.ipt`/`.CATPart`/STEP/IGES via 3D Interconnect when the translator is available, otherwise returns a clear `OPEN_FAILED`); `lightweight` opens an assembly's components lightweight or fully resolved.
- `import_step` — imports a STEP / IGES / Parasolid file, saves it as a `.SLDPRT` and leaves that part open (not the import document), with its bodies and bounding box.
- `activate_document` — switches between open documents.
- `save_document` — saves the part or drawing to disk (an assembly with its modified references, or only the named `documents`); with `assembly_as_part`, saves a copy of the active assembly as one part (exterior components / all components as solids, or exterior faces as surfaces).
- `close_document` — closes the document.

### Sketch
- `create_sketch` — starts a sketch on a plane or a selected face.
- `edit_sketch` — reopens an existing sketch for editing.
- `add_sketch_entity` — adds a sketch entity: line, circle, arc, center arc, ellipse, spline, rectangle, fillet, chamfer.
- `add_sketch_constraint` — adds a sketch relation (horizontal, coincident, etc.).
- `add_dimension` — adds a dimension to the sketch.
- `create_3d_path` — creates a 3D sketch route from XYZ points (polyline with per-corner tangent bend radii, or spline), or redraws an existing one in place so the sweep built on it follows (cables, wire bundles, tubes). Optional `service_loop` sizes a circle (default) or U loop for a target length before drawing (one draw; drawn vs target length reported); `dry_run` returns points / bend radii / length for `route_path` plans.

### Feature and solid modeling
- `extrude_feature` — boss, cut, revolve, sweep, loft.
- `sweep_circular` — circular-profile sweep of a given diameter along a path sketch (no profile sketch needed); re-running it on an existing sweep changes the diameter.
- `add_edge_feature` — fillet or chamfer on a solid edge (chamfer: distance-angle at any angle, or distance-distance).
- `create_rib` — rib feature from an open sketch profile.
- `add_reference_geometry` — reference plane, axis, or point.
- `create_pattern` — linear or circular pattern.
- `sheet_metal_feature` — sheet metal: base_flange, edge_flange (incl. custom-profile flanges), sketched_bend, flat_pattern.

### Editing
- `modify_dimension` — changes the value of a named dimension (the basis for variants).
- `edit_feature` — suppresses, unsuppresses, deletes, or renames a feature.

### Material
- `set_part_material` — assigns a material to the part.

### Analysis and query
- `analyze_model` — `geometry`, `mass_properties`, `bodies` (per-body fingerprints for multibody parts), `features` (a compact feature-level recipe), `edges`, `faces`, `sketch` (one sketch's exact segments on demand), and `feature_map` (per-feature consumed/created topology — the source of the reference-resolver anchors) modes. `mass_properties` also gives mass and, on a part, its material, database and density (materials per configuration when they differ).
- `get_selection` — reads the geometry the user selected in the SolidWorks GUI and maps it to the analyze index. In an assembly each pick also names its component's instance path, the world pick point and the component-side face / edge index (usable in `add_mate`).
- `measure_curves` — true 3D lengths of sweep paths and 3D sketches (lines, arcs, splines), in a part or across every component of an assembly (e.g. cable and wire lengths); `include_geometry` adds each segment's 3D points (assembly coordinates in an assembly). `compact=True` replaces the per-segment lists with counts, box, open ends and smallest arc radius.
- `screenshot` — saves the active view as a PNG (optional standard orientation, Y-up or Z-up (`up`), zoom to fit, to a region of the model or to named components, optionally isolated, and a caption band); the document file is never written. With `focus` + `isolate`, `zoom_box` still sets the view (`zoomed_on` says which won).
- `check_rebuild` — SolidWorks' What's Wrong for the active document and every loaded sub-assembly and part: rebuild errors and warnings, with the components each broken mate references (rebuilds out-of-date features only unless `force`). `compact=True` gives one line per problem, codes and hints once.
- `check_interference` — interference detection for named components against the parts near them (or the whole assembly): overlapping pairs with their volume and location, and with `clearance`, every neighbour closer than a distance; `group_by_pair` sums them per component pair. Hidden components count by default (`include_hidden=False` reports those skipped in `hidden_skipped`).
- `component_status` — status of an assembly's components (suppressed / lightweight / resolved, hidden, fixed, missing file, suppressed parent, world bounding box), nested ones included, optionally with each component's mates and their rebuild errors, within a time budget; `fields` keeps only the keys asked for; `region` / `region_frame_component` / `leaves_only` run a pruned server-side box filter with boxes cached per assembly update stamp (`box_cache`). `out_path` writes the full result to a JSON file and returns a summary.
- `occupancy_grid` — read-only voxel occupancy (RLE) of a box region of the active assembly from the components' real tessellated geometry (solid and surface bodies), with optional `frame_component`, `ignore` list, Euclidean `dilate`, and `out_path` file export for route planning. Hidden components count by default (`include_hidden=False`: `hidden_skipped` names those left out); per-component triangle counts and `components_without_voxels` show parts whose faces did not reach the grid.
- `file_dependencies` — read-only recursive file reference tree of a part, assembly or drawing WITHOUT opening it (`ISldWorks.GetDocumentDependencies2`), with cloud-sync placeholder status (`local` / `always_keep` / `cloud_only` / `missing`), read-only flags, same-name drawings and per-folder summary.
- `set_component_state` — suppresses, resolves or makes lightweight components (nested ones by instance path), shows / hides them or sets the configuration they reference, in the active configuration; rebuilds and returns their mates' status.
- `delete_components` — deletes component instances of the active assembly (from every configuration, with their mates; nested ones refused), with a dry run; never deletes files. The nested-component refusal names the parent sub-assembly file to open and the path inside it.
- `manage_configurations` — lists, adds, activates, renames or deletes configurations of the active part or assembly (variants such as left / right hand assemblies).
- `verify_state` — returns the current state and feature tree.

### Assembly
- `open_new_assembly` — opens a new blank assembly document.
- `insert_component` — inserts a part or sub-assembly file as a component: insertion point or a full 13-number transform, fixed or floating; `config` sets (and checks) the configuration the instance references (`applied_configuration`).
- `place_component` — sets an existing component's transform and/or fixed state (e.g. fix parts modelled in assembly coordinates at the origin); with `world_transform` / `world_offset` it places a nested component in the active assembly's frame (set in its parent's document), in every configuration asked, and reads each back.
- `seat_on_stud` — moves a ring terminal (any part with a hole) onto the nearest parallel stud: hole coaxial, contact face on the terminal face (optional gap); reports the move and the candidate faces.
- `replace_component` — replaces the file of a component (and its other instances) with another part or assembly, keeping the transforms (mates re-attach only to matching geometry). Reports each replaced instance with its old name (`was`) and how it was matched (component ID, name or transform).
- `insert_part` — inserts another part's solid (and / or surface) bodies into the active part, e.g. solid bodies into a surface-only supplier model whose surfaces carry the assembly's mates.
- `edit_bodies` — deletes or keeps bodies of the active part with one Delete/Keep Body feature (which can be suppressed per configuration), or hides / shows them; bodies by the indices or names `analyze_model(bodies)` reports.
- `add_mate` — adds a mate (coincident, concentric, parallel, perpendicular, tangent, distance, angle, lock) using robust **index-based** entity selection; a mate SolidWorks rejects (over-defined, or new rebuild errors) is deleted and the call fails with the reason.
- `analyze_assembly` — reads components (tree order with full transforms, incl. a flattened leaf view across nesting levels), mates (creation order, locale-proof enum types, entity anchors), or one component's face/edge lists (filtered by kind, axis, radius or distance, optionally in assembly coordinates).
- `save_body_as_part` — extracts one body of a multibody part into its own part file (for flattened assembly STEP imports).
- `compare_assemblies` — objective assembly diff (component set, per-component transforms to ≤1 µm, mate count + types, mass properties) with the `verified` verdict.

### Routing (electrical wire harnesses)
Needs the **SOLIDWORKS Routing** add-in (SOLIDWORKS Premium), loaded at start-up (Tools › Add-Ins). These tools drive it without clicks: the PropertyManager pages Routing opens are accepted with `RunCommand(PmOK)`. A harness is modelled as: connection points on the connector parts → wires from a from-to list → route geometry per bundle → wires routed, each with its cut length.
- `routing_status` — read-only: add-in state, library locations, from-to header definitions; a part's routing points and component type; an assembly's route sub-assemblies, and one route's wires (from/to `REF.pin`, cut length, segments, errors such as `not_routed` / `violates_bend_radius`) and segments (length, bend radius, bundle diameter), and per wire its sharpest turn at a route node (`max_kink_deg`, `sharp_bends`: kinks SOLIDWORKS does not check); connectors' connection points and stub ends in assembly coordinates (`connectors`); per-end termination allowances added to the cut lengths (`terminations` → `total_cut_length_mm`); the wire table written to a CSV (`csv_path`), compared with an earlier one (`compare_to`: previous length and delta per wire); `stub_check`: the connection points the wires use and the stubs no longer on the route sketch (a connector moved after the import); `compact` keeps only the wires with problems. With `from_to`, compares that from-to list with the route's copy of its last import (`from_to_check`: wires added / removed / changed, file newer than the import). `terminations_table` (a CSV per housing / part number) with `terminations_map` (`auto`: matched to the route's connectors by part file name, configuration or instance name) fills `terminations` and reports `terminations_source`.
- `add_routing_point` — makes the active part a Routing connector / clip: a connection point (CPoint) on the cable exit face (by index, or found from the exit direction) at a point, or a route point, and the component type.
- `connector_cavities` — read-only, active connector part: the cavities on its wire-exit face (openings of the most common size), sorted into a grid as seen from the wire side and numbered from a corner (input of `add_connector_pins`).
- `add_connector_pins` — one connection point per cavity on a connector part, each with its pin number (`ElectricalPinID`), so wires fan out from their own cavities and attach by pin; pins may exit on several faces (a direction per pin, e.g. a two-ended splice); replaces existing points on request.
- `make_routing_clip` — makes a clip / tie mount part a Routing clip as the Routing help asks: two route points on the bundle axis, the axes `Clip Axis` and `Axis of Rotation`, a `FilterSketch` (`NominalDiameter` / `InnerDiameter` / `OuterDiameter`) and one configuration per bundle size whose route points sit at the seat height plus half that bundle's diameter; component type clip.
- `import_from_to` — wires from a from-to `.xlsx` (`ImportFromToList`): sets the connectors' reference designators, fills empty from-to header definitions (an empty one makes every import fail), creates the route sub-assembly with a stub per connector (optionally replacing an older route and its files, shown only in the given configurations), optionally converts the guidelines, routes the wires and reports them.
- `route_path` — draws route geometry (a polyline with tangent bends, like `create_3d_path`) in a route, one bundle per call or many at once (`paths`), with per-cavity fan-outs from connector stubs to a join node (`fan_out`: each wire straight out of its cavity, one bend at its radius, axial or turned toward a bundle direction); shared end points join into branches; refuses an end placed on a corner a fillet removed, draws near-straight corners sharp, refuses a polyline leaving a node (stub end, join, breakout) more than `max_kink_deg` off the straightest segment there (`SHARP_JUNCTION`; fan-out joins default to legs within that angle); `dry_run` reports the geometry without drawing; on exit routes the wires (optionally setting given wires' paths, `wire_paths`) and returns their cut lengths.
- `check_path_clearance` — checks a candidate bundle path (or a trunk and its branches) for interference in the active assembly before anything is drawn: a temporary tube is inserted, checked and removed; each hit is located on the path (leg, distance along it, `path_name`); `frame_component` takes the points in a component's frame; `paths_file` / `names` read paths from a plan or probe file; selections over `max_paths` are split into batches and merged. `limit` also caps `ignored_hits` (count and per-component groups are reported when cut). With `grid_file` it probes offline against a saved occupancy grid (`find_corridor` `save_grid` / `occupancy_grid` `out_path`): per path clear, minimum clearance, hit runs by leg and distance along the filleted curve, outside-grid runs; no SOLIDWORKS call, accurate to about one voxel. `include_hidden` defaults to true; a saved `grid_file` is decoded once per file version.
- `plan_probe_sizes` — walks every from-to wire of a route through a plan's path tree (stub ends and fan joins), sizes each path's outside diameter by a covering rule, and writes a probe file for `check_path_clearance(paths_file=...)`; also predicts each wire's routed length before drawing (filleted paths + fan legs + stubs, `predicted_lengths`, with `terminations` the totals) and compares builds of the same harness (`variants`) against `tolerance_mm`. A branch starting partway along another path splits that path there (per-piece sizes, `junctions`).
- `check_plan` — one call per plan iteration: route_path dry run (only the problems: sharp junctions, no room, cycles), `plan_probe_sizes`, then a probe offline against a saved grid (`probe='grid'`) or live in the top document (`probe='live'`, batches, then back to the route's document); one compact verdict, the full JSON and the probe file in `out_dir`. `include_hidden` (default true) for the live probe.
- `plan_from_route` — reads a drawn route (or plain 3D sketches) back into a `{fan_out, paths}` plan file: branches split at nodes, stubs and fan legs dropped (joins filled in), paths ordered for `route_path`; `lengths=True` gives the wire lengths of a sketch-only route along the plan.
- `find_corridor` — finds diverse, bend-radius-feasible filleted bundle polylines from `start` to `end` over an `occupancy_grid` (or a saved `grid_file`), returning ranked candidates and `probe_paths` ready for `check_path_clearance`. `include_hidden` (default true) for its own grid.
- `flatten_route` - flattens an electrical route (manufacture / annotation formboard layout) into a configuration of the route assembly and checks every segment's flat length against the 3D one.
- `route_drawing` - 2D harness drawing of a flattened route: flat view at 1:1 (auto sheet), connector labels, bundle lengths, circuit summary and one pin table per connector; saves the .SLDDRW and an optional PDF.
- `route_covering` — lists, adds or removes coverings (sleeving, tape) on an electrical route's segments, chosen by id, wire set or wire count (whole segments; Split Route / Fixed Length Covering are GUI-only); exports them keyed by wire set and imports them back after a redraw renumbered the segments. An empty export never overwrites an existing file and reports `wires_without_path`.
- `route_follow` — redraws a route after its connectors moved: exports the coverings, re-imports the from-to list, moves the free ends of the bundle plan onto the new stub ends / fan joins, dry-runs, draws and re-applies the coverings, returning a short summary with per-step `timings_s`. With `reimport` and `draw` in one call it refreshes a route whose from-to list changed and reports each wire's `length_change`. The plan's shape is checked first (named paths, `bend_radii` count = corners, points, `lead_points` keys): a malformed plan fails before the model is touched. `max_follow_move` stops before any draw (checked before the re-import when possible) when a free end would move further; `document` activates the route's assembly first.
- `route_bundle_lengths` — read-only: one length per bundle of a harness drawing from a routed route (`routing_status`): route segments grouped by wire set (`exact_set`), connector stub + fan legs on end bundles (`end_leg`), least squares with a weak segment prior for bundles the route does not match (`lsq`); returns matrix rank, per-wire residuals, warnings (negative or short bundles, wires in no bundle, non-path bundle sequences) and an optional CSV.
- `route_guidelines` — converts a route's guidelines into SOLIDWORKS' own auto paths (`ConvertGuidelinesToRoute`).
- `start_route` — starts a route at a connection point without a from-to list (cable only, no wires).

### Analysis pipeline & IR round-trip
These tools implement the reverse-engineering loop — *"the LLM proposes, the round-trip decides"* — that reproduces an existing part from a CAD-neutral Feature Graph IR and objectively verifies the result.

- The IR-generation recipe is served as **MCP resources**, not a tool (since 2026-07-30): `recipe://usage/index` indexes one `recipe://usage/<section>` per rule section (mapping/canonicalization/forward/reverse/verification/…), and `schema://feature-graph` + `schema://analysis-artifact` serve the two contracts. The model reads these before writing an IR. They are near-static, identical for every caller, and carry `ttlMs`/`cacheScope` freshness hints — which is why they are resources: the retired `get_recipe` tool cost ~2.4 KB of the tool list on every single turn, read or not.
- `save_analysis` — writes an **analysis artifact** for a part or assembly file (feature recipe / component + mate tree, driving parameters, and an optional Feature Graph IR block) to `<folder>/.solidpilot/`.
- `rebuild_from_ir` — the **reverse** IR door: runs an artifact's IR block through the deterministic compiler to rebuild the part — or assembly — in a fresh document, and warns when the source file has changed under the artifact (`source_stale`).
- `submit_feature_graph` — the **forward** IR door: builds a part or assembly from a Feature Graph supplied directly by the model (design intent, no original to copy), through the *same* compiler — two doors, one compiler.
- `compare_parts` — objective two-part diff (topology, volume, area, center of mass) with the project's `verified` verdict (topology-exact **and** |ΔV| ≤ 1% **and** |ΔA| ≤ 1%). `detail='features'` lists feature-tree differences (added / removed / suppressed / reordered features, dimensions old -> new, equations).

### Drawing
The drawing tools were added after the initial part-modeling set and are now a substantial — though still maturing — capability. They are enough to take a model to a dimensioned multi-view drawing, and to read a drawing back for reverse-engineering.

- `create_drawing` — creates a drawing document (A3 sheet).
- `add_drawing_view` — adds a model view: `front`, `top`, `right`, `isometric`, `back`, `bottom`, `left`; orthographic views default to Hidden-Lines-Visible per drafting convention (`display_mode` overridable).
- `add_flat_pattern_view` — adds a sheet-metal **flat-pattern** view (the unfolded blank with bend lines and bend notes); the correct, standard way to detail sheet-metal parts.
- `auto_dimension_drawing` — transfers the model's driving dimensions into the views (the "Insert Model Items" automation) — the robust alternative to placing dimensions by coordinate.
- `auto_center_marks` — automatically inserts center marks and centerlines on every hole/slot.
- `add_hole_callout` — adds a hole callout on a hole edge.
- `add_drawing_dimension` — adds a single dimension by sheet coordinate.
- `add_section_view` — section view along an existing edge or a drawn cut line — the standard way to expose and dimension internal/blind features (one section per distinct internal-depth axis).
- `analyze_drawing` — the **drawing → part front end**: reads a **2D technical drawing file (.DXF or .DWG)** and either builds the part from it or hands over the evidence to build it. A .DWG is converted to DXF automatically. What it extracts: per-view scale (already applied, so every number is true model mm), detected views with a per-primitive **edge class** (visible / hidden / section cut line / centre), contours **chained into closed loops** (strictly — a loop is a fact, and where a junction is ambiguous the chain stops rather than guessing), exploded curve fans collapsed back into **parametric ellipses** under a measured residual gate, view alignment pairs, dimensions carrying the string the CAD system actually **printed** (which arbitrates over the stored value — a DWG round-trip corrupts angles and radii, and a hand-typed Ø prefix on a linear dimension re-types it as a diameter), the **title block as a parameter table** (`frame_notes` — length, material, weight, projection standard), text inside note **blocks**, and sheet-metal bend notes paired to their bend lines on three independent channels. It answers in one of two shapes, and the reader chooses: `DIRECT_BUILDABLE` + a compact summary (then `mode='build'` builds it in one call), or `NOT_DIRECT | <reason>` + the **whole analysis** in one answer, for the model to read under `get_recipe('reverse')`. One format: the summary/pull split was retired in 2026-09 on its own measurement — with the compact wire form the complete artifact is smaller than a summary plus the pulls it forced, on every sample. Anything it cannot attribute is reported as skipped — never guessed, and `sheet.not_read` states which entity classes it could not read at all. _(The older reader for native SolidWorks drawings survives as `analyze_slddrw_test` — test/reference only: a .SLDDRW is model-linked, so if you have one the part already exists.)_

### Export
- `export_document` — STEP, IGES, STL, **PDF, DWG, DXF** (PDF/DWG/DXF require a drawing document).
- `batch_export` — batch export.

---

## Installation and Running

### Requirements
- Windows and **SolidWorks 2026**.
- **.NET Framework 4.8** and MSBuild for the execution layer (ships with Visual Studio 2022).
- **Python 3.x** and the official **MCP Python SDK v2** (`mcp>=2.0.0`, protocol `2026-07-28`) for the
  adapter (Python dependencies are installed via `requirements.txt`).
- An MCP-capable AI client (e.g. Claude Desktop; OpenClaw, OpenAI-based agents, and local LLMs are also targeted).

### Execution layer (C#)
Build the solution:

```
& "C:\Program Files\Microsoft Visual Studio\2022\Community\MSBuild\Current\Bin\MSBuild.exe" execution\solidworks\SolidworksExecution.sln /t:Build /p:Configuration=Debug
```

Run the server (headless, `http://localhost:5000`):

```
Start-Process execution\solidworks\SolidworksExecution\bin\Debug\SolidworksExecution.exe -WindowStyle Hidden
```

### Adapter (Python)

```
cd adapters/claude
pip install -r requirements.txt
python server.py
```

The adapter connects to the execution layer at `EXECUTION_BASE_URL` (default `http://localhost:5000`; override via `.env`).

**Profiling (opt-in).** With `SOLIDPILOT_PROFILE=1` in the adapter's environment (or `.env`), every tool call appends one JSON line to `profile_<start>_<pid>.jsonl` in `SOLIDPILOT_PROFILE_DIR` (default `<TEMP>/solidpilot_profile`): tool, argument digest (file paths cut to their base name), duration, status, job id and each execution-server call with its queue wait, execution time and phase spans (open, rebuild, each route polyline drawn, import, interference solve, ...). `python adapters/claude/profile_summary.py` prints totals, counts, p50 and max per tool, per server call and per phase. Off by default at no measurable cost.

### Registering with an AI client (How to Install)

The adapter is registered with an MCP-capable AI client, which launches `server.py` itself. For **Claude Desktop**, the config file is at:

```
C:\Users\<username>\AppData\Roaming\Claude\claude_desktop_config.json
```

Add the following entry under `mcpServers`:

```json
"SolidPilot": {
  "command": "C:\\Users\\<username>\\AppData\\Local\\python\\bin\\python.exe",
  "args": ["C:\\Users\\<username>\\Desktop\\MCP Server\\adapters\\claude\\server.py"],
  "cwd": "C:\\Users\\<username>\\Desktop\\MCP Server\\adapters\\claude"
}
```

Update the path to match your own system.

**Restart Claude Desktop after any config change.**

> Because MCP is an open standard, OpenClaw, OpenAI-based agents, or clients running a local LLM can connect the same way by pointing to the same `server.py` adapter.

---

## Project Status

SolidPilot is a **working prototype / early alpha**. The low-level tools have been verified end-to-end against live SolidWorks; all COM calls are serialized on a single dedicated STA thread.

**Parts:** the part-modeling surface is the most mature — sketches, extrude/revolve/sweep/loft, fillets/chamfers, patterns, sheet metal, reference geometry, plus editing (`modify_dimension`, `edit_feature`) and rich analysis. Initially only the tools needed for part creation existed.

**Technical drawing:** added later and now a real (if still maturing) capability — multi-view drawings, section views, model-item auto-dimensioning, center marks, hole callouts, sheet-metal flat-pattern views, and a drawing reader. **Model → drawing** has been demonstrated on real production parts (a five-view dimensioned drawing incl. two orthogonal section views placed from analysis alone). Known limitation there: the auto-dimension pass is drafting-blind (it can omit or mis-place dimensions and dimension hidden edges) — a smarter dimensioning layer is on the roadmap.

**Drawing → model** is the direction that changed most recently, and it now works from a **drawing FILE alone** — no model, no SolidWorks drawing document, just the .DXF/.DWG a supplier would send. The reader (`cad-planner/drawing/`, the only module that touches DXF) chains contours into closed loops by strict degree-2 endpoint matching, pairs bend notes to bend lines, reads the title block as a parameter table, and takes each dimension's *printed* string as ground truth. Reconstructed so far: four in-house samples (two sheet metal, two machined) to **exact topology** against their originals, and five real production manufacturing sheets — A4/A3/A1, scales 1:1 to 1:10, three different title-block templates — each verified against its own stated weight to **≤ 0.02%**, including a 6.69 m three-bend plate and a break (interrupted) view whose drawn length is not the part's length. Honest limits: ortho views do not fully chain yet (a feature silhouette ending mid-edge is a T-junction, where the chainer stops rather than guess — an unresolved contour is reported as a gap), the projection standard is read from config rather than detected, and machined parts still need the model to do the engineering reading.

**Assembly:** the assembly surface now works end-to-end — creating assemblies, inserting components with full transforms, index-based mating, deep structural readback (`analyze_assembly`), and objective verification (`compare_assemblies`). An assembly IR sub-vocabulary (components + mates) has been added to the Feature Graph schema, and real sample assemblies (up to ~17 components) have been reproduced from their IR to a `verified` match: exact component sets, transforms to sub-micron, matching mate counts and types.

**Feature Graph IR + compiler (the strategic core):** now the project's spine and **working**. The IR schema (`cad-planner/contracts/feature-graph.schema.json`) and a deterministic Python compiler (`compiler/solidworks/pycompiler`, lowering + a **v0 reference resolver** built on geometric anchors) run every rebuild through one code path, with an offline test suite (no live SolidWorks needed). Via the reverse round-trip — `analyze_model` → an LLM-proposed IR → `rebuild_from_ir` → `compare_parts` — real production parts have been reproduced from their IR to a `verified` match, spanning revolves, circular patterns, both chamfer modes, lofts, and multi-bend sheet-metal forms. Each part is rebuilt in a fresh document and checked against the original by exact topology and mass properties before it counts as verified. Growing the IR vocabulary from real parts is how it advances; this effort has its own ledger (`logs-ir.md`).

The open problem — and the project's real research risk — is a **durable reference resolver**: the v0 geometric anchors reproduce a part exactly in a fresh document but do **not** survive upstream edits (a changed dimension moves the anchors). Making semantic references (`top_face`, a specific edge) robust across topology changes is the make-or-break module still ahead.

> **Two IR doors, one compiler.** The *reverse* door is `rebuild_from_ir` (reproduce an existing part from its artifact). The *forward* door is `submit_feature_graph` (build from design intent, with no original to copy) — now **live and gate-free**, and proven on real geometry: swept solids matching πr²·L to six digits, composed pattern grids, elliptic prisms, and sheet-metal flanges. Both doors execute through the same `pycompiler`, so every lesson from one improves the other. Note that having the forward door is *not* the same as collapsing the low-level surface beneath it — the 40-odd low-level tools still stand, and retiring them waits on the reference resolver below.

**Testing:** four automated suites run fully offline (no SolidWorks needed) and in CI on every push — a **tool contract test** (`adapters/claude/tests/test_schema_contract.py`) that fails on any tool/parameter drift between the adapter (`server.py`) and the execution contract (`tool-schemas.json`); an **IR contract test** (`compiler/solidworks/pycompiler/tests/test_ir_schema_contract.py`) that fails on any vocabulary drift between the IR schema — which doubles as the capability registry — and the validator that enforces it, in both directions; the **compiler suite** (`compiler/solidworks/pycompiler/tests/`) covering IR validation, lowering, and reference resolution against a fake execution port; and a **drawing-reader gate** (`cad-planner/drawing/tests/`) that diffs the draw-dialect vocabulary both ways and re-chains frozen DXF fixtures from raw primitives, validating the IR it emits against the compiler's own validator so the reader cannot invent vocabulary the compiler could not build. Behavioral verification of the CAD operations themselves is manual against live SolidWorks, by design.

Notes:
- The Python MCP adapter does not hot-reload while running; after editing `server.py`, the MCP server must be reconnected.
- Because SolidPilot drives a live SolidWorks GUI session, the analysis tools may occasionally wait for a click in SolidWorks before proceeding, and after a very long analysis the MCP tools can start returning errors (a client-side limit); in either case, tell the assistant to retry and it will continue.

---

## Roadmap

The project is under active development. The Feature Graph IR and deterministic compiler now work for parts (verified end-to-end on real production parts); the main next goals:

- **Durable reference resolver / persistent naming** — the critical module: making semantic references (`top_face`, a specific edge) survive dimension and topology changes, not just fresh-document replay. The current v0 geometric anchors are exact but edit-fragile.
- **Assembly depth** — the assembly core (insert, mate, analyze, IR round-trip) works; remaining work is subassembly hierarchies as first-class IR, mates for deformable/seated parts (e.g. o-rings in grooves), and assembly drawings / BOM.
- **Analysis pipeline breadth** — a folder scanner (batch-analyze a directory of parts/drawings into artifacts), an AI pass that generates IR per category with a coverage report, and pattern reuse across verified IRs (parametric rebuilds without an LLM).
- **Collapsing the tool surface** — the forward door (`submit_feature_graph`) is live and the IR now covers the whole part-modeling surface, so the remaining step is retiring the low-level tools beneath it. That is where the token-cost win of this architecture is actually realized; it waits on the resolver, since a single-tool interface is only usable if its references are durable.

Coming soon in existing areas:

- **Technical drawing:** the core tools exist; remaining work is a drafting-aware dimensioning layer (deterministic section planning, correct dimension placement), GD&T / datums, title blocks, detail views, and a bill of materials (BOM).

---

## Contributing

For contribution guidelines, development environment setup, and the guide to adding new capabilities, see [CONTRIBUTING.md](CONTRIBUTING.md).

---

## License

Copyright (c) 2025–2026 Çağatay Bakan.

SolidPilot is free software, licensed under the
[GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0).

You may use, study, modify, and distribute it freely. Because SolidPilot is
server software, the AGPL's network clause (§13) applies: **if you run a
modified version and let others interact with it over a network, you must offer
those users the complete corresponding source of your modified version, under
the same license.** See the [LICENSE](LICENSE) for the exact terms.

### Commercial / proprietary licensing

The AGPL's copyleft obligations do not suit every organization. If you want to
embed SolidPilot in a **closed-source or proprietary product**, or otherwise
cannot comply with the AGPL, a separate **commercial license** is available.
Contributions are accepted under the project [CLA](CLA.md), which keeps this
dual-licensing option open.

**Interested in a commercial license, a pilot, or a test/evaluation program?**
Get in touch and we can arrange the right terms:

Email: **[cagataybkn@gmail.com](mailto:cagataybkn@gmail.com)**
