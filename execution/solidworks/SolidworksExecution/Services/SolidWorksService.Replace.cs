using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;
using Newtonsoft.Json.Linq;
using SolidWorks.Interop.sldworks;
using SolidworksExecution.Models;

namespace SolidworksExecution.Services
{
    // SolidWorksService partial: replace_component — swap the file a component uses for another one
    // (IAssemblyDoc.ReplaceComponents2), e.g. a surface-only supplier model for a solid one, without
    // deleting and re-inserting (which would lose the instances' transforms). The component must belong
    // to the ACTIVE assembly (open a sub-assembly to replace its own components).
    public partial class SolidWorksService
    {
        public ExecutionResponse ReplaceComponent(ToolRequest request)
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
                string name = p?.Value<string>("component") ?? "";
                string file = p?.Value<string>("file_path") ?? "";
                string config = p?.Value<string>("configuration") ?? "";
                bool all = p?.Value<bool?>("all_instances") ?? true;
                bool reattach = p?.Value<bool?>("reattach_mates") ?? true;

                var doc = _solidWorks.IActiveDoc2 as IModelDoc2;
                var asm = doc as IAssemblyDoc;
                if (asm == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "WRONG_DOCUMENT_TYPE", "replace_component requires an active assembly.");
                if (string.IsNullOrEmpty(name) || string.IsNullOrEmpty(file))
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "MISSING_PARAMETER", "component and file_path are required.");
                if (!System.IO.File.Exists(file))
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "FILE_NOT_FOUND", "No file at " + file);

                // Only components of the active assembly itself (top level): ReplaceComponents2 acts there.
                IComponent2 comp = null;
                if (asm.GetComponents(true) is object[] top)
                    foreach (var o in top)
                        if (o is IComponent2 c && string.Equals(c.Name2, name, StringComparison.OrdinalIgnoreCase)) { comp = c; break; }
                if (comp == null)
                {
                    var any = FindComponentByName(asm, name);
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "COMPONENT_NOT_FOUND", any != null
                            ? $"'{ComponentPath(any)}' is in a sub-assembly: open that sub-assembly (open_document) and replace it there."
                            : ComponentNotFoundMessage(asm, name));
                }
                string oldFile = comp.GetPathName();
                string oldFull = NormalizePath(oldFile);
                string newFull = NormalizePath(file);
                bool SamePath(string a, string bFull) => string.Equals(NormalizePath(a), bFull, StringComparison.OrdinalIgnoreCase);

                // Instances of the old file at this level, with their component IDs and transforms,
                // and the instances of the new file that were there already (not replaced ones).
                // A replaced instance is renamed after the new file ("<new file>-<n>"), so the
                // read-back finds it by component ID, else by name, else by its old transform.
                var before = new List<ReplacedInstance>();
                var preExistingNew = new HashSet<int>();
                var preExistingNewNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                foreach (var o in (asm.GetComponents(true) as object[]) ?? new object[0])
                {
                    if (!(o is IComponent2 c)) continue;
                    string cp = SafeComponentPath(c);
                    if (SamePath(cp, oldFull))
                        before.Add(new ReplacedInstance
                        {
                            Name = c.Name2, Id = SafeId(c),
                            Xf = (c.Transform2?.ArrayData as double[]) ?? new double[0]
                        });
                    else if (SamePath(cp, newFull))
                    {
                        int id = SafeId(c);
                        if (id != int.MinValue) preExistingNew.Add(id); else preExistingNewNames.Add(c.Name2);
                    }
                }

                doc.ClearSelection2(true);
                bool sel = comp.Select4(false, null, false);
                bool ok = sel && asm.ReplaceComponents2(newFull, config, all, 0 /* swReplaceComponentsConfiguration_MatchName */, reattach);
                doc.ClearSelection2(true);
                if (!ok)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "REPLACE_FAILED", $"ReplaceComponents2 failed (selected={sel}) for '{name}' -> {file}.");
                try { doc.ForceRebuild3(false); } catch { }

                // Read back. Candidates: instances that use the new file and were not there before,
                // plus any instance that kept an old component ID but no longer uses the old file
                // (SOLIDWORKS may resolve the new file to another path).
                var beforeIds = new HashSet<int>(before.Where(b => b.Id != int.MinValue).Select(b => b.Id));
                var candidates = new List<KeyValuePair<IComponent2, int>>();
                var still = new JArray();
                foreach (var o in (asm.GetComponents(true) as object[]) ?? new object[0])
                {
                    if (!(o is IComponent2 c)) continue;
                    string cp = SafeComponentPath(c);
                    int id = SafeId(c);
                    if (SamePath(cp, oldFull))
                    {
                        if ((id != int.MinValue && beforeIds.Contains(id)) || before.Any(b => string.Equals(b.Name, c.Name2, StringComparison.OrdinalIgnoreCase)))
                            still.Add(c.Name2);
                        continue;
                    }
                    bool isNew = SamePath(cp, newFull) && !(id != int.MinValue ? preExistingNew.Contains(id) : preExistingNewNames.Contains(c.Name2));
                    bool keptId = id != int.MinValue && beforeIds.Contains(id);
                    if (isNew || keptId) candidates.Add(new KeyValuePair<IComponent2, int>(c, id));
                }

                var replaced = new JArray();
                int moved = 0;
                var used = new HashSet<ReplacedInstance>();
                foreach (var kv in candidates)
                {
                    var c = kv.Key;
                    var t = (c.Transform2?.ArrayData as double[]) ?? new double[0];
                    string by = null;
                    ReplacedInstance src = null;
                    if (kv.Value != int.MinValue)
                    {
                        src = before.FirstOrDefault(b => !used.Contains(b) && b.Id == kv.Value);
                        if (src != null) by = "component_id";
                    }
                    if (src == null)
                    {
                        src = before.FirstOrDefault(b => !used.Contains(b) && string.Equals(b.Name, c.Name2, StringComparison.OrdinalIgnoreCase));
                        if (src != null) by = "name";
                    }
                    if (src == null && t.Length >= 12)
                    {
                        double best = double.MaxValue;
                        foreach (var b in before)
                        {
                            if (used.Contains(b) || b.Xf.Length < 12) continue;
                            double d = MaxAbsDiff(t, b.Xf);
                            if (d < best) { best = d; src = b; }
                        }
                        if (src != null) by = "transform";
                    }
                    double dmax = -1;
                    if (src != null)
                    {
                        used.Add(src);
                        if (src.Xf.Length >= 12 && t.Length >= 12)
                        {
                            dmax = MaxAbsDiff(t, src.Xf);
                            if (dmax > 1e-6) moved++;
                        }
                    }
                    var entry = new JObject
                    {
                        ["component"] = c.Name2,
                        ["was"] = src?.Name,
                        ["matched_by"] = by,
                        ["transform_change"] = dmax < 0 ? null : (JToken)Math.Round(dmax, 9)
                    };
                    string cp = SafeComponentPath(c);
                    if (!SamePath(cp, newFull)) entry["file"] = cp;
                    replaced.Add(entry);
                }

                var result = new JObject
                {
                    ["assembly"] = doc.GetTitle(),
                    ["old_file"] = oldFile,
                    ["new_file"] = newFull,
                    ["replaced_count"] = replaced.Count,
                    ["replaced"] = replaced,
                    ["moved_count"] = moved,
                    ["still_old_file"] = still,
                    ["note"] = "Not saved. Mates on the old geometry may now be broken: run check_rebuild, then save the assembly."
                };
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
                        DocumentType = "ASSEMBLY",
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
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "INTERNAL_ERROR", ex.Message);
            }
        }

        // An instance of the old file before replace_component: what the read-back matches.
        private sealed class ReplacedInstance
        {
            public string Name;
            public int Id;
            public double[] Xf;
        }

        private static double MaxAbsDiff(double[] a, double[] b)
        {
            double d = 0;
            for (int i = 0; i < 12; i++) d = Math.Max(d, Math.Abs(a[i] - b[i]));
            return d;
        }

        // ---- save helpers (save_document) -------------------------------------------------

        private static string NormalizePath(string p)
        {
            if (string.IsNullOrEmpty(p)) return "";
            try { return System.IO.Path.GetFullPath(p).TrimEnd('\\'); } catch { return p.TrimEnd('\\'); }
        }

        private static string NormalizeDir(string d) => NormalizePath(d) + "\\";

        /// <summary>Open documents SOLIDWORKS marks as modified (IModelDoc2.GetSaveFlag), virtual
        /// components (route tubes, stored inside their assembly) excluded.</summary>
        private List<IModelDoc2> DirtyOpenDocuments()
        {
            var list = new List<IModelDoc2>();
            if (_solidWorks.GetDocuments() is object[] docs)
                foreach (var o in docs)
                {
                    if (!(o is IModelDoc2 d)) continue;
                    bool dirty = false;
                    try { dirty = d.GetSaveFlag(); } catch { }
                    if (!dirty) continue;
                    string p = d.GetPathName() ?? "";
                    if (p.IndexOf("\\VC~~\\", StringComparison.OrdinalIgnoreCase) >= 0) continue;  // virtual
                    list.Add(d);
                }
            return list;
        }

        /// <summary>Why a file must not be saved, or null. Read-only locations (e.g. released CAD
        /// in a synced document library) come from the environment variable
        /// SOLIDPILOT_READONLY_PATHS: ';'-separated path fragments, case-insensitive (set it in
        /// adapters/claude/.env or the MCP server's env; the execution server inherits it), plus
        /// the fragments the adapter sends with the request. With a root, only files under it.</summary>
        private static string SaveBlockReason(string path, string rootDir)
        {
            if (string.IsNullOrEmpty(path)) return "never saved (no path)";
            string full = NormalizePath(path);
            // The server's own fragments and the ones the adapter sent (SolidWorksService.ReadOnlyPaths.cs).
            foreach (var f in ReadOnlyFragments())
            {
                if (full.IndexOf(f, StringComparison.OrdinalIgnoreCase) >= 0)
                    return $"read-only location ('{f}' in SOLIDPILOT_READONLY_PATHS)";
            }
            if (rootDir != null && !full.StartsWith(rootDir, StringComparison.OrdinalIgnoreCase))
                return "outside reference_root " + rootDir;
            return null;
        }

        // insert_part: bring another part's bodies into the ACTIVE part (IPartDoc.InsertPart3), e.g.
        // the solid bodies of a supplier model into its surface-only version: the surfaces the
        // assembly mates reference stay, the solids make interference / face queries work.
        public ExecutionResponse InsertPart(ToolRequest request)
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
                string file = p?.Value<string>("file_path") ?? "";
                string config = p?.Value<string>("configuration") ?? "";
                bool solids = p?.Value<bool?>("solids") ?? true;
                bool surfaces = p?.Value<bool?>("surfaces") ?? false;
                bool breakLink = p?.Value<bool?>("break_link") ?? true;
                bool hideSurf = p?.Value<bool?>("hide_surface_bodies") ?? false;

                var doc = _solidWorks.IActiveDoc2 as IModelDoc2;
                var part = doc as IPartDoc;
                if (part == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "WRONG_DOCUMENT_TYPE", "insert_part requires an active part.");
                if (!System.IO.File.Exists(file))
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "FILE_NOT_FOUND", "No file at " + file);

                int CountBodies(int type) => (part.GetBodies2(type, false) as object[])?.Length ?? 0;
                int solidsBefore = CountBodies(0 /* swSolidBody */), sheetsBefore = CountBodies(1 /* swSheetBody */);

                int opts = (solids ? 1 : 0) | (surfaces ? 2 : 0) | (breakLink ? 512 : 0)
                         | 1048576 /* propagate visual properties */ | 262144 /* don't zoom */;
                var feat = part.InsertPart3(file, opts, config) as IFeature;
                if (feat == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "INSERT_FAILED", "InsertPart3 returned no feature for " + file);
                try { doc.ForceRebuild3(false); } catch { }

                int hidden = 0;
                if (hideSurf && part.GetBodies2(1, true) is object[] sheets)
                    foreach (var o in sheets)
                        if (o is IBody2 b) { b.HideBody(true); hidden++; }

                var result = new JObject
                {
                    ["feature"] = feat.Name,
                    ["feature_type"] = feat.GetTypeName2(),
                    ["source"] = file,
                    ["link_broken"] = breakLink,
                    ["solid_bodies_before"] = solidsBefore,
                    ["solid_bodies_after"] = CountBodies(0),
                    ["surface_bodies_before"] = sheetsBefore,
                    ["surface_bodies_after"] = CountBodies(1),
                    ["surface_bodies_hidden"] = hidden,
                    ["note"] = "Not saved (save_document). Hidden bodies still carry the mates that reference them."
                };
                try
                {
                    if (part.GetPartBox(true) is double[] bx && bx.Length >= 6)
                        result["box_m"] = new JArray(bx.Take(6).Select(v => Math.Round(v, 6)));
                }
                catch { }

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
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "INTERNAL_ERROR", ex.Message);
            }
        }

        // edit_bodies: act on bodies of the ACTIVE part, chosen by the indices / names that
        // analyze_model(bodies) reports (solids: visible solid bodies in GetBodies2 order; surfaces:
        // all surface bodies). delete / keep add one Delete/Keep Body feature (it can be suppressed
        // per configuration like any feature); hide / show set body visibility.
        public ExecutionResponse EditBodies(ToolRequest request)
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
                string action = (p?.Value<string>("action") ?? "").ToLowerInvariant();
                string type = (p?.Value<string>("body_type") ?? "solid").ToLowerInvariant();
                bool all = p?.Value<bool?>("all") ?? false;
                string featName = p?.Value<string>("feature_name") ?? "";
                var indices = (p?["indices"] as JArray)?.Select(t => (int)t).ToList() ?? new List<int>();
                var names = (p?["names"] as JArray)?.Select(t => (string)t).ToList() ?? new List<string>();

                if (action != "delete" && action != "keep" && action != "hide" && action != "show")
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "MISSING_PARAMETER", "action must be 'delete', 'keep', 'hide' or 'show'.");
                if (type != "solid" && type != "surface")
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "INVALID_PARAMETER", "body_type must be 'solid' or 'surface'.");
                if (!all && indices.Count == 0 && names.Count == 0)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "MISSING_PARAMETER", "Give indices, names or all=true.");

                var doc = _solidWorks.IActiveDoc2 as IModelDoc2;
                var part = doc as IPartDoc;
                if (part == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "WRONG_DOCUMENT_TYPE", "edit_bodies requires an active part.");

                // Same enumeration as analyze_model(bodies).
                bool isSolid = type == "solid";
                var list = ((part.GetBodies2(isSolid ? 0 : 1, isSolid) as object[]) ?? new object[0])
                    .OfType<IBody2>().ToList();
                var chosen = new List<IBody2>();
                var missing = new JArray();
                if (all) chosen.AddRange(list);
                foreach (int i in indices)
                {
                    if (i >= 0 && i < list.Count) { if (!chosen.Contains(list[i])) chosen.Add(list[i]); }
                    else missing.Add(i);
                }
                foreach (string n in names)
                {
                    var b = list.FirstOrDefault(x => { try { return string.Equals(x.Name, n, StringComparison.OrdinalIgnoreCase); } catch { return false; } });
                    if (b != null) { if (!chosen.Contains(b)) chosen.Add(b); }
                    else missing.Add(n);
                }
                if (missing.Count > 0)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "BODY_NOT_FOUND", $"Not found among the {list.Count} {type} bodies: {missing.ToString(Newtonsoft.Json.Formatting.None)}. "
                        + "Read indices and names with analyze_model(analysis_type='bodies'); nothing was changed.");

                var result = new JObject { ["action"] = action, ["body_type"] = type, ["bodies"] = chosen.Count };
                if (action == "hide" || action == "show")
                {
                    foreach (var b in chosen) b.HideBody(action == "hide");
                    doc.GraphicsRedraw2();
                }
                else
                {
                    doc.ClearSelection2(true);
                    var selMgr = doc.SelectionManager as ISelectionMgr;
                    int selected = 0;
                    foreach (var b in chosen)
                    {
                        var sd = selMgr?.CreateSelectData() as SelectData;
                        if (b.Select2(true, sd)) selected++;
                    }
                    if (selected != chosen.Count)
                    {
                        doc.ClearSelection2(true);
                        return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                            "SELECTION_FAILED", $"Selected {selected} of {chosen.Count} bodies; nothing was changed.");
                    }
                    var feat = doc.FeatureManager.InsertDeleteBody2(action == "keep") as IFeature;
                    doc.ClearSelection2(true);
                    if (feat == null)
                        return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                            "FEATURE_FAILED", "InsertDeleteBody2 returned no feature.");
                    if (!string.IsNullOrEmpty(featName)) { try { feat.Name = featName; } catch { } }
                    try { doc.ForceRebuild3(false); } catch { }
                    result["feature"] = feat.Name;
                }
                result["solid_bodies_visible"] = (part.GetBodies2(0, true) as object[])?.Length ?? 0;
                result["solid_bodies"] = (part.GetBodies2(0, false) as object[])?.Length ?? 0;
                result["surface_bodies"] = (part.GetBodies2(1, false) as object[])?.Length ?? 0;
                result["surface_bodies_visible"] = (part.GetBodies2(1, true) as object[])?.Length ?? 0;
                try
                {
                    var cfg = doc.ConfigurationManager?.ActiveConfiguration;
                    if (cfg != null) result["configuration"] = cfg.Name;
                }
                catch { }
                result["note"] = "Not saved (save_document).";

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
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(), "INTERNAL_ERROR", ex.Message);
            }
        }
    }
}
