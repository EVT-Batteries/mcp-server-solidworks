# SolidWorks API lessons: Routing add-in

Code: `Services/SolidWorksService.Routing.cs` (and `RouteBends.cs`, `RouteCovering.cs`). Interop
`SolidWorks.Interop.SWRoutingLib` is referenced with `EmbedInteropTypes=True` (no extra DLL in
`bin/Debug`); use its interfaces (`IRouteManager`, `IElectricalRoute`, `IWire`, `IAutoRoute`,
`IRoutingComponentManager`), inline its enums. API help: `api\routingapi.chm` (see
`build-and-test.md` for decompiling).

## Add-in and route edit mode

- `IAssemblyDoc.GetRouteManager()` is null when the add-in is not loaded. Routing PropertyManager
  pages (Route Properties after `StartRoute`, the pages after `ImportFromToList`) are accepted
  with `ISldWorks.RunCommand(-2 /* swCommands_PmOK */, "")`.
- `AddToRoute`, `GetAutoRoute` and drawing in the route sketch need route edit mode: select the
  route feature (`Route1`, type `FabricatedRoute`; skip the `Route Parts` FtrFolder) via
  `IComponent2.FirstFeature` walk, `IRouteManager.EditRoute()`; leave with `ExitRoute()` +
  `IAssemblyDoc.EditAssembly()`. The route sub-assembly sits at the identity, so route-sketch
  coordinates are top-assembly coordinates.
- **Check `Select2` before every `EditRoute()`**: without a selected route, `EditRoute()` opens
  its PropertyManager ("Select an existing route assembly") and waits for a pick, so the call
  hangs until someone cancels it in the GUI. The selection fails silently typically right after
  `import_from_to` (which leaves the new route in edit). Every call site refuses with
  `SELECTION_FAILED` (or skips with a warning), and with `WRONG_DOCUMENT` when the route is not a
  direct child of the active assembly (`RouteNotEditableHere`).
- Wires, cut lengths and route properties (`IRouteManager.GetElectricalRoute`) are readable only
  while the route component is edited: select it, `EditAssembly()`, read, `EditAssembly()` again.
  `RouteWires()` the same way.
- `ExitRoute` makes SOLIDWORKS rewrite the route's `-segmentList.xml` (renumbered jog-point IDs)
  on disk at once. For read-only work, read the route sketch through the route component
  instead: walk its features (and sub-features) for the `3DProfileFeature` and take
  `GetSpecificFeature2()` as `ISketch`. Its coordinates are top coordinates.
- **Read route sketches in bulk** (`SketchRead.cs`): `ISketch.GetLines2(1)` (12 doubles per
  line: 6 header values, start, end) and `GetArcs2()` (16: header, start, end, centre,
  direction) return every line / arc in one call, in `GetSketchSegments` order, bit-identical to
  `GetStartPoint2().X/Y/Z` (656 segments: 0.03 s instead of 18-37 s). `ReadSketchSegments`
  matches them to the segment objects by `GetType()` and keeps `ConstructionGeometry` per
  segment; a single segment reads one point per call with the old array getters
  (`ISketchLine.GetStartPoint()`). The segments that `IElectricalRoute.GetSketchSegments(id)`
  returns are the same objects as those of the sketch read through the route DOCUMENT
  (`routeComp.GetModelDoc2()`), not through the component. Read the sketch and each route
  segment's objects once per call and pass them on (`RouteReadData`, the memo in
  `ReadElectricalRouteCore`): a second read costs the cross-process traffic again.
- **Drawing a route sketch**: with `AddToDB` on, `ISketchManager.DisplayWhenAdded = false` and
  `IModelView.EnableGraphicsUpdate = false` around the polylines (restored in `finally`, then
  `GraphicsRedraw2`): `draw_polyline` 73-95 s for 491 points in five runs against 103 s in one run
  without, same geometry. `ISldWorks.CommandInProgress = true` on top gave no measurable gain.
