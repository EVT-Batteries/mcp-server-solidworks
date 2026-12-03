using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using Newtonsoft.Json.Linq;
using SolidWorks.Interop.sldworks;
using SolidworksExecution.Models;

namespace SolidworksExecution.Services
{
    // delete_components: removes component instances from the ACTIVE assembly (all its
    // configurations: a deleted component is gone from every configuration, unlike a
    // suppression). Only components the active assembly holds directly: a nested component
    // belongs to its sub-assembly, which must be opened and edited itself. Their mates are deleted
    // with them by SOLIDWORKS. Files on disk are never touched (the result lists them).
    public partial class SolidWorksService
    {
        public ExecutionResponse DeleteComponents(ToolRequest request)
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
                var wanted = ParseNameList(p?["components"]);
                bool dryRun = p?.Value<bool?>("dry_run") ?? false;

                var modelDoc = _solidWorks.IActiveDoc2 as IModelDoc2;
                var asm = modelDoc as IAssemblyDoc;
                if (asm == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "WRONG_DOCUMENT_TYPE", "delete_components requires an active assembly.");
                if (wanted.Count == 0)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "MISSING_PARAMETER", "components (JSON list of names or instance paths) is required.");

                // Resolve every name first: a typo or a nested component deletes nothing.
                var comps = new List<IComponent2>();
                var missing = new List<string>();
                var nested = new List<string>();
                foreach (var n in wanted)
                {
                    var c = FindComponentByName(asm, n);
                    if (c == null) { missing.Add(n); continue; }
                    var parent = c.GetParent() as IComponent2;
                    if (parent != null)
                    {
                        // Deleting through the top would edit the sub-assembly's file behind the
                        // caller's back (and needs an in-context edit): name what to open instead,
                        // and the instance's path below that sub-assembly (its own tree can number
                        // it differently: check with component_status there).
                        string path = ComponentPath(c), parentPath = ComponentPath(parent);
                        string inner = path.StartsWith(parentPath + "/", StringComparison.OrdinalIgnoreCase)
                            ? path.Substring(parentPath.Length + 1) : LastSegment(path);
                        nested.Add(path + ": its parent sub-assembly '" + parentPath + "' is the file '" + SafeComponentPath(parent)
                            + "'; open_document that file and delete_components '" + inner + "' there, then check_rebuild the top");
                        continue;
                    }
                    if (!comps.Contains(c)) comps.Add(c);
                }
                if (missing.Count > 0)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "COMPONENT_NOT_FOUND", "Not found (nothing deleted): " + string.Join(", ", missing)
                        + ". " + ComponentNotFoundMessage(asm, missing[0]));
                if (nested.Count > 0)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "NESTED_COMPONENT", "Only components of the active assembly itself can be deleted (nothing deleted): "
                        + string.Join("; ", nested));

                var planned = new JArray();
                var files = new SortedSet<string>(StringComparer.OrdinalIgnoreCase);
                foreach (var c in comps)
                {
                    int mates = 0;
                    try { var m = c.GetMates() as object[]; mates = m?.Length ?? 0; } catch { }
                    string file = SafeComponentPath(c);
                    files.Add(file);
                    planned.Add(new JObject
                    {
                        ["component"] = ComponentPath(c),
                        ["file"] = file,
                        ["suppression"] = SuppressionName(c),
                        ["mates"] = mates,
                    });
                }

                var result = new JObject
                {
                    ["assembly"] = modelDoc.GetTitle(),
                    ["dry_run"] = dryRun,
                    ["components"] = planned,
                };

                bool ok = true;
                if (!dryRun)
                {
                    modelDoc.ClearSelection2(true);
                    int selected = 0;
                    foreach (var c in comps)
                        if (c.Select4(true, null, false)) selected++;
                    result["selected"] = selected;
                    bool deleted = selected == comps.Count && modelDoc.Extension.DeleteSelection2(0);
                    modelDoc.ClearSelection2(true);
                    modelDoc.EditRebuild3();

                    // Verify: none of them is left.
                    var left = new JArray();
                    foreach (var n in wanted)
                        if (FindComponentByName(asm, n) != null) left.Add(n);
                    ok = deleted && left.Count == 0;
                    result["deleted"] = ok;
                    if (left.Count > 0) result["still_present"] = left;
                    if (selected != comps.Count) result["error"] = "only " + selected + " of " + comps.Count + " components could be selected: nothing deleted";
                }

                // Files of the deleted instances that the assembly still uses elsewhere.
                var stillUsed = new JArray();
                try
                {
                    var all = asm.GetComponents(false) as object[];
                    if (all != null)
                        foreach (var f in files)
                            foreach (var o in all)
                                if (o is IComponent2 oc && string.Equals(SafeComponentPath(oc), f, StringComparison.OrdinalIgnoreCase)
                                    && !comps.Contains(oc))
                                { stillUsed.Add(f); break; }
                }
                catch { }
                result["files"] = new JArray(files);
                if (stillUsed.Count > 0) result["files_still_used"] = stillUsed;
                result["note"] = "Not saved; files on disk untouched. A deleted component is gone from every configuration. Run check_rebuild before saving.";

                int newVersion = dryRun ? _guard.GetCurrentStateVersion() : _guard.GetCurrentStateVersion() + 1;
                var response = new ExecutionResponse
                {
                    OperationId = request.OperationId,
                    Status = "COMPLETED",
                    Verified = ok,
                    StateVersion = newVersion,
                    CadState = new CadState
                    {
                        StateVersion = newVersion,
                        ActiveDocument = modelDoc.GetTitle(),
                        DocumentType = "ASSEMBLY",
                        ActiveSketch = null,
                        Features = new List<string> { result.ToString(Newtonsoft.Json.Formatting.None) },
                        Dimensions = new List<string>()
                    },
                    Error = null
                };
                if (!dryRun) _guard.RegisterCompleted(request.OperationId, response);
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
        }
    }
}
