using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;
using Newtonsoft.Json.Linq;
using SolidWorks.Interop.sldworks;
using SolidworksExecution.Infrastructure;
using SolidworksExecution.Models;


namespace SolidworksExecution.Services
{
    // SolidWorksService partial: check_rebuild — SolidWorks' "What's Wrong" for the active document and,
    // in an assembly, for every sub-assembly and part document it loads: each feature or mate with a
    // rebuild error or warning, its swFeatureError_e code and, for mates, the components it references.
    // Optionally rebuilds first. Never saves; never bumps state_version.
    public partial class SolidWorksService
    {
        // swFeatureError_e, inlined (values read from the interop assembly).
        private static readonly Dictionary<int, string> FeatureErrors = new Dictionary<int, string>
        {
            { 0, "none" }, { 1, "unknown" },
            { 10, "fillet: no loop" }, { 11, "fillet: no face" }, { 12, "fillet: invalid radius" },
            { 13, "fillet: no edge" }, { 14, "fillet: model geometry" }, { 15, "fillet: radius too small" },
            { 16, "fillet: cannot extend" }, { 17, "fillet: radius eliminates element" },
            { 18, "fillet: radius too big" }, { 19, "fillet: radius too big" },
            { 30, "extrusion: disjoint" }, { 31, "extrusion: no end found" },
            { 32, "extrusion: bad geometric conditions" }, { 33, "cut: contour open and closed" },
            { 34, "cut: contour invalid" }, { 35, "cut: open contour invalid" },
            { 36, "boss: contour open and closed" }, { 37, "boss: contour invalid" },
            { 38, "mate: invalid edge" }, { 39, "mate: invalid face" }, { 40, "mate: failed creating surface" },
            { 41, "mate: invalid entity (missing, suppressed or no longer present)" },
            { 42, "mate: unknown tangent" }, { 43, "mate: dangling geometry" },
            { 44, "mate: entity not linear" }, { 45, "mate: entity failed" },
            { 46, "mate: over-defined" }, { 47, "mate: ill-defined (cannot be solved)" }, { 48, "mate: broken" },
            { 49, "feature deprecated" }, { 50, "feature obsolete" }, { 51, "sketch: external reference failed" },
            { 69, "swept flange: invalid profile or path" }, { 70, "swept flange: self-intersecting" },
            { 71, "cut does not intersect the model" }, { 72, "sketch contains a self-intersecting contour" },
            { 73, "missing items in feature" },
        };

        public ExecutionResponse CheckRebuild(ToolRequest request)
        {
            if (_guard.IsDuplicate(request.OperationId))
                return _guard.GetDuplicate(request.OperationId);

            if (!_guard.IsStateVersionValid(request.StateVersion))
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                    "INVALID_STATE_VERSION", "Incoming state_version does not match current state.");

            if (!EnsureConnected())
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                    "COM_ATTACH_FAILED", "SolidWorks process not found or COM not registered.");