- Resolve every component before reading or editing routes: large-assembly mode keeps 1000+
  components lightweight even with `OpenDoc7` LightWeight false, and a lightweight connector
  cannot be resolved by the wires' Component Reference (Edit Wires shows "'From' or 'To'
  component was not found" and the wire paths are lost, magenta).
- **Replacing a route**: `import_from_to(replaces=...)` cannot delete a route that is still being
  edited (a failed `route_path` leaves it open): call `route_path(points='[]', exit_route=True,
  route_wires=False)` first. A route assembly SOLIDWORKS still holds may survive the file
  deletion: check `git status` for leftovers.

## From-to import

- `ImportFromToList` returns false (GUI: "Some header definition(s) are not specified") while any
  from-to header definition is empty; SOLIDWORKS does not keep them (a fresh install and even
  each session drops Cable / Core / Other): fill the empty ones with
  `IRoutingSettings.SetFromToListHeaderDefinitions` before every import. `SetFromToListHeaderDefinitions`
  never keeps "other" and the import does not need it.
- It also returns false when row 1 of the list holds text or a Pin cell is empty (an empty Partno
  is fine, but that connector gets no stub: `AddToRoute` its CPoint).
- It always creates a NEW route sub-assembly (`Harness_<n>`), also with existing connectors (diff
  the route sub-assemblies before / after). With connectors already placed, their
  `ComponentReference` matches the list's From/To Ref and no component library is needed.
- The import writes `Harness_<n>-<asm>.SLDASM` plus its fromToList / segmentList XML next to the
  assembly at once; a failed import still uses up a number, and a deleted route leaves its files
  behind (delete them).
- The route sketch is under-constrained: `AddToRoute` / new geometry lets the solver move earlier
  points by a few um, so `route_path` snaps its end points onto the current sketch points and
  merges at 10 um.
- A Routing stub is drawn where its connection point was at the from-to import and does not
  follow the connector afterwards (no error anywhere). `routing_status(check_stubs)` compares
  each used connection point with the route sketch's points (mapped by the route component's
  transform, so a nested route works too).

## Connection points

- `InsertConnectionPoint` needs the exit face (mark 1) and a sketch point (mark 1);
  `InsertRoutePoint` with only a sketch point selected creates nothing (opens its dialog).
  Without the Routing add-in loaded `InsertConnectionPoint` returns false and creates nothing,
  with no error (it looks like a geometry problem; the add-in had not loaded in a new SolidWorks
  session): `add_connector_pins` checks `GetAddInObject(Routing CLSID)` first and fails with
  `ROUTING_NOT_LOADED`. A point on an annular end face (the centre in the hole) works once the
  add-in is loaded.
- `IFeatureManager.InsertConnectionPoint`'s string arguments are the ribbon-cable schematic pin
  and pipe specification, not the electrical pin. The pin is
  `IConnectionPointFeatureData.ElectricalPinID` (and `PortID`), set on `feature.GetDefinition()`
  then `feature.ModifyDefinition(def, doc, null)`: it returned false every time, yet the value
  was kept (read it back after a rebuild). `Location` / `Direction` are `double[]` in part
  coordinates. A connection point's `GetParents()` did not list its point sketch: find the
  point-only sketches whose children are the connection points instead. The point may lie in a
  cavity opening (off the face material); the face only gives the direction.
- A plug whose only connection point sits on its mating face can be mated backwards in its
  header with no error anywhere: that is why a per-connector placement check (which face of the
  plug sits in the header; the face with the connection points must point away) is wanted.

## Drawing, bends, cycles

- **Fan geometry**: the first leg out of a plug must hold the fan-out (join distance) plus the
  first bend's tangent r tan(theta/2); on short legs move the first bend out a few mm.
  Concentric turn fans are kept to short spans (`concentric_max_span`, 8 mm): on a long row
  turning edgewise their radii grow to the row width (a 22-way header: 50 mm radii, legs over
  200 mm), so such rows keep the staggered fan. `converge` exists because a single-bend axial fan
  joins `offset / tan(14 deg)` out (84 mm for a 42 mm wide 2-row header) while converge legs join
  about 39 mm behind the stubs; a turn fan along the row instead makes the wires differ by about
  the row width. Raise `lead` on one fan to pass its elbow over a neighbouring fan's legs.
