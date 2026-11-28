using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;
using Newtonsoft.Json.Linq;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.SWRoutingLib;
using SolidworksExecution.Models;

namespace SolidworksExecution.Services
{
    // SolidWorksService partial: make_routing_clip.
    // Turns the active part (a cable clip / tie mount) into a SOLIDWORKS Routing clip the way the
    // Routing help asks for ("Requirements for Using Cable Clips"):
    //   - two route points (RPoint1 / RPoint2) on the bundle axis, one at each side of the seat;
    //   - an axis through them named "Clip Axis" (picked by Auto Route / Route Through Clip);
    //   - an axis named "Axis of Rotation" (the mounting axis);
    //   - a sketch named FilterSketch with the dimensions NominalDiameter / InnerDiameter /
    //     OuterDiameter, and one configuration per bundle size with overlapping ranges, so the
    //     clip can be sized to the bundle;
    //   - Routing component type clip (electrical).
    // The route points sit on a reference plane (ClipSeat) offset from a default plane; the offset
    // is configuration specific: seat height + half the configuration's nominal bundle diameter,
    // so a bundle of that size rests on the seat.
    public partial class SolidWorksService
    {
        private const string ClipSeatPlane = "ClipSeat";
        private const string ClipPointsSketch = "ClipPoints";
        private const string ClipRotationSketch = "ClipRotation";
        private const string ClipFilterSketch = "FilterSketch";
        private const string ClipAxisName = "Clip Axis";
        private const string ClipRotationAxisName = "Axis of Rotation";

        private static double[] ClipVec(JToken t)
        {
            var a = t as JArray;
            if (a == null || a.Count != 3) return null;
            return new[] { (double)a[0], (double)a[1], (double)a[2] };
        }

        private static double[] ClipParseVec(string json)
        {
            if (string.IsNullOrWhiteSpace(json)) return null;
            try { return ClipVec(JArray.Parse(json)); } catch { return null; }
        }

        private static IFeature ClipFindFeature(IModelDoc2 doc, string name)
        {
            var f = doc.FirstFeature() as IFeature;
            while (f != null)
            {
                if (string.Equals(f.Name, name, StringComparison.OrdinalIgnoreCase)) return f;
                f = f.GetNextFeature() as IFeature;
            }
            return null;
        }

        private static double[] ClipToSketch(IMathUtility mu, ISketch sk, double[] model)
        {
            var mp = mu.CreatePoint(model) as IMathPoint;
            var sp = mp.MultiplyTransform(sk.ModelToSketchTransform) as IMathPoint;
            return sp.ArrayData as double[];
        }

        private static JArray ClipMm(double[] v)
        {
            return new JArray(Math.Round(v[0] * 1000, 4), Math.Round(v[1] * 1000, 4), Math.Round(v[2] * 1000, 4));
        }

        public ExecutionResponse MakeRoutingClip(ToolRequest request)
        {
            if (_guard.IsDuplicate(request.OperationId))
                return _guard.GetDuplicate(request.OperationId);
            if (!_guard.IsStateVersionValid(request.StateVersion))
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                    "INVALID_STATE_VERSION", "Incoming state_version does not match current state.");
            if (!EnsureConnected())
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                    "COM_ATTACH_FAILED", "SolidWorks process not found or COM not registered.");
            bool dimPrefChanged = false, dimPrefOld = false;
            try
            {
                var p = request.Params as JObject;
                var doc = _solidWorks.IActiveDoc2 as IModelDoc2;
                if (!(doc is IPartDoc))
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "WRONG_DOCUMENT_TYPE", "make_routing_clip needs an active part (open the clip part).");
                if (_solidWorks.GetAddInObject(RoutingAddinClsid) == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "ROUTING_NOT_LOADED", "The SOLIDWORKS Routing add-in is not loaded (Tools > Add-Ins): route points cannot be created.");

