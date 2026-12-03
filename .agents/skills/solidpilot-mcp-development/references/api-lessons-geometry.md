# SolidWorks API lessons: sketches, features, selection, views

## Sketches and features

- **Exit the sketch on every failure**: after `Insert3DSketch` / `EditSketch`, exit in a `finally`
  (`Insert3DSketch(true)` / `InsertSketch(true)`), or the next call fails `SKETCH_ACTIVE`
  (`create_3d_path` does; `ConnectorPins.cs` and `BuildProbeSweep` not yet).
- **Fillet twin**: `adapters/claude/service_loop.py` `drawn_length` repeats `DrawFilletedPolyline`
  exactly (straight-through skip, leg slack, shared-leg scaling): change both together.

- **Selecting features**: `Extension.SelectByID2(name, "3DSKETCH", ...)` failed on 3D sketches
  that exist; select the `IFeature` object itself with `feature.Select2(append, mark)` (mark 4 =
  sweep path).
- **Exact sketch geometry**: `SketchManager.AddToDB = true` is not enough on its own:
  `Create3PointArc` still snapped arc ends onto sketch points a few mm away (in a zoomed-out view
  they fall inside the screen-space inference tolerance), giving an arc of the wrong length that
  only the solved-length check caught. Also switch off, with `SetUserPreferenceToggle(t, false)`,
  249 `swSketchInference`, 9 `swSketchAutomaticRelations`, 266 `swSketchSnapsPoints`,
  271 `swSketchSnapsNearest` and 270 `swSketchSnapsIntersections`; read each with
  `GetUserPreferenceToggle` first and restore them (and `AddToDB`) in a `finally`
  (`Path3D.cs`). Then `ISketch.MergePoints(1e-7)` joins the shared endpoints.
- **Redrawing an existing sketch**: delete its segments **and its sketch points**
  (`GetSketchPoints2`); dimensioned or related points left behind pull the new geometry onto them
  when the sketch solves, with no error.
- **3D sketch**: `Insert3DSketch(true)` enters and exits; `EditSketch()` on the selected feature
  re-enters; `CreateLine(x1,y1,z1,x2,y2,z2)`, `Create3PointArc(start, end, point on arc)`,
  `CreateSpline2(flat xyz[], true)` take model coordinates in meters.
- **Circular-profile sweep**: `FeatureManager.CreateDefinition(17 /* swFmSweep */)` as
  `ISweepFeatureData`, `CircularProfile = true`, `CircularProfileDiameter = d`, path feature
  selected with mark 4, `CreateFeature(def)`. To edit: `GetDefinition`, `AccessSelections`,
  change, `ModifyDefinition`.
- **Reading sweeps**: `ISweepFeatureData.AccessSelections` -> `Path` / `Profile` (always
  `ReleaseSelectionAccess`); segment lengths `ISketchSegment.GetLength()`, edge lengths
  `ICurve.GetLength3(UMin, UMax)` from `IEdge.GetCurveParams3()`.
- **2D sketch point coordinates** are sketch-local: map them with
  `ISketch.ModelToSketchTransform.Inverse()`, then a component's `Transform2` for assembly
  coordinates. `analyze_model(sketch)` reports 2D coordinates only; use
  `measure_curves(include_geometry=True)` for 3D.
- **Deleting a body's base feature** (e.g. a sweep) deletes every feature merged into that body.
- **Face loops**: `IFace2.GetLoops()` -> `ILoop2.IsOuter()` / `GetEdges()`;
  `IEdge.GetCurveParams3()` (`CurveParamData.StartPoint` / `EndPoint`) and
  `ICurve.GetTessPts(chord, length, start, end)`; full circles from `ICurve.CircleParams`.
- **Rebuilds**: `ForceRebuild3(false)` on a top assembly rebuilds every level and marks every
  loaded reference modified, so the next save rewrites every unchanged file. `EditRebuild3`
  rebuilds only what is out of date: use it unless asked to force.