- A one-pin `fan_out`: `SmoothFanLegs` put the join on the leg's last bend, whose vertex the
  fillet removes, so a bundle started there failed `END_NOT_ON_ROUTE`; a single used cavity now
  gets its leg extended 3 mm straight past the last point (`single_cavity` in the fan report).
- `IWire.GetRouteErrors` reports `violates_bend_radius` against the wire library's
  `MinBendRadius`, for the innermost wire of the bundle: an arc of exactly the minimum radius is
  flagged. Sharp corners where bundles meet at a breakout or a stub end are not: a node of the
  route sketch is not an arc, so a wire turning there at any angle (90 deg and more seen) routes
  with no error. `RouteBends.cs` computes each wire's kink at every node of its path from
  `IWire.GetRouteSegmentIDs` and `IElectricalRoute.GetSketchSegments(id)` (chain each segment's
  lines / arcs by end points; two segments of the wire sharing a terminal point = a node; the
  segment ids are not ordered along the wire, so match by points), and `route_path` checks the
  same before drawing (`SHARP_JUNCTION`).
- **Closed cycles in `3DSketch1`**: the Routing solver (`ExitRoute()` / `RouteWires()`) hangs
  indefinitely at 100% CPU when the 3D route sketch contains a closed loop (e.g. two local
  Y-fillet branches plus a straight backbone bar sharing the same vertices). `RouteCycles` in
  `RouteBends.cs` checks the endpoint graph before drawing and refuses cyclic sketches with
  `ROUTE_CYCLE` (and reports `cycles` / `cycle_count` in `dry_run`).
- `IWire.SetRoutePathForWire(segment ids)` returns 0 on success, 2 (failed) when SOLIDWORKS
  rejects the path. It refused every wire whose end was itself `mismatched_to_component` (a wire
  attached to the wrong connector after `RouteWires`), even with the exact segments of a
  correctly routed twin; it is not a fix for that case.

## Flatten and drawings

`flatten_route` / `route_drawing` (`IRouteManager.CreateFlattenRoute`, 2011 signature):

- Select the route component in its parent assembly before `CreateFlattenRoute`. With
  `drawingOption=false` it returns 0 (`swFlattenRouteErrorType_e` 1-4 are errors) and adds a
  `<Type>FlattenedRoute<n> - <config>` configuration, a planar 3D sketch, a FlattenedRoute
  feature and a virtual `Flattened_Cable^<route>` part; the 3D route is untouched. With
  `drawingOption=true` it throws RPC_E_SERVERFAULT before the first table whenever the connectors
  belong to the parent assembly; moving them into the route sub-assembly
  (`IAssemblyDoc.ReorganizeComponents`) did not help, and the 2022+ "external connectors" option
  has no API parameter.
- `IRouteManager.GetElectricalFlatRoute` takes the FlattenedRoute FEATURE name, not the
  configuration name, and needs the route assembly active in the flat configuration.
- A drawing view shows the flat cable only when created while the route assembly SHOWS the flat
  configuration (`ShowConfiguration2`, restore after); a view switched afterwards through
  `ReferencedConfiguration` kept the 3D cable (empty-looking view). Save the route assembly
  first: an unsaved flatten does not show in a view.
- `IElectricalFlatRoute.GetConnectorData` finds no parent-assembly connector by any name: locate
  each wire end through its stub (the segment touching the connection point), then take the end of
  that segment's flat sketch FARTHEST from the wire's other segments. Flat legs meet the bundle
  through short splines that can belong to another segment, so "the end not coincident with
  another segment" picks the wrong end.