                double[] seat = ClipParseVec(p?.Value<string>("seat_point"));
                double[] axisDir = ClipParseVec(p?.Value<string>("axis_direction"));
                double[] offDir = ClipParseVec(p?.Value<string>("offset_direction"));
                double[] rotPoint = ClipParseVec(p?.Value<string>("rotation_point"));
                double half = p?.Value<double?>("half_length") ?? 0.002;
                double defNominal = p?.Value<double?>("default_nominal") ?? 0.0;
                bool replace = p?.Value<bool?>("replace_existing") ?? false;
                if (seat == null || axisDir == null || offDir == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "INVALID_PARAMETER",
                        "seat_point, axis_direction and offset_direction must each be a JSON [x, y, z] (part coordinates, meters for the point).");
                axisDir = Unit(axisDir);
                offDir = Unit(offDir);
                if (Math.Abs(Dot(axisDir, offDir)) > 1e-6)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "INVALID_PARAMETER",
                        "axis_direction (the bundle direction) and offset_direction (seat to bundle centre) must be perpendicular.");
                if (half <= 0)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "INVALID_PARAMETER",
                        "half_length must be > 0 (distance from the seat centre to each route point).");
                if (rotPoint == null) rotPoint = seat;

                // sizes: [{name, nominal, inner, outer}] in meters.
                var sizes = new List<Tuple<string, double, double, double>>();
                try
                {
                    var sa = JArray.Parse(p?.Value<string>("sizes") ?? "[]");
                    foreach (var s in sa.OfType<JObject>())
                    {
                        string n = (s.Value<string>("name") ?? "").Trim();
                        double nom = s.Value<double?>("nominal") ?? 0.0;
                        double inner = s.Value<double?>("inner") ?? nom;
                        double outer = s.Value<double?>("outer") ?? nom;
                        if (n == "" || nom <= 0 || inner <= 0 || outer < nom || inner > nom)
                            return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "INVALID_PARAMETER",
                                "each size needs name, nominal > 0 and 0 < inner <= nominal <= outer (meters): " + s.ToString(Newtonsoft.Json.Formatting.None));
                        sizes.Add(Tuple.Create(n, nom, inner, outer));
                    }
                }
                catch (Exception ex)
                {
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "INVALID_PARAMETER",
                        "sizes must be a JSON list of {name, nominal, inner, outer}: " + ex.Message);
                }
                if (defNominal <= 0) defNominal = sizes.Count > 0 ? sizes[0].Item2 : 0.006;
                double defInner = defNominal, defOuter = defNominal;
                foreach (var s in sizes)
                    if (Math.Abs(s.Item2 - defNominal) < 1e-9) { defInner = s.Item3; defOuter = s.Item4; }

                var warnings = new JArray();
                var steps = new JArray();
                var selMgr = doc.SelectionManager as ISelectionMgr;
                var mu = _solidWorks.GetMathUtility() as IMathUtility;
                string activeCfg = "";
                try { activeCfg = (doc.GetActiveConfiguration() as IConfiguration)?.Name ?? ""; } catch { }

                // Existing clip features.
                string[] own = { ClipAxisName, ClipRotationAxisName, "RPoint1", "RPoint2", ClipFilterSketch, ClipRotationSketch, ClipPointsSketch, ClipSeatPlane };
                var present = own.Where(n => ClipFindFeature(doc, n) != null).ToList();
                if (present.Count > 0 && !replace)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "CLIP_EXISTS",
                        "The part already has clip routing features (" + string.Join(", ", present) + "): pass replace_existing=true to rebuild them.");
                var deleted = new JArray();
                foreach (string n in own)
                {
                    var f = ClipFindFeature(doc, n);
                    if (f == null) continue;
                    doc.ClearSelection2(true);
                    f.Select2(false, 0);
                    if (doc.Extension.DeleteSelection2(0)) deleted.Add(n);
                    else warnings.Add("could not delete existing feature " + n);
                }

                // The default plane whose normal is the offset direction.
                var planes = new List<IFeature>();
                var pf = doc.FirstFeature() as IFeature;
                while (pf != null && planes.Count < 3)
                {
                    if (pf.GetTypeName2() == "RefPlane") planes.Add(pf);
                    pf = pf.GetNextFeature() as IFeature;
                }
                IFeature seatBase = null, axisBase = null;
                double[] seatBaseN = null, seatBaseO = null;
                foreach (var pl in planes)
                {
                    var rp = pl.GetSpecificFeature2() as IRefPlane;
                    var td = rp?.Transform?.ArrayData as double[];
                    if (td == null) continue;
                    // ArrayData: 3x3 rotation (rows = images of the plane's x, y, z axes), then translation.
                    var n = new[] { td[6], td[7], td[8] };
                    var o = new[] { td[9], td[10], td[11] };
                    if (Math.Abs(Math.Abs(Dot(n, offDir)) - 1) < 1e-6) { seatBase = pl; seatBaseN = n; seatBaseO = o; }
                    if (Math.Abs(Math.Abs(Dot(n, axisDir)) - 1) < 1e-6) axisBase = pl;
                }
                if (seatBase == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "INVALID_PARAMETER",
                        "offset_direction must be along the normal of one of the part's three default planes (a principal axis of the part).");

                // Signed height of the bundle centre above the base plane, along the plane normal.
                Func<double, double> heightOf = nominal =>
                {
                    var c = new[] { seat[0] + offDir[0] * nominal / 2, seat[1] + offDir[1] * nominal / 2, seat[2] + offDir[2] * nominal / 2 };
                    return Dot(new[] { c[0] - seatBaseO[0], c[1] - seatBaseO[1], c[2] - seatBaseO[2] }, seatBaseN);
                };
                double h0 = heightOf(defNominal);
                if (Math.Abs(h0) < 1e-7)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "INVALID_PARAMETER",
                        "the bundle centre lies in the base plane: an offset plane of distance 0 cannot be created.");
                foreach (var s in sizes)
                    if (heightOf(s.Item2) * h0 <= 0)
                        return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "INVALID_PARAMETER",
                            "the bundle centres of the sizes lie on both sides of the base plane: not supported.");

                // 1. Seat plane: offset from the base plane; flipped when it lands on the wrong side.
                IFeature seatPlane = null;
                foreach (int flag in new[] { 8, 8 | 256 })
                {
                    doc.ClearSelection2(true);
                    seatBase.Select2(false, 0);
                    seatPlane = doc.FeatureManager.InsertRefPlane(flag, Math.Abs(h0), 0, 0, 0, 0) as IFeature;
                    if (seatPlane == null) continue;
                    var td = (seatPlane.GetSpecificFeature2() as IRefPlane)?.Transform?.ArrayData as double[];
                    double got = td == null ? double.NaN
                        : Dot(new[] { td[9] - seatBaseO[0], td[10] - seatBaseO[1], td[11] - seatBaseO[2] }, seatBaseN);
                    if (!double.IsNaN(got) && Math.Abs(got - h0) < 1e-7) { steps.Add("seat plane offset " + Math.Round(h0 * 1000, 4) + " mm (flag " + flag + ")"); break; }
                    doc.ClearSelection2(true);
                    seatPlane.Select2(false, 0);
                    doc.Extension.DeleteSelection2(0);
                    seatPlane = null;
                }
                if (seatPlane == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "PLANE_FAILED",
                        "Could not create the seat plane at the bundle centre height.");
                seatPlane.Name = ClipSeatPlane;

                // 2. The two route point positions, in a sketch on the seat plane.
                var sm = doc.SketchManager;
                var c0 = new[] { seat[0] + offDir[0] * defNominal / 2, seat[1] + offDir[1] * defNominal / 2, seat[2] + offDir[2] * defNominal / 2 };
                var m1 = new[] { c0[0] - axisDir[0] * half, c0[1] - axisDir[1] * half, c0[2] - axisDir[2] * half };
                var m2 = new[] { c0[0] + axisDir[0] * half, c0[1] + axisDir[1] * half, c0[2] + axisDir[2] * half };
                doc.ClearSelection2(true);
                seatPlane.Select2(false, 0);
                sm.InsertSketch(true);
                var act = sm.ActiveSketch as ISketch;
                if (act == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "SKETCH_FAILED",
                        "Could not open a sketch on the seat plane.");
                var s1 = ClipToSketch(mu, act, m1);
                var s2 = ClipToSketch(mu, act, m2);
                bool oldDb = sm.AddToDB;
                sm.AddToDB = true;
                sm.CreatePoint(s1[0], s1[1], 0);
                sm.CreatePoint(s2[0], s2[1], 0);
                sm.AddToDB = oldDb;
                sm.InsertSketch(true);
                var ptsFeat = doc.FeatureByPositionReverse(0) as IFeature;
                ptsFeat.Name = ClipPointsSketch;
                var ptsSketch = ptsFeat.GetSpecificFeature2() as ISketch;
                var pts = (ptsSketch?.GetSketchPoints2() as object[] ?? new object[0]).OfType<ISketchPoint>().ToList();
                if (pts.Count < 2)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "SKETCH_FAILED",
                        "The clip point sketch does not hold its two points.");

                // 3. Route points: InsertRoutePoint opens its PropertyManager; PmOK accepts it.
                var rpNames = new JArray();
                for (int k = 0; k < 2; k++)
                {
                    string before = (doc.FeatureByPositionReverse(0) as IFeature)?.Name ?? "";
                    doc.ClearSelection2(true);
                    pts[k].Select4(false, selMgr.CreateSelectData());
                    doc.InsertRoutePoint();
                    var nf = doc.FeatureByPositionReverse(0) as IFeature;
                    if (nf == null || nf.Name == before)
                    {
                        _solidWorks.RunCommand(-2 /* swCommands_PmOK */, "");
                        nf = doc.FeatureByPositionReverse(0) as IFeature;
                    }
                    if (nf == null || nf.Name == before || (nf.GetTypeName2() ?? "").IndexOf("RoutePoint", StringComparison.OrdinalIgnoreCase) < 0)
                    {
                        try { _solidWorks.RunCommand(-3 /* swCommands_PmCancel */, ""); } catch { }
                        return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "ROUTE_POINT_FAILED",
                            "SOLIDWORKS did not create route point " + (k + 1) + " (last feature: " + (nf?.Name ?? "none") + "). The seat plane and point sketch were left in the part.");
                    }
                    try { nf.Name = "RPoint" + (k + 1); } catch { }
                    rpNames.Add(nf.Name);
                }

                // 4. Clip Axis through the two points.
                doc.ClearSelection2(true);
                pts[0].Select4(false, selMgr.CreateSelectData());
                pts[1].Select4(true, selMgr.CreateSelectData());
                if (doc.InsertAxis2(true))
                {
                    var af = doc.FeatureByPositionReverse(0) as IFeature;
                    if (af != null && af.GetTypeName2() == "RefAxis") af.Name = ClipAxisName;
                    steps.Add("axis '" + ClipAxisName + "'");
                }
                else warnings.Add("the Clip Axis could not be created (InsertAxis2 returned false)");

                // 5. Axis of Rotation: through rotation_point along the offset direction.
                doc.ClearSelection2(true);
                sm.Insert3DSketch(true);
                oldDb = sm.AddToDB;
                sm.AddToDB = true;
                sm.CreatePoint(rotPoint[0], rotPoint[1], rotPoint[2]);
                sm.CreatePoint(rotPoint[0] + offDir[0] * 0.005, rotPoint[1] + offDir[1] * 0.005, rotPoint[2] + offDir[2] * 0.005);
                sm.AddToDB = oldDb;
                sm.Insert3DSketch(true);
                var rotFeat = doc.FeatureByPositionReverse(0) as IFeature;
                rotFeat.Name = ClipRotationSketch;
                var rpts = ((rotFeat.GetSpecificFeature2() as ISketch)?.GetSketchPoints2() as object[] ?? new object[0]).OfType<ISketchPoint>().ToList();
                if (rpts.Count >= 2)
                {
                    doc.ClearSelection2(true);
                    rpts[0].Select4(false, selMgr.CreateSelectData());
                    rpts[1].Select4(true, selMgr.CreateSelectData());
                    if (doc.InsertAxis2(true))
                    {
                        var af = doc.FeatureByPositionReverse(0) as IFeature;
                        if (af != null && af.GetTypeName2() == "RefAxis") af.Name = ClipRotationAxisName;
                        steps.Add("axis '" + ClipRotationAxisName + "'");
                    }
                    else warnings.Add("the Axis of Rotation could not be created (InsertAxis2 returned false)");
                }
                else warnings.Add("the rotation sketch does not hold its two points: no Axis of Rotation");

                // 6. FilterSketch: three concentric circles on the plane normal to the bundle axis.
                var filterDims = new Dictionary<string, IDimension>();
                if (axisBase == null)
                    warnings.Add("axis_direction is not a principal axis of the part: no FilterSketch (clip sizes carry no filter data)");
                else
                {
                    dimPrefOld = _solidWorks.GetUserPreferenceToggle(10 /* swInputDimValOnCreate */);
                    _solidWorks.SetUserPreferenceToggle(10, false);
                    dimPrefChanged = true;
                    doc.ClearSelection2(true);
                    axisBase.Select2(false, 0);
                    sm.InsertSketch(true);
                    var fs = sm.ActiveSketch as ISketch;
                    var fc = ClipToSketch(mu, fs, c0);
                    oldDb = sm.AddToDB;
                    sm.AddToDB = true;
                    var circles = new[]
                    {
                        Tuple.Create("NominalDiameter", defNominal, sm.CreateCircleByRadius(fc[0], fc[1], 0, defNominal / 2) as ISketchSegment),
                        Tuple.Create("InnerDiameter", defInner * 0.999, sm.CreateCircleByRadius(fc[0], fc[1], 0, defInner * 0.999 / 2) as ISketchSegment),
                        Tuple.Create("OuterDiameter", defOuter * 1.001, sm.CreateCircleByRadius(fc[0], fc[1], 0, defOuter * 1.001 / 2) as ISketchSegment),
                    };
                    sm.AddToDB = oldDb;
                    // Dimension each circle; the label goes outside the largest circle, one per row.
                    var back = fs.ModelToSketchTransform.Inverse() as IMathTransform;
                    int row = 0;
                    foreach (var c in circles)
                    {
                        row++;
                        if (c.Item3 == null) { warnings.Add("FilterSketch circle " + c.Item1 + " was not created"); continue; }
                        doc.ClearSelection2(true);
                        c.Item3.Select4(false, selMgr.CreateSelectData());
                        var lp = mu.CreatePoint(new[] { fc[0] + defOuter + 0.004 * row, fc[1] + defOuter + 0.004 * row, 0.0 }) as IMathPoint;
                        var lm = (lp.MultiplyTransform(back) as IMathPoint).ArrayData as double[];
                        var dd = doc.AddDimension2(lm[0], lm[1], lm[2]) as IDisplayDimension;
                        var dim = dd?.GetDimension2(0) as IDimension;
                        if (dim == null) { warnings.Add("FilterSketch dimension " + c.Item1 + " was not created"); continue; }
                        try { dim.Name = c.Item1; } catch (Exception ex) { warnings.Add("naming " + c.Item1 + ": " + ex.Message); }
                        filterDims[c.Item1] = dim;
                    }
                    doc.ClearSelection2(true);
                    sm.InsertSketch(true);
                    var ff = doc.FeatureByPositionReverse(0) as IFeature;
                    ff.Name = ClipFilterSketch;
                    steps.Add("FilterSketch with " + filterDims.Count + " dimensions");
                    _solidWorks.SetUserPreferenceToggle(10, dimPrefOld);
                    dimPrefChanged = false;
                }

                // 7. One configuration per size; seat offset and filter data per configuration.
                var seatDim = (seatPlane.GetFirstDisplayDimension() as IDisplayDimension)?.GetDimension2(0) as IDimension;
                if (seatDim == null) warnings.Add("the seat plane has no offset dimension: every configuration keeps the default seat height");
                var existing = new HashSet<string>((doc.GetConfigurationNames() as string[] ?? new string[0]), StringComparer.OrdinalIgnoreCase);
                var cfgOut = new JArray();
                // Every configuration first gets the default values (all configurations).
                Action<IDimension, double, string, string> setIn = (dim, v, cfg, what) =>
                {
                    if (dim == null) return;
                    int r = cfg == null ? dim.SetSystemValue3(v, 2 /* all configurations */, null)
                                        : dim.SetSystemValue3(v, 3 /* specific configurations */, new[] { cfg });
                    if (r != 0) warnings.Add(what + (cfg == null ? "" : " in '" + cfg + "'") + ": SetSystemValue3 returned " + r);
                };
                setIn(seatDim, Math.Abs(h0), null, "seat offset");
                if (filterDims.ContainsKey("NominalDiameter")) setIn(filterDims["NominalDiameter"], defNominal, null, "NominalDiameter");
                if (filterDims.ContainsKey("InnerDiameter")) setIn(filterDims["InnerDiameter"], defInner, null, "InnerDiameter");
                if (filterDims.ContainsKey("OuterDiameter")) setIn(filterDims["OuterDiameter"], defOuter, null, "OuterDiameter");
                foreach (var s in sizes)
                {
                    bool added = false;
                    if (!existing.Contains(s.Item1))
                    {
                        var nc = doc.AddConfiguration3(s.Item1, "Bundle " + Math.Round(s.Item3 * 1000, 2) + " to " + Math.Round(s.Item4 * 1000, 2) + " mm", "", 128 /* don't activate */);
                        if (nc == null) { warnings.Add("configuration '" + s.Item1 + "' could not be added"); continue; }
                        existing.Add(s.Item1);
                        added = true;
                    }
                    setIn(seatDim, Math.Abs(heightOf(s.Item2)), s.Item1, "seat offset");
                    if (filterDims.ContainsKey("NominalDiameter")) setIn(filterDims["NominalDiameter"], s.Item2, s.Item1, "NominalDiameter");
                    if (filterDims.ContainsKey("InnerDiameter")) setIn(filterDims["InnerDiameter"], s.Item3, s.Item1, "InnerDiameter");
                    if (filterDims.ContainsKey("OuterDiameter")) setIn(filterDims["OuterDiameter"], s.Item4, s.Item1, "OuterDiameter");
                    cfgOut.Add(new JObject { ["name"] = s.Item1, ["added"] = added });
                }
                if (activeCfg != "")
                {
                    string nowCfg = "";
                    try { nowCfg = (doc.GetActiveConfiguration() as IConfiguration)?.Name ?? ""; } catch { }
                    if (!string.Equals(nowCfg, activeCfg, StringComparison.OrdinalIgnoreCase))
                    {
                        doc.ShowConfiguration2(activeCfg);
                        steps.Add("active configuration restored to '" + activeCfg + "'");
                    }
                }
                // Rebuild every configuration: a configuration that an open assembly has loaded
                // otherwise keeps answering GetSystemValue3 with its values from before this call
                // (the stored values are right, the read-back below would not be).
                bool rebuiltAll = false;
                try { rebuiltAll = doc.Extension.ForceRebuildAll(); } catch (Exception ex) { warnings.Add("ForceRebuildAll: " + ex.Message); }
                if (!rebuiltAll)
                {
                    doc.EditRebuild3();
                    warnings.Add("only the active configuration was rebuilt: the values read back for configurations loaded by an open assembly can be stale");
                }
                else steps.Add("all configurations rebuilt");

                // 8. Routing component type: clip, electrical.
                var rcm = doc.Extension.GetRoutingComponentManager() as IRoutingComponentManager;
                if (rcm == null) warnings.Add("no RoutingComponentManager: component type not set");
                else
                {
                    try { rcm.SetComponentType(14 /* clip */); } catch (Exception ex) { warnings.Add("SetComponentType: " + ex.Message); }
                    try { rcm.SetComponentRouteTypeToCustomProperty(3 /* electrical */); } catch (Exception ex) { warnings.Add("SetComponentRouteTypeToCustomProperty: " + ex.Message); }
                }

                // Read back every configuration: seat offset, filter data and the route point positions.
                var allCfg = new JArray();
                foreach (string cn in (doc.GetConfigurationNames() as string[] ?? new string[0]))
                {
                    var o = new JObject { ["name"] = cn };
                    Func<IDimension, double?> read = dim =>
                    {
                        if (dim == null) return null;
                        var v = dim.GetSystemValue3(3 /* specific configuration */, new[] { cn }) as double[];
                        return (v != null && v.Length > 0) ? (double?)v[0] : null;
                    };
                    double? off = read(seatDim);
                    if (off != null)
                    {
                        double h = h0 < 0 ? -off.Value : off.Value;
                        o["seat_plane_offset_mm"] = Math.Round(off.Value * 1000, 4);
                        // bundle centre = the base-plane foot of the seat point + h along the plane normal
                        double hs = Dot(new[] { seat[0] - seatBaseO[0], seat[1] - seatBaseO[1], seat[2] - seatBaseO[2] }, seatBaseN);
                        var c = new[] { seat[0] + seatBaseN[0] * (h - hs), seat[1] + seatBaseN[1] * (h - hs), seat[2] + seatBaseN[2] * (h - hs) };
                        o["rpoint1_mm"] = ClipMm(new[] { c[0] - axisDir[0] * half, c[1] - axisDir[1] * half, c[2] - axisDir[2] * half });
                        o["rpoint2_mm"] = ClipMm(new[] { c[0] + axisDir[0] * half, c[1] + axisDir[1] * half, c[2] + axisDir[2] * half });
                    }
                    foreach (var kv in filterDims)
                    {
                        double? v = read(kv.Value);
                        if (v != null) o[kv.Key + "_mm"] = Math.Round(v.Value * 1000, 4);
                    }
                    allCfg.Add(o);
                }

                var result = new JObject
                {
                    ["routing"] = RoutingAddinInfo(false),
                    ["seat_plane"] = ClipSeatPlane,
                    ["base_plane"] = seatBase.Name,
                    ["route_points"] = rpNames,
                    ["clip_axis"] = ClipFindFeature(doc, ClipAxisName) != null ? ClipAxisName : null,
                    ["rotation_axis"] = ClipFindFeature(doc, ClipRotationAxisName) != null ? ClipRotationAxisName : null,
                    ["filter_sketch"] = ClipFindFeature(doc, ClipFilterSketch) != null ? ClipFilterSketch : null,
                    ["half_length_mm"] = Math.Round(half * 1000, 4),
                    ["sizes"] = cfgOut,
                    ["configurations"] = allCfg,
                    ["active_configuration"] = activeCfg,
                    ["routing_points"] = RoutingFeaturesOf(doc),
                    ["routing_component"] = RoutingComponentInfo(doc),
                    ["steps"] = steps,
                };
                if (deleted.Count > 0) result["deleted"] = deleted;
                if (warnings.Count > 0) result["warnings"] = warnings;

                var response = new ExecutionResponse
                {
                    OperationId = request.OperationId,
                    Status = "COMPLETED",
                    Verified = true,
                    StateVersion = _guard.GetCurrentStateVersion() + 1,
                    CadState = new CadState
                    {
                        StateVersion = _guard.GetCurrentStateVersion() + 1,
                        ActiveDocument = doc.GetTitle(),
                        DocumentType = "PART",
                        ActiveSketch = null,
                        Features = new List<string> { result.ToString(Newtonsoft.Json.Formatting.None) },
                        Dimensions = new List<string>()
                    },
                    Error = null
                };
                _guard.RegisterCompleted(request.OperationId, response);
                return response;
            }
            catch (COMException ex)
            {
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "COM_ERROR", ex.Message);
            }
            catch (Exception ex)
            {
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "UNEXPECTED_ERROR", ex.Message);
            }
            finally
            {
                if (dimPrefChanged)
                    try { _solidWorks.SetUserPreferenceToggle(10, dimPrefOld); } catch { }
            }
        }
    }
}