            try
            {
                var p = request.Params as JObject;
                bool rebuild = p?.Value<bool?>("rebuild") ?? true;
                bool recursive = p?.Value<bool?>("recursive") ?? true;
                bool includeWarnings = p?.Value<bool?>("include_warnings") ?? true;
                bool resolveLightweight = p?.Value<bool?>("resolve_lightweight") ?? false;
                // force: ForceRebuild3 on every level, which marks every loaded reference modified
                // (the next save rewrites them all, with no change). Default: EditRebuild3, which
                // rebuilds only what is out of date.
                bool force = p?.Value<bool?>("force") ?? false;
                bool verbose = p?.Value<bool?>("verbose") ?? false;

                var top = _solidWorks.IActiveDoc2 as IModelDoc2;
                if (top == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "NO_ACTIVE_DOCUMENT", "No active document found in SolidWorks.");

                // Lightweight components have no loaded model: their features cannot be checked.
                Profiler.Phase("resolve_lightweight");
                int resolvedLight = resolveLightweight && top is IAssemblyDoc la ? ResolveAllLightweightComponents(la) : 0;

                Profiler.Phase(!rebuild ? null : force ? "ForceRebuild3" : "EditRebuild3");
                if (rebuild)
                {
                    if (force) top.ForceRebuild3(false);
                    else top.EditRebuild3();
                }

                // The documents to inspect: the active one, then every distinct loaded component document.
                var docs = new List<KeyValuePair<IModelDoc2, string>> { new KeyValuePair<IModelDoc2, string>(top, "") };
                var notLoaded = new JArray();
                var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { SafePath(top) };
                bool byDocuments = false;
                if (recursive && !verbose && top is IAssemblyDoc fa)
                {
                    Profiler.Phase("list_documents_fast");
                    byDocuments = TryListLoadedDocuments(top, fa, docs, seen, notLoaded);
                }
                Profiler.Phase(byDocuments ? null : "GetComponents");
                object[] comps = recursive && !byDocuments && top is IAssemblyDoc asm ? asm.GetComponents(false) as object[] : null;
                Profiler.Phase("list_documents");
                if (comps != null)
                {
                    foreach (var o in comps)
                    {
                        if (!(o is IComponent2 c)) continue;
                        int state;
                        using (Profiler.Tally("GetSuppression2")) state = SafeSuppression(c);
                        if (state == 0) continue;   // suppressed (IsSuppressed() is also true for some lightweight components)
                        IModelDoc2 d;
                        using (Profiler.Tally("GetModelDoc2")) d = c.GetModelDoc2() as IModelDoc2;
                        if (d == null)
                        {
                            // Lightweight components are only counted unless verbose lists them:
                            // their path and file reads cost ~25 ms each across processes.
                            bool light = IsLightweightState(state);
                            notLoaded.Add(light && !verbose
                                ? new JObject { ["reason"] = "lightweight" }
                                : new JObject
                                {
                                    ["component"] = ComponentPath(c),
                                    ["path"] = SafeComponentPath(c),
                                    ["reason"] = light ? "lightweight" : FileExists(c) ? "not loaded" : "file missing",
                                });
                            continue;
                        }
                        using (Profiler.Tally("loaded_document"))
                            if (seen.Add(SafePath(d))) docs.Add(new KeyValuePair<IModelDoc2, string>(d, ComponentPath(c)));
                    }
                }

                Profiler.Phase("whats_wrong").Count = docs.Count;
                var report = new JArray();
                int errors = 0, warnings = 0;
                Dictionary<string, string> firstInstances = null;
                foreach (var kv in docs)
                {
                    JArray items;
                    using (Profiler.Tally("WhatsWrong")) items = WhatsWrong(kv.Key, includeWarnings, ref errors, ref warnings);
                    if (items.Count == 0) continue;
                    string path = SafePath(kv.Key);
                    var dj = new JObject
                    {
                        ["document"] = kv.Key.GetTitle(),
                        ["path"] = path,
                        ["items"] = items,
                    };
                    string first = kv.Value;
                    if (first == null && top is IAssemblyDoc ia)
                    {
                        // Listed by documents: find one instance only for a document with problems.
                        using (Profiler.Span("first_instances"))
                            if (firstInstances == null) firstInstances = FirstInstanceByFile(ia);
                        firstInstances.TryGetValue(path, out first);
                    }
                    if (!string.IsNullOrEmpty(first)) dj["first_instance"] = first;
                    report.Add(dj);
                }

                Profiler.Phase(null);
                var result = new JObject
                {
                    ["document"] = top.GetTitle(),
                    ["documents_checked"] = docs.Count,
                    ["errors"] = errors,
                    ["warnings"] = warnings,
                    ["clean"] = errors == 0 && (warnings == 0 || !includeWarnings) && notLoaded.Count == 0,
                    ["problems"] = report,
                };
                if (notLoaded.Count > 0)
                {
                    // Counts per reason; the list itself (one entry per lightweight component, 240 kB
                    // on a 1000-component assembly) only with verbose, except missing files.
                    var byReason = new JObject();
                    foreach (var nl in notLoaded)
                    {
                        string r = (string)nl["reason"];
                        byReason[r] = (byReason.Value<int?>(r) ?? 0) + 1;
                    }
                    result["components_not_loaded"] = byReason;
                    if (verbose) result["components_not_loaded_list"] = notLoaded;
                    else
                    {
                        var missing = new JArray(notLoaded.Where(nl => (string)nl["reason"] != "lightweight").Take(50));
                        if (missing.Count > 0) result["components_not_loaded_list"] = missing;
                    }
                    int light = byReason.Value<int?>("lightweight") ?? 0;
                    if (light > 0)
                        result["hint"] = light + " lightweight component(s) were not checked: pass resolve_lightweight=true to load and check them"
                            + (verbose ? "." : " (verbose=true lists them).");
                }
                if (recursive && top is IAssemblyDoc) result["listed_by"] = byDocuments ? "documents" : "components";
                result["rebuild"] = !rebuild ? "none" : force ? "forced (all levels; every loaded reference is now modified)" : "out-of-date features only";
                if (resolvedLight > 0) result["lightweight_resolved"] = resolvedLight;

                return new ExecutionResponse
                {
                    OperationId = request.OperationId,
                    Status = "COMPLETED",
                    Verified = true,
                    StateVersion = _guard.GetCurrentStateVersion(),
                    CadState = new CadState
                    {
                        StateVersion = _guard.GetCurrentStateVersion(),
                        ActiveDocument = top.GetTitle(),
                        DocumentType = top is IAssemblyDoc ? "ASSEMBLY" : "PART",
                        ActiveSketch = null,
                        Features = new List<string> { result.ToString(Newtonsoft.Json.Formatting.None) },
                        Dimensions = new List<string>()
                    },
                    Error = null
                };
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

        // One document's What's Wrong list.
        private static JArray WhatsWrong(IModelDoc2 doc, bool includeWarnings, ref int errors, ref int warnings)
        {
            var items = new JArray();
            object feats = null, codes = null, warns = null;
            bool any = false;
            try { any = doc.Extension.GetWhatsWrong(out feats, out codes, out warns); } catch { }
            if (!any || !(feats is object[] fa)) return items;
            var ca = codes as int[];
            var wa = warns as bool[];
            for (int i = 0; i < fa.Length; i++)
            {
                var f = fa[i] as IFeature;
                int code = BetterErrorCode(f, ca != null && i < ca.Length ? ca[i] : -1);
                bool isWarning = wa != null && i < wa.Length && wa[i];
                if (isWarning && !includeWarnings) continue;
                if (isWarning) warnings++; else errors++;

                var ij = new JObject
                {
                    ["severity"] = isWarning ? "warning" : "error",
                    ["feature"] = f?.Name,
                    ["type"] = f?.GetTypeName2(),
                    ["code"] = code,
                    ["meaning"] = FeatureErrors.TryGetValue(code, out var m) ? m : "code " + code,
                };
                // Code 1 ("unknown") says nothing: a parent feature (e.g. a route) often only
                // relays the problem of a sub-feature, such as a sketch with dangling relations.
                if (code <= 1 && f != null)
                {
                    var subs = SubFeatureDiagnostics(f, 0);
                    if (subs.Count > 0) ij["sub_features"] = subs;
                    // A route warning with no code: the What's Wrong text (not in the API) is
                    // usually "from/to file for this assembly has been updated" - the from-to
                    // list was rewritten after the import.
                    if (isWarning && f.GetTypeName2() == "FabricatedRoute")
                        ij["hint"] = "Usually 'from/to file for this assembly has been updated' (the from-to list changed after the import): "
                            + "routing_status(route, from_to=<list>) shows whether the wires changed (from_to_check); refresh with "
                            + "route_follow(route, plan, from_to, cable_library, reimport=True, draw=True) (same plan, length_change reported). "
                            + "Otherwise read the text in SOLIDWORKS: right-click the route > What's Wrong.";
                }
                // A mate: which components it references (null = the reference is gone).
                try
                {
                    if (f?.GetSpecificFeature2() is IMate2 mate)
                    {
                        var ents = new JArray();
                        int n = mate.GetMateEntityCount();
                        for (int k = 0; k < n; k++)
                        {
                            IComponent2 rc = null;
                            try { rc = mate.MateEntity(k)?.ReferenceComponent; } catch { }
                            ents.Add(rc != null ? (JToken)ComponentPath(rc) : JValue.CreateNull());
                        }
                        ij["mate_components"] = ents;
                    }
                }
                catch { }
                items.Add(ij);
            }
            return items;
        }

        private static readonly Dictionary<int, string> SketchStatusNames = new Dictionary<int, string>
        {
            { 1, "unknown" }, { 2, "under_defined" }, { 3, "fully_defined" }, { 4, "over_defined" },
            { 5, "no_solution" }, { 6, "invalid_solution" }, { 7, "autosolve_off" },
        };

        // The sub-features of a feature (up to 3 levels): name, type, their own error code and,
        // for a sketch, its solve status and the relations that are dangling / over-defining /
        // broken. Lists every sub-feature that has a problem; clean ones only as a count.
        private static JArray SubFeatureDiagnostics(IFeature parent, int depth)
        {
            var list = new JArray();
            if (parent == null || depth > 2) return list;
            IFeature sub = null;
            try { sub = parent.GetFirstSubFeature() as IFeature; } catch { }
            int guard = 0;
            while (sub != null && guard++ < 500)
            {
                var sj = new JObject { ["feature"] = sub.Name, ["type"] = sub.GetTypeName2() };
                bool problem = false;
                try
                {
                    bool w;
                    int own = sub.GetErrorCode2(out w);
                    if (own != 0)
                    {
                        problem = true;
                        sj["severity"] = w ? "warning" : "error";
                        sj["code"] = own;
                        sj["meaning"] = FeatureErrors.TryGetValue(own, out var m) ? m : "code " + own;
                    }
                }
                catch { }
                try
                {
                    if (sub.GetSpecificFeature2() is ISketch sk)
                    {
                        int st = sk.GetConstrainedStatus();
                        sj["sketch_status"] = SketchStatusNames.TryGetValue(st, out var sn) ? sn : "code " + st;
                        if (st >= 4) problem = true;
                        var rm = sk.RelationManager;
                        if (rm != null)
                        {
                            int dangling = rm.GetRelationsCount(1);   // swDangling
                            int over = rm.GetRelationsCount(2);       // swOverDefining
                            int broken = rm.GetRelationsCount(6);     // swBroken
                            if (dangling + over + broken > 0)
                            {
                                problem = true;
                                sj["relations"] = new JObject
                                {
                                    ["dangling"] = dangling, ["over_defining"] = over, ["broken"] = broken,
                                    ["total"] = rm.GetRelationsCount(0),
                                };
                            }
                        }
                    }
                }
                catch { }
                var deeper = SubFeatureDiagnostics(sub, depth + 1);
                if (deeper.Count > 0) { sj["sub_features"] = deeper; problem = true; }
                if (problem) list.Add(sj);
                try { sub = sub.GetNextSubFeature() as IFeature; } catch { sub = null; }
            }
            return list;
        }

        // check_rebuild's listing without walking the components (measured on a 1,559-component
        // assembly: 0.6 s instead of 17 s, same 14 documents, same lightweight count): the loaded
        // documents are the open ones among the top's dependencies, and SOLIDWORKS counts the
        // lightweight components. Returns false, adding nothing, when a component needs its own
        // report: a dependency file is missing, or a component is unloaded for another reason than
        // suppression (reason 2). The caller then walks the components.
        private bool TryListLoadedDocuments(IModelDoc2 top, IAssemblyDoc asm,
            List<KeyValuePair<IModelDoc2, string>> docs, HashSet<string> seen, JArray notLoaded)
        {
            try
            {
                if (asm.HasUnloadedComponents())
                {
                    asm.GetUnloadedComponentNames(out object paths, out object cfgs, out object reasons, out object types);
                    var rs = reasons as int[] ?? (reasons as object[])?.Select(r => Convert.ToInt32(r)).ToArray();
                    if (rs == null || rs.Any(r => r != 2)) return false;
                }
                if (!(top.GetDependencies2(true, true, false) is string[] deps)) return false;
                var found = new List<IModelDoc2>();
                var files = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                for (int i = 1; i < deps.Length; i += 2)
                {
                    string f = deps[i];
                    if (string.IsNullOrEmpty(f) || !files.Add(f)) continue;
                    if (!System.IO.File.Exists(f)) return false;
                    if (_solidWorks.GetOpenDocumentByName(f) is IModelDoc2 d) found.Add(d);
                }
                int light = asm.GetLightWeightComponentCount();
                foreach (var d in found)
                    if (seen.Add(SafePath(d))) docs.Add(new KeyValuePair<IModelDoc2, string>(d, null));
                for (int i = 0; i < light; i++) notLoaded.Add(new JObject { ["reason"] = "lightweight" });
                return true;
            }
            catch { return false; }
        }

        // File path -> instance path of the first component that uses it (one component walk).
        private static Dictionary<string, string> FirstInstanceByFile(IAssemblyDoc asm)
        {
            var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            if (asm.GetComponents(false) is object[] comps)
                foreach (var o in comps)
                {
                    if (!(o is IComponent2 c) || SafeSuppression(c) == 0) continue;
                    string p = SafeComponentPath(c);
                    if (!string.IsNullOrEmpty(p) && !map.ContainsKey(p)) map[p] = ComponentPath(c);
                }
            return map;
        }

        private static string SafePath(IModelDoc2 d)
        {
            try { var s = d.GetPathName(); return string.IsNullOrEmpty(s) ? d.GetTitle() : s; } catch { return "?"; }
        }

        private static string SafeComponentPath(IComponent2 c)
        {
            try { return c.GetPathName(); } catch { return ""; }
        }

        // Instance path from the top assembly, e.g. "Sub-1/Part-2".
        // Name2 of a nested component already is that path ("Sub-1/Part-2"): one cross-process
        // call instead of two per tree level (measured on a 1,559-component assembly: Name2 equal
        // to the parent walk for every component, 7 s instead of 43 s). A name without '/' is a
        // top-level component (no parent) or, should SOLIDWORKS give a leaf name, walked up.
        private static string ComponentPath(IComponent2 c)
        {
            if (c == null) return "";
            string full = c.Name2;
            if (!string.IsNullOrEmpty(full) && full.IndexOf('/') >= 0) return full;
            if (!string.IsNullOrEmpty(full) && c.GetParent() == null) return full;

            var parts = new List<string>();
            int guard = 0;
            while (c != null && guard++ < 50)
            {
                string n = c.Name2 ?? "?";
                int slash = n.LastIndexOf('/');
                parts.Insert(0, slash >= 0 ? n.Substring(slash + 1) : n);
                c = c.GetParent() as IComponent2;
            }
            return string.Join("/", parts);
        }
    }
}