- Circuit summary: `IView.InsertBomTable4(false, x, y, 1, 2, flatConfig, <circuit-summary>.sldbomtbt,
  ...)` lists every wire; the standard BOM template listed only some wires. Keep
  `UseAnchorPoint=false`: true moves the table to the sheet format's BOM anchor. The connector
  table template must be a `.sldbomtbt`, not a `.sldtbt`. A note's anchor
  (`IAnnotation.SetPosition2`) is its top-left corner.

## Clips

`make_routing_clip` (`Services/SolidWorksService.RoutingClip.cs`) follows "Requirements for Using
Cable Clips" in the Routing help (`sldpiping.chm`): seat plane, two route points, `Clip Axis`,
`Axis of Rotation`, a `FilterSketch` with the diameter dimensions, one configuration per size.

- `InsertRoutePoint()` with a sketch point selected only opens its PropertyManager;
  `RunCommand(-2 /* PmOK */, "")` right after it creates the feature. `InsertAxis2(true)` with
  two sketch points makes the axis through them.
- `IDimension.SetSystemValue3(value, 3, names)` sets specific configurations (2 is ALL).
  `GetSystemValue3(3, names)` returns the values of that configuration's last rebuild: when
  another open assembly has the configuration loaded it returned the old values although the new
  ones were stored. Call `IModelDocExtension.ForceRebuildAll()` before reading back.
- `AddDimension2` opens the Modify box unless toggle 10 (`swInputDimValOnCreate`) is off: switch
  it off for the call and restore it.
- `InsertRefPlane(8 /* distance */, d, ...)` on a selected plane may land on either side (add 256
  `OptionFlip` for the other): read the new plane's `IRefPlane.Transform` (`ArrayData` 9..11 =
  origin), check the side and retry flipped.
- No "route through clip" in the API: `IAutoRoute.CreatePointToPointAutoRoute` joins a route
  point and a clip axis only with a spline or orthogonal segments. A `route_path` polyline passes
  a clip when it runs through the clip's two route points; SOLIDWORKS ties a route to a clip only
  when the clip is a component of the route sub-assembly or of its parent.

## Coverings

`Services/SolidWorksService.RouteCovering.cs`: `IRouteProperty.CreateCovering` then
`AddCovering(cov)` attaches a copy; set Name / PartNumber / OuterDiameter / Color on
`GetCovering()` after adding (set before, OuterDiameter read back 0). `RemoveCovering()` has no
argument and returns void. Whole segments only: Split Route, Fixed Length Covering, Add Bends and
Repair Route are not in the Routing API. `AddCovering` / `RemoveCovering` do not set SOLIDWORKS'
dirty flag (`GetSaveFlag`) on the route sub-assembly, so `save_document` on the parent skipped
saving coverings (`saved_references: 0`) until `RouteCovering` called `IModelDoc2.SetSaveFlag()`
on the route document.

## From the SOLIDWORKS 2026 Routing help (read against the Routing API help)

GUI behaviour the help documents, mapped to the API. Untested items say so; test before relying.

- **`ImportFromToList(useExistingAssembly=true)` imports into an existing route sub-assembly**
  (GUI: Overwrite / Insert / Update data); connectors already placed are found by Component
  Reference either way, and `searchAllSubAssemblies` extends that to sub-assemblies. The GUI's
  "Update data" and its options (delete segments with no data, delete connector, replace
  component, delete segments and create guidelines) and Re-Import From/To have no API: an
  in-place re-import through the API is untested. Header definitions accept alternatives
  separated by `;` without spaces (`PartNo;PN`). The from-to Wire name is information only;
  Wire Spec must match the cable library's Part number.