- **Warnings with code 1**: What's Wrong and `IFeature.GetErrorCode2` give code 1 ("unknown")
  for a route (`FabricatedRoute`) warning; the reason is only in the What's Wrong dialog, which
  `RunCommand(809)` does not open for a warnings-only document. `check_rebuild` lists the
  sub-features of such an item (`GetFirstSubFeature` / `GetNextSubFeature`, sketch status and
  relation counts) and gives a route hint; the usual cause is a from-to file rewritten after the
  import (no API re-import: replace-import and redraw). `routing_status(from_to=...)` compares
  the list with the route's `<route file>-fromToList.xml` (the import's copy; its modification
  time stands in for the import date, the real source path and date sit inside the route
  assembly), and `route_follow(reimport=True, draw=True)` refreshes in one call.

## Measuring and interference

- **Interference**: `IAssemblyDoc.InterferenceDetectionManager` checks the SELECTED components
  (`IComponent2.Select4`) or the whole assembly; set its options, read `GetInterferences()`
  (`IInterference.Components`, `Volume`, `GetInterferenceBody`), then call `Done()`. Minimum
  distance: select two components, `Extension.CreateMeasure()`, `ArcOption = 1`,
  `Calculate(null)`, `Distance`; it fails on intersecting bodies.
- **Measure and multi-body components**: `IMeasure` on two selected components sizes only part of
  a multi-body component (a Routing tube has one body per segment: 151.5 mm reported for a
  0.04 mm gap). Measure body to body (`GetBodies3` + `IBody2.Select2`) and keep the minimum.
  It costs one Measure per body pair, so `MinimumDistance` (`Interference.cs`) does it only up to
  2500 body pairs and keeps the component-level value above that.
- **Probe sweeps** (`check_path_clearance`): build each probe tube as its own body
  (`ISweepFeatureData.Merge = false`); merged tubes that overlap (fan legs meeting at a join)
  failed the boolean (`PROBE_FAILED`). About 30 thin legs ending in one join point crashed
  SOLIDWORKS during the interference check ("The RPC server is unavailable"): that is why one
  probe takes at most `max_paths` (24) paths and larger selections are batched. Probe a fan's
  outer legs plus its bundle, not every leg.
- **Surface bodies**: sheet bodies (an assembly saved as part with "exterior faces") are
  invisible to `GetBodies2(swSolidBody)`, face / edge queries and interference detection;
  `analyze_model('geometry')` reports `surface_bodies` and the part box
  (`IPartDoc.GetPartBox(true)`, surfaces included).

## Screenshots and views

- `IModelDoc2.SaveBMP(path, w, h)` captures the document window (it must be visible: activate it
  first); it never writes the document.
- The named views (`ShowNamedView2`) are Y-up: a Z-up model lies on its side in 'isometric',
  which reads as "the zoom framed the wrong area" when it did not. `screenshot(up='z')` replaces
  the view rotation R by M*R (`IModelView.Orientation3`, settable; built with
  `IMathUtility.CreateTransform` from the 16-number array) with M taking (x, y, z) to
  (x, z, -y). A caption argument often arrives with a typed backslash-n: it is split there too.
- **`ViewZoomTo2`** takes the zoom rectangle in VIEW coordinates (the frame of
  `IModelView.Orientation3`, row vectors: v = p*R), not model-space box corners. The scale it
  sets is right, but the centre depends on the pan before it. Measure instead of trusting it:
  `IModelView.Transform` maps model to window pixels (rotation with y down, translation in px,
  scale in px/m: px = (p*R)*s + t) and `GetClientRect(GetViewHWndx64())` gives the graphics area
  (= the `SaveBMP` size); shift the rectangle by the pixel error / s and zoom again (one pass
  converges). `ViewZoomToSelection` frames nested components poorly too.
- **Isolating components**: setting `IComponent2.Visible = 0` on leaf components of lightweight
  sub-assemblies did not show in the capture, and setting `Visible = 1` afterwards also un-hid
  parts that the sub-assemblies' display states had hidden. Use `IAssemblyDoc.Isolate()` on the
  selection (`SetIsolateVisibility(0)` = hide the rest) and `ExitIsolate()`. Isolate hides
  components, not sketches: the 3D sketches of route sub-assemblies stay as stray lines. Switch
  `SetUserPreferenceToggle(196 swDisplaySketches / 195 swDisplayCurves, false)` for the capture
  and restore them.
