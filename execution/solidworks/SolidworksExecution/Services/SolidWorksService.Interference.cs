using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;
using Newtonsoft.Json.Linq;
using SolidworksExecution.Infrastructure;
using SolidworksExecution.Models;
using SolidWorks.Interop.sldworks;

namespace SolidworksExecution.Services
{
    // check_interference: SolidWorks Interference Detection for the active assembly, or for named
    // components against the parts around them, plus an optional minimum-clearance check.
    // Read-only: the model is not changed (lightweight components it needs are resolved).
    public partial class SolidWorksService
    {
        public ExecutionResponse CheckInterference(ToolRequest request)
        {
            if (_guard.IsDuplicate(request.OperationId))
                return _guard.GetDuplicate(request.OperationId);

            if (!_guard.IsStateVersionValid(request.StateVersion))
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                    "INVALID_STATE_VERSION", "Incoming state_version does not match current state.");

            if (!EnsureConnected())
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                    "COM_ATTACH_FAILED", "SolidWorks process not found or COM not registered.");

            IModelDoc2 modelDoc = null;
            try
            {
                _autoResolved.Clear();
                var p = request.Params as JObject;
                var wanted = ParseNameList(p?["components"]);
                bool coincident = p?.Value<bool?>("treat_coincidence_as_interference") ?? false;
                bool subAsmAsComponents = p?.Value<bool?>("treat_subassemblies_as_components") ?? false;
                bool includeHidden = p?.Value<bool?>("include_hidden") ?? true;
                bool resolveAll = p?.Value<bool?>("resolve_lightweight") ?? false;
                double clearance = p?.Value<double?>("clearance") ?? 0.0;
                int limit = p?.Value<int?>("limit") ?? 100;
                // compact: counts instead of the long lists (pairs that could not be measured, components
                // resolved from lightweight); ignore_same_parent: drop interferences / clearance
                // violations between components of one sub-assembly (e.g. a harness's own bundles at
                // their split points), reported as a count instead.
                bool compact = p?.Value<bool?>("compact") ?? false;
                bool ignoreSameParent = p?.Value<bool?>("ignore_same_parent") ?? false;
                int ignoredSameParent = 0;

                modelDoc = _solidWorks.IActiveDoc2 as IModelDoc2;
                var asm = modelDoc as IAssemblyDoc;
                if (asm == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "WRONG_DOCUMENT_TYPE", "check_interference requires an active assembly.");
                if (clearance < 0)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "INVALID_PARAMETER", "clearance must be >= 0 (meters).");
                if (clearance > 0 && wanted.Count == 0)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "MISSING_PARAMETER", "A clearance check needs `components`: the parts to check against their neighbours.");

                Profiler.Phase("resolve_lightweight");
                int resolvedAll = resolveAll ? ResolveAllLightweightComponents(asm) : 0;

                // The named components, with their models loaded.
                Profiler.Phase("find_targets");
                var targets = new List<IComponent2>();
                foreach (var n in wanted)
                {
                    var c = FindComponentByName(asm, n);
                    if (c == null)
                        return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                            "COMPONENT_NOT_FOUND", ComponentNotFoundMessage(asm, n));
                    string ec, em;
                    c = ResolveForGeometry(asm, c, out ec, out em);
                    if (c == null)
                        return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), ec, em);
                    targets.Add(c);
                }
                var targetPaths = targets.Select(ComponentPath).ToList();

                var result = new JObject { ["assembly"] = modelDoc.GetTitle() };
                var near = new List<IComponent2>();
                var skippedLight = new List<string>();
                var hidden = new HiddenSkips();
                if (targets.Count > 0)
                {
                    // Neighbours: the leaf components whose bounding box comes within the clearance
                    // of a named component's box. Only those are handed to SolidWorks.
                    double margin = Math.Max(clearance, 1e-6);
                    Profiler.Phase("target_boxes");
                    var boxes = new List<double[]>();
                    foreach (var t in targets)
                    {
                        var b = ComponentBox(t);
                        if (b == null)
                            return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                                "NO_GEOMETRY", "'" + ComponentPath(t) + "' has no bounding box (no visible solid geometry).");
                        boxes.AddRange(BodyBoxesWithin(t, b) ?? new List<double[]> { b });
                    }
                    Profiler.Phase("collect_near");
                    if (asm.GetComponents(true) is object[] tops)
                        foreach (var o in tops)
                            if (o is IComponent2 c)
                                CollectNear(asm, c, boxes, margin, targetPaths, includeHidden, near, skippedLight, 0, hidden);
                    Profiler.Phase("surface_only_check").Count = near.Count;
                    result["checked"] = new JArray(targetPaths.ToArray());
                    result["neighbours_checked"] = near.Count;
                    // Surface-only neighbours (no solid body): Interference Detection cannot see a clash
                    // with them, so a "clear" result says nothing about them. Name them, and the solid
                    // configuration their model offers, if any.
                    var surfaceOnly = new JArray();
                    var solidHints = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                    foreach (var n in near)
                    {
                        if (!IsSurfaceOnly(n)) continue;
                        surfaceOnly.Add(ComponentPath(n));
                        try
                        {
                            if (n.GetModelDoc2() is IModelDoc2 nd && nd.GetConfigurationNames() is object[] cfgs)
                                foreach (var cn in cfgs.OfType<string>())
                                    if (cn.IndexOf("solid", StringComparison.OrdinalIgnoreCase) >= 0 && !string.Equals(cn, n.ReferencedConfiguration, StringComparison.OrdinalIgnoreCase))
                                        solidHints.Add(System.IO.Path.GetFileName(nd.GetPathName()) + " -> '" + cn + "'");
                        }
                        catch { }
                    }
                    if (surfaceOnly.Count > 0)
                    {
                        result["surface_only_count"] = surfaceOnly.Count;
                        result["surface_only_neighbours"] = new JArray(surfaceOnly.Take(compact ? 20 : 200).ToArray());
                        result["surface_only_warning"] = surfaceOnly.Count + " neighbour(s) have no solid body: a clash with them is NOT detected. "
                            + (solidHints.Count > 0
                                ? "Switch them to their solid configuration first (set_component_state(<instances>, referenced_configuration=..., include_mates=False)), check, then switch back: " + string.Join("; ", solidHints)
                                : "Give the model solid bodies (or a solid configuration) before trusting the check.");
                    }
                    if (p?.Value<bool?>("boxes") ?? false)
                        result["neighbours"] = new JArray(near.Select(n =>
                        {
                            var nb = ComponentBox(n);
                            var o = new JObject { ["component"] = ComponentPath(n) };
                            if (nb != null) o["box_mm"] = new JArray(nb.Select(v => Math.Round(v * 1000, 2)));
                            return o;
                        }).ToArray());
                    else if (!compact) result["neighbours"] = new JArray(near.Select(ComponentPath).ToArray());
                }
                else
                {
                    result["checked"] = "all components";
                    // Interference Detection leaves hidden bodies out (IgnoreHiddenBodies): name them.
                    if (!includeHidden)
                    {
                        Profiler.Phase("collect_hidden");
                        if (asm.GetComponents(true) is object[] all)
                            foreach (var o in all)
                                CollectHidden(o as IComponent2, hidden, 0);
                    }
                }

                // Interference Detection. With a selection, SolidWorks checks the selected components.
                Profiler.Phase(null);
                var found = new List<JObject>();
                var interfering = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                int total = 0;
                if (targets.Count == 0 || near.Count > 0)
                {
                    Profiler.Phase("select_components").Count = targets.Count + near.Count;
                    modelDoc.ClearSelection2(true);
                    foreach (var c in targets.Concat(near))
                        try { c.Select4(true, null, false); } catch { }

                    Profiler.Phase("GetInterferences");
                    var mgr = asm.InterferenceDetectionManager;
                    try
                    {
                        mgr.TreatCoincidenceAsInterference = coincident;
                        mgr.TreatSubAssembliesAsComponents = subAsmAsComponents;
                        mgr.IncludeMultibodyPartInterferences = false;
                        mgr.MakeInterferingPartsTransparent = false;
                        mgr.CreateFastenersFolder = false;
                        mgr.ShowIgnoredInterferences = false;
                        mgr.IgnoreHiddenBodies = !includeHidden;
                        if (mgr.GetInterferences() is object[] ints)
                        {
                            Profiler.Phase("read_interferences").Count = ints.Length;
                            foreach (var o in ints)
                            {
                                if (!(o is IInterference inf)) continue;
                                var paths = new List<string>();
                                if (inf.Components is object[] ics)
                                    foreach (var ic in ics)
                                        if (ic is IComponent2 icc) paths.Add(ComponentPath(icc));
                                // Named components: keep only what touches one of them from outside.
                                if (targets.Count > 0)
                                {
                                    bool inside = paths.Any(x => IsUnder(x, targetPaths));
                                    bool outside = paths.Any(x => !IsUnder(x, targetPaths));
                                    bool twoTargets = paths.Select(x => targetPaths.FirstOrDefault(t => IsUnder(x, new List<string> { t })))
                                        .Where(t => t != null).Distinct().Count() > 1;
                                    if (!inside || !(outside || twoTargets)) continue;
                                }
                                if (ignoreSameParent && SameParent(paths)) { ignoredSameParent++; continue; }
                                total++;
                                for (int i = 0; i < paths.Count; i++)
                                    for (int k = 0; k < paths.Count; k++)
                                        if (i != k) interfering.Add(paths[i] + "|" + paths[k]);
                                var ij = new JObject { ["components"] = new JArray(paths.ToArray()) };
                                double vol = 0;
                                try { vol = inf.Volume; } catch { }
                                ij["volume_m3"] = vol;
                                ij["volume_mm3"] = Math.Round(vol * 1e9, 3);
                                try
                                {
                                    if (inf.GetInterferenceBody() is IBody2 body && body.GetBodyBox() is double[] bb && bb.Length >= 6)
                                    {
                                        ij["box_min"] = Point(bb[0], bb[1], bb[2]);
                                        ij["box_max"] = Point(bb[3], bb[4], bb[5]);
                                    }
                                }
                                catch { }
                                try { if (inf.IsPossibleInterference) ij["possible_only"] = true; } catch { }
                                found.Add(ij);
                            }
                        }
                    }
                    finally
                    {
                        Profiler.Phase("InterferenceDetectionManager.Done");
                        try { mgr.Done(); } catch { }
                        modelDoc.ClearSelection2(true);
                    }
                }
                Profiler.Phase(null);
                found = found.OrderByDescending(j => j.Value<double>("volume_m3")).ToList();
                result["interference_count"] = total;
                result["interferences"] = new JArray(found.Take(limit).ToArray());
                if (found.Count > limit) result["interferences_truncated_at"] = limit;

                // Clearance: the minimum distance from each named component to each neighbour.
                bool clearanceOk = true;
                if (clearance > 0)
                {
                    Profiler.Phase("clearance_distances").Count = targets.Count * near.Count;
                    var violations = new List<JObject>();
                    var unmeasured = new JArray();
                    var distances = new JObject();
                    double nearest = double.MaxValue;
                    string nearestPair = null;
                    foreach (var t in targets)
                    {
                        string tp = ComponentPath(t);
                        foreach (var n in near)
                        {
                            string np = ComponentPath(n);
                            // Measure fails on intersecting bodies: an interfering pair is at 0.
                            if (ignoreSameParent && SameParent(new List<string> { tp, np })) continue;
                            double d = interfering.Contains(tp + "|" + np) ? 0.0 : MinimumDistance(modelDoc, t, n);
                            if (!compact) distances[tp + " | " + np] = d < 0 ? (JToken)null : Math.Round(d * 1000.0, 3);
                            if (d < 0) { unmeasured.Add(tp + " | " + np); continue; }
                            if (d < nearest) { nearest = d; nearestPair = tp + " | " + np; }
                            if (d < clearance)
                                violations.Add(new JObject
                                {
                                    ["a"] = tp,
                                    ["b"] = np,
                                    ["distance_m"] = Math.Round(d, 6),
                                    ["distance_mm"] = Math.Round(d * 1000.0, 3),
                                });
                        }
                    }
                    modelDoc.ClearSelection2(true);
                    violations = violations.OrderBy(j => j.Value<double>("distance_m")).ToList();
                    clearanceOk = violations.Count == 0 && unmeasured.Count == 0;
                    var cj = new JObject
                    {
                        ["required_m"] = clearance,
                        ["violation_count"] = violations.Count,
                        ["violations"] = new JArray(violations.Take(limit).ToArray()),
                    };
                    if (!compact) cj["distances_mm"] = distances;
                    if (nearestPair != null)
                    {
                        cj["nearest_m"] = Math.Round(nearest, 6);
                        cj["nearest_pair"] = nearestPair;
                    }
                    if (unmeasured.Count > 0)
                    {
                        if (compact)
                        {
                            // Usually surface-only models (no solid to measure): name the neighbours once.
                            cj["not_measured_count"] = unmeasured.Count;
                            cj["not_measured_neighbours"] = new JArray(unmeasured
                                .Select(u => u.ToString().Split(new[] { " | " }, StringSplitOptions.None).Last())
                                .Distinct().Take(20).ToArray());
                        }
                        else cj["not_measured"] = unmeasured;
                    }
                    result["clearance"] = cj;
                }
                if (ignoredSameParent > 0) result["ignored_same_parent"] = ignoredSameParent;

                Profiler.Phase("lightweight_count");
                int stillLight = LightweightCount(asm);
                if (resolvedAll > 0) result["lightweight_resolved"] = resolvedAll;
                if (compact) { if (_autoResolved.Count > 0) result["resolved_from_lightweight_count"] = _autoResolved.Count; }
                else AddAutoResolved(result);
                if (skippedLight.Count > 0)
                    result["lightweight_not_checked"] = new JArray(skippedLight.Take(compact ? 10 : 50).ToArray());
                if (targets.Count == 0 && stillLight > 0)
                    result["warning"] = stillLight + " components are lightweight: SolidWorks may leave them out. Pass resolve_lightweight=true for a complete check.";
                else if (skippedLight.Count > 0)
                    result["warning"] = skippedLight.Count + " lightweight components have no bounding box and were not checked. Pass resolve_lightweight=true to include them.";
                result["include_hidden"] = includeHidden;
                var hj = hidden.ToJson();
                if (hj != null) result["hidden_skipped"] = hj;
                result["clear"] = total == 0 && clearanceOk && !result.ContainsKey("warning") && !result.ContainsKey("surface_only_warning");

                return ReadOnlyResponse(request, modelDoc, result);
            }
            catch (COMException ex)
            {
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "COM_ERROR", ex.Message);
            }
            catch (Exception ex)
            {
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "UNEXPECTED_ERROR", ex.Message);
            }
        }

        private static JArray Point(double x, double y, double z)
        {
            return new JArray(Math.Round(x, 6), Math.Round(y, 6), Math.Round(z, 6));
        }

        // True when every path has the same, non-empty parent instance path ("A-1/B-1/x-1" and
        // "A-1/B-1/y-2" share "A-1/B-1"): components of one sub-assembly.
        private static bool SameParent(List<string> paths)
        {
            if (paths.Count < 2) return false;
            string Parent(string s) { int i = s.LastIndexOf('/'); return i > 0 ? s.Substring(0, i) : ""; }
            string first = Parent(paths[0]);
            return first.Length > 0 && paths.All(x => string.Equals(Parent(x), first, StringComparison.OrdinalIgnoreCase));
        }

        // True when `path` is one of `roots` or lies below one.
        private static bool IsUnder(string path, List<string> roots)
        {
            foreach (var r in roots)
                if (string.Equals(path, r, StringComparison.OrdinalIgnoreCase)
                    || path.StartsWith(r + "/", StringComparison.OrdinalIgnoreCase)) return true;
            return false;
        }

        // A component's bounding box in assembly coordinates [xmin,ymin,zmin,xmax,ymax,zmax], or null.
        // True when the component's model has sheet (surface) bodies but no solid body (swSheetBody = 1,
        // swSolidBody = 0): Interference Detection and Measure cannot see it.
        private static bool IsSurfaceOnly(IComponent2 c)
        {
            try
            {
                object info;
                if (c.GetBodies3(0, out info) is object[] solids && solids.Length > 0) return false;
                return c.GetBodies3(1, out info) is object[] sheets && sheets.Length > 0;
            }
            catch { return false; }
        }

        private static double[] ComponentBox(IComponent2 c)
        {
            try
            {
                var b = c.GetBox(false, false) as double[];
                if (b == null || b.Length < 6) return null;
                if (b[0] == 0 && b[1] == 0 && b[2] == 0 && b[3] == 0 && b[4] == 0 && b[5] == 0) return null;
                return b;
            }
            catch { return null; }
        }

        // The boxes of a multi-body component's solid bodies, for the neighbour search: a probe part
        // holds one sweep body per path, and one box around all of them took in every component
        // between the paths (8 paths: 200 neighbours, 68 of them resolved from lightweight, 616
        // interferences among the neighbours themselves). A body lies inside its own box, so a
        // component touching it overlaps that box. Null (use the component box) for a single body,
        // or when a body box is not inside the component box (bodies in another frame).
        private static List<double[]> BodyBoxesWithin(IComponent2 c, double[] compBox)
        {
            const double tol = 1e-3;   // m: both boxes may be loose
            var list = new List<double[]>();
            try
            {
                object info;
                if (!(c.GetBodies3(0, out info) is object[] bodies) || bodies.Length < 2) return null;
                foreach (var o in bodies)
                {
                    var bb = (o as IBody2)?.GetBodyBox() as double[];
                    if (bb == null || bb.Length < 6) return null;
                    for (int i = 0; i < 3; i++)
                        if (bb[i] < compBox[i] - tol || bb[i + 3] > compBox[i + 3] + tol) return null;
                    list.Add(bb);
                }
            }
            catch { return null; }
            return list.Count > 0 ? list : null;
        }

        private static bool BoxesWithin(double[] a, double[] b, double margin)
        {
            for (int i = 0; i < 3; i++)
                if (a[i] - margin > b[i + 3] || b[i] - margin > a[i + 3]) return false;
            return true;
        }

        // Collects the leaf components under `c` whose box comes within `margin` of one of `boxes`.
        // Skips suppressed (and, by default, hidden) components and the named components themselves.
        private void CollectNear(IAssemblyDoc asm, IComponent2 c, List<double[]> boxes, double margin,
            List<string> targetPaths, bool includeHidden, List<IComponent2> near, List<string> skippedLight, int depth,
            HiddenSkips hidden = null)
        {
            if (c == null || depth > 30) return;
            int state;
            using (Profiler.Tally("near_state")) state = SafeSuppression(c);
            if (state == 0) return;
            bool skipHidden;
            using (Profiler.Tally("near_state")) skipHidden = !includeHidden && SafeVisible(c) == 0;
            if (skipHidden)
            {
                // Left out on request, but named when its box comes within the margin.
                if (hidden != null)
                {
                    string hp = ComponentPath(c);
                    if (!IsUnder(hp, targetPaths))
                    {
                        var hb = ComponentBox(c);
                        if (hb == null || boxes.Any(b => BoxesWithin(b, hb, margin))) hidden.Add(hp, hb);
                    }
                }
                return;
            }
            string path = ComponentPath(c);
            if (IsUnder(path, targetPaths)) return;
            // An ancestor of a named component: look at its other children.
            bool ancestor = targetPaths.Any(t => t.StartsWith(path + "/", StringComparison.OrdinalIgnoreCase));

            double[] box;
            using (Profiler.Tally("near_GetBox")) box = ComponentBox(c);
            if (box == null)
            {
                if (IsLightweightState(state)) { skippedLight.Add(path); return; }
                if (!ancestor) return;
            }
            else if (!ancestor && !boxes.Any(b => BoxesWithin(b, box, margin))) return;

            object[] kids = null;
            using (Profiler.Tally("near_GetChildren")) try { kids = c.GetChildren() as object[]; } catch { }
            bool isAssembly;
            using (Profiler.Tally("near_GetPathName")) isAssembly = SafeComponentPath(c).EndsWith(".sldasm", StringComparison.OrdinalIgnoreCase);
            if ((kids == null || kids.Length == 0) && isAssembly && IsLightweightState(state))
            {
                // A lightweight sub-assembly near the named parts: load it to see its parts.
                string ec, em;
                IComponent2 r;
                using (Profiler.Tally("near_resolve_lightweight")) r = ResolveForGeometry(asm, c, out ec, out em);
                if (r == null) { skippedLight.Add(path); return; }
                c = r;
                try { kids = c.GetChildren() as object[]; } catch { }
            }
            if (kids != null && kids.Length > 0)
            {
                foreach (var k in kids)
                    CollectNear(asm, k as IComponent2, boxes, margin, targetPaths, includeHidden, near, skippedLight, depth + 1, hidden);
                return;
            }
            if (isAssembly) return;   // an empty sub-assembly
            if (IsLightweightState(state))
            {
                string ec, em;
                IComponent2 r;
                using (Profiler.Tally("near_resolve_lightweight")) r = ResolveForGeometry(asm, c, out ec, out em);
                if (r == null) { skippedLight.Add(path); return; }
                c = r;
            }
            near.Add(c);
        }

        // The top-most hidden (unsuppressed) components under `c`, for a whole-assembly check with
        // include_hidden=false (a hidden sub-assembly is one entry).
        private static void CollectHidden(IComponent2 c, HiddenSkips hidden, int depth)
        {
            if (c == null || depth > 30) return;
            if (SafeSuppression(c) == 0) return;
            if (SafeVisible(c) == 0) { hidden.Add(ComponentPath(c), ComponentBox(c)); return; }
            object[] kids = null;
            try { kids = c.GetChildren() as object[]; } catch { }
            if (kids != null)
                foreach (var k in kids) CollectHidden(k as IComponent2, hidden, depth + 1);
        }

        // Minimum distance between two components, in meters; -1 when SolidWorks cannot measure
        // the pair. Measure on two selected components only looks at part of a multi-body
        // component (a SOLIDWORKS Routing tube, one body per route segment, measured 151 mm from a
        // bundle lying 0.04 mm from it), so components with several solid bodies are measured
        // body to body and the smallest distance wins.
        private static double MinimumDistance(IModelDoc2 doc, IComponent2 a, IComponent2 b)
        {
            double d = ComponentDistance(doc, a, b);
            var ba = SolidBodies(a);
            var bb = SolidBodies(b);
            if ((ba.Count > 1 || bb.Count > 1) && ba.Count > 0 && bb.Count > 0 && ba.Count * bb.Count <= 2500)
            {
                var sm = doc.SelectionManager as ISelectionMgr;
                foreach (var x in ba)
                    foreach (var y in bb)
                    {
                        double e = BodyDistance(doc, sm, x, y);
                        if (e >= 0 && (d < 0 || e < d)) d = e;
                    }
                doc.ClearSelection2(true);
            }
            return d;
        }

        private static List<IBody2> SolidBodies(IComponent2 c)
        {
            var list = new List<IBody2>();
            try
            {
                object info;
                if (c.GetBodies3(0 /* swSolidBody */, out info) is object[] bodies)
                    foreach (var o in bodies)
                        if (o is IBody2 body) list.Add(body);
            }
            catch { }
            return list;
        }

        private static double BodyDistance(IModelDoc2 doc, ISelectionMgr sm, IBody2 x, IBody2 y)
        {
            try
            {
                doc.ClearSelection2(true);
                if (!x.Select2(false, sm?.CreateSelectData() as SelectData)
                    || !y.Select2(true, sm?.CreateSelectData() as SelectData)) return -1;
                var m = doc.Extension.CreateMeasure() as IMeasure;
                if (m == null) return -1;
                m.ArcOption = 1;   // minimum distance
                if (!m.Calculate(null)) return -1;
                double d = m.Distance;
                return d < 0 ? -1 : d;
            }
            catch { return -1; }
        }

        private static double ComponentDistance(IModelDoc2 doc, IComponent2 a, IComponent2 b)
        {
            try
            {
                doc.ClearSelection2(true);
                if (!a.Select4(false, null, false) || !b.Select4(true, null, false)) return -1;
                var m = doc.Extension.CreateMeasure() as IMeasure;
                if (m == null) return -1;
                m.ArcOption = 1;   // minimum distance
                if (!m.Calculate(null)) return -1;
                double d = m.Distance;
                return d < 0 ? -1 : d;
            }
            catch { return -1; }
        }
    }
}