- **`IWire.FromComponentReference` / `ToComponentReference` / `FromPinReference` /
  `ToPinReference` are get/set** (the GUI's "Re-Route Wire(s)"; API example "Swap To and From
  Components on Each Wire"). Untested: may re-attach a wire whose end does not match instead of
  `SetRoutePathForWire`.
- **Route points on electrical connectors and flexible fittings need a sketch point AND a planar
  face** selected (help "Adding a Route Point"); may be why `InsertRoutePoint` with the point
  alone created nothing. Untested.
- **Stubs and moved connectors**: the help updates cables only for components inside the route
  sub-assembly and driving end fittings moved by mates; the user preference
  `swAutomaticallyAddDimensionToRouteStubs` exists "to ensure that these route segments update
  correctly when you move the connectors". Untested for connectors outside the route.
- **Routing user preferences that change results**: `swUserPreferenceRoutingDouble_e.
  swSlackPercentage` (adds to every cut length; a route / segment can override it through Route
  Properties, which has no API member, stored as a route custom property); "Additional internal
  wire length" on a connection point is added to the cut length too. Toggles worth reading or
  setting: `swAutomaticallyRouteOnDropOfFlangeConnectors` / `...OfClips` (an inserted connector
  or clip starts a route), `swAutomaticallyCreateSketchFillets`,
  `swCreateRoutePartForSegmentsHavingBendRadiusLessThanMinimum`, route error checking and error
  balloons, `swSaveRouteAssemblyExternally` / `swSaveRoutePartsExternally`,
  `swIncludeCoveringsInBOM`, `swUseCenterlineDim`. File locations:
  `swUserPreferenceRoutingFileLocations_e` (library path 1, cable 5, component 6, standard cable
  7, covering 8).
- **Stubs on drop**: `IRoutingComponentManager.SetCPointConfiguration(swCPointConfig_e: AddAll
  1, DoNotAdd 2, Select 3)` sets which connection points get stubs when the part is dropped into
  a route (the help says nothing of from-to imports).
- **Bend checks**: the wire / cable minimum-bend checks flag arcs and splines only; the default
  check flags an arc under half the bundle diameter; Repair Route works on splines; Add Bends,
  Change Route Diameter and Route through / Rotate / Unhook Clip are GUI only.
- **Segment fixed length**: `IRouteProperty.GetFixedLength` / `SetFixedLength` act only on
  segments constrained to a fixed length in the GUI (right-click, adjacent segments of one
  branch). Distinct from the Fixed Length Covering (GUI only). The routing code (native C++,
  `sldroutingdveu.dll`, exported names `rtFixedLengthRouteSegmentHelper::iIsModifiableSpline`,
  `sgFixedLengthSplineControlPointData`) reaches the length by moving spline control points;
  `swSetRouteFixedLengthError_NotFlexible` = 2: line-and-arc segments cannot take it.
- **Guidelines**: `IAutoRoute` shows, selects, merges and converts guidelines to routes; the
  GUI's Join and Follow Routing Path (guidelines along a user sketch `Routing_path n`) have no API.
- **Coverings**: `ICovering` has Name, PartNumber, OuterDiameter and Color only: no thickness (a
  GUI custom covering takes thickness or OD), no density (route mass comes from the covering
  library's Density) and no "Appear in drawing", which interference detection needs: coverings
  made through the API are visual and massless.
- **Restructuring**: components must be resolved, and components from outside a routing
  sub-assembly cannot be moved into it (why `ReorganizeComponents` of the connectors into the
  route fails); the sub-assembly holding the route sketch cannot be dissolved.
- **Flatten**: `CreateFlattenRoute` lacks the GUI options "maintain 3D orientation" (correct
  fan-out lengths), include clips / inline components, length annotations and the orientation
  segment; edits in the flat never reach 3D. The GUI's default connector table template is a
  `.sldtbt`; the `InsertBomTable4` path needs a `.sldbomtbt`. A connector placed outside the
  route sub-assembly is an "External connector" on harness drawings.
  `IRoutingComponentManager.CreateEndConnectorIllustration` only opens its PropertyManager.
- **Splices**: a splice whose two wire groups arrive in opposite directions "must have two
  CPoints and one RPoint" for the GUI's splice tools.
