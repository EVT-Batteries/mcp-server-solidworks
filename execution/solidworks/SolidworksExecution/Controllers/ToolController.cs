using System;
using System.Collections.Generic;
using System.Net;
using System.Net.Http;
using System.Web.Http;
using SolidworksExecution.Infrastructure;
using SolidworksExecution.Models;
using SolidworksExecution.Services;

namespace SolidworksExecution.Controllers
{
    [RoutePrefix("api/tool")]
    public class ToolController : ApiController
    {
        private readonly SolidWorksService _service;
        private readonly IOperationGuard _guard;

        public ToolController() : this(OperationGuard.Instance) { }

        public ToolController(IOperationGuard guard)
        {
            _guard = guard;
            _service = new SolidWorksService(guard);
        }

        // Whether the SLDWORKS window answers messages (Process.Responding), read off the STA thread
        // so it works while a COM call is stuck. Null when SolidWorks is not running.
        private static bool? SolidWorksResponding()
        {
            try
            {
                var procs = System.Diagnostics.Process.GetProcessesByName("SLDWORKS");
                if (procs.Length == 0) return null;
                return procs[0].Responding;
            }
            catch { return null; }
        }

        private static string SolidWorksResponsiveNote()
        {
            var responding = SolidWorksResponding();
            if (responding == null) return "SolidWorks is not running.";
            return responding.Value
                ? "The SolidWorks window still responds (a long operation or an open dialog)."
                : "The SolidWorks window is NOT responding (hung or computing).";
        }

        // Read-only resync endpoint: returns the current authoritative state_version
        // WITHOUT a state_version check or increment. The adapter calls this to recover
        // from a desync (e.g. the execution server was restarted after a rebuild).
        [HttpGet]
        [Route("state")]
        public HttpResponseMessage GetState()
        {
            return Request.CreateResponse(HttpStatusCode.OK, new
            {
                stateVersion = _guard.GetCurrentStateVersion()
            });
        }

        // Health endpoint (P0.6). `~/` escapes the api/tool prefix → GET /health. Reports the server is
        // up, the current state_version, and whether SolidWorks COM is currently attachable (probed on the
        // STA thread — COM_ATTACH is lazy/per-request, so this is a fresh attach attempt) plus the active
        // document. Never 500s: a COM probe failure is reported as comAttached=false, not an error status.
        [HttpGet]
        [Route("~/health")]
        public HttpResponseMessage Health()
        {
            var info = new Dictionary<string, object>
            {
                ["status"] = "UP",
                ["stateVersion"] = _guard.GetCurrentStateVersion(),
                ["serverTimeUtc"] = DateTime.UtcNow.ToString("o"),
            };
            SolidWorksService.AddServerInfo(info);   // read-only paths, exe: also while busy
            try
            {
                var com = StaExecutor.Instance.Run(() => _service.GetHealthInfo(), "health",
                    TimeSpan.FromSeconds(2));
                foreach (var kv in com) info[kv.Key] = kv.Value;
            }
            catch (StaBusyException busy)
            {
                // A probe must not queue behind a hung call: report who holds the worker instead.
                info["busy"] = true;
                info["busyCall"] = busy.BusyLabel;
                info["busySinceUtc"] = busy.BusySinceUtc.ToString("o");
                info["swResponding"] = SolidWorksResponding();
                info["comError"] = busy.Message;
            }
            catch (Exception ex)
            {
                info["comAttached"] = false;
                info["comError"] = ex.Message;
            }
            object attached;
            info.TryGetValue("comAttached", out attached);
            ExecLog.Write($"<- health UP comAttached={attached}");
            return Request.CreateResponse(HttpStatusCode.OK, info);
        }

        // Lifecycle bootstrap (ensure_ready). `~/` escapes the api/tool prefix → POST /ensure_ready.
        // POST because it is side-effecting: it launches SolidWorks via COM if it isn't running.
        // Distinct from /health (a read-only probe) — this one makes the environment ready. Does NOT
        // open/create a document. Runs on the STA thread (touches COM) and never 500s (a launch
        // failure is reported as comAttached=false). Not part of the state_version/idempotency
        // envelope — it's a lifecycle call, not a CAD operation.
        [HttpPost]
        [Route("~/ensure_ready")]
        public HttpResponseMessage EnsureReady()
        {
            var info = new Dictionary<string, object>
            {
                ["status"] = "UP",
                ["stateVersion"] = _guard.GetCurrentStateVersion(),
                ["serverTimeUtc"] = DateTime.UtcNow.ToString("o"),
            };
            SolidWorksService.AddServerInfo(info);
            try
            {
                var com = StaExecutor.Instance.Run(() => _service.EnsureReady());
                foreach (var kv in com) info[kv.Key] = kv.Value;
            }
            catch (Exception ex)
            {
                info["comAttached"] = false;
                info["ensureError"] = ex.Message;
            }
            object attached, launched;
            info.TryGetValue("comAttached", out attached);
            info.TryGetValue("swLaunched", out launched);
            ExecLog.Write($"<- ensure_ready UP comAttached={attached} swLaunched={launched}");
            return Request.CreateResponse(HttpStatusCode.OK, info);
        }

        // Results of the last calls by operation id, also read-only ones, so a caller whose HTTP wait
        // ended before SolidWorks finished (the call keeps running on the STA thread) can fetch the
        // real result instead of guessing: GET api/tool/result/{operationId}.
        private const int RecentResultsKept = 64;
        private static readonly System.Collections.Concurrent.ConcurrentDictionary<string, ExecutionResponse> _recent =
            new System.Collections.Concurrent.ConcurrentDictionary<string, ExecutionResponse>();
        private static readonly System.Collections.Concurrent.ConcurrentDictionary<string, DateTime> _running =
            new System.Collections.Concurrent.ConcurrentDictionary<string, DateTime>();
        private static readonly System.Collections.Concurrent.ConcurrentQueue<string> _recentOrder =
            new System.Collections.Concurrent.ConcurrentQueue<string>();

        private static void Remember(string operationId, ExecutionResponse response)
        {
            DateTime started;
            _running.TryRemove(operationId, out started);
            if (response == null) return;
            _recent[operationId] = response;
            _recentOrder.Enqueue(operationId);
            string old;
            ExecutionResponse gone;
            while (_recentOrder.Count > RecentResultsKept && _recentOrder.TryDequeue(out old))
                _recent.TryRemove(old, out gone);
        }

        // state: "done" (with the response the call returned), "running" (accepted, not finished:
        // waiting for or holding the SolidWorks worker) or "unknown" (never seen, or older than the
        // last 64 calls, or the server restarted).
        [HttpGet]
        [Route("result/{operationId}")]
        public HttpResponseMessage GetResult(string operationId)
        {
            ExecutionResponse response;
            if (_recent.TryGetValue(operationId ?? "", out response))
                return Request.CreateResponse(HttpStatusCode.OK, new { state = "done", response });
            DateTime started;
            if (_running.TryGetValue(operationId ?? "", out started))
                return Request.CreateResponse(HttpStatusCode.OK, new
                {
                    state = "running",
                    runningSinceUtc = started.ToString("o"),
                    swResponding = SolidWorksResponding(),
                });
            return Request.CreateResponse(HttpStatusCode.OK, new { state = "unknown" });
        }

        // What the SolidWorks worker is doing now, without touching it (never waits, no COM): the
        // running call, its current phase and how long it has been in it, the phase that ended
        // last, and the calls waiting for the worker. A call that moves from phase to phase is
        // working; one that sits in a single COM phase is computing or waiting on a dialog (the
        // open dialogs tell which: the adapter's sw_activity).
        [HttpGet]
        [Route("activity")]
        public HttpResponseMessage GetActivity()
        {
            var a = Profiler.Activity();
            a["serverTimeUtc"] = DateTime.UtcNow.ToString("o");
            a["waiting"] = StaExecutor.Instance.Waiting;
            string label;
            DateTime since;
            if (StaExecutor.Instance.TryGetCurrent(out label, out since))
            {
                a["workerCall"] = label;
                a["workerSinceUtc"] = since.ToString("o");
            }
            return Request.CreateResponse(HttpStatusCode.OK, a);
        }

        [HttpPost]
        [Route("execute")]
        public HttpResponseMessage Execute([FromBody] ToolRequest request)
        {
            if (request == null || string.IsNullOrEmpty(request.OperationId) || string.IsNullOrEmpty(request.Tool))
                return Request.CreateResponse(HttpStatusCode.BadRequest,
                    new { error = "operation_id and tool are required." });
            _running[request.OperationId] = DateTime.UtcNow;
            try
            {
                var msg = ExecuteCore(request, out var stored);
                Remember(request.OperationId, stored);
                return msg;
            }
            catch
            {
                Remember(request.OperationId, null);
                throw;
            }
        }

        private HttpResponseMessage ExecuteCore(ToolRequest request, out ExecutionResponse stored)
        {
            stored = null;
            ExecLog.Write($"-> {request.Tool} op={request.OperationId} sv={request.StateVersion}");

            ExecutionResponse response;
            long arrived = System.Diagnostics.Stopwatch.GetTimestamp();
            Newtonsoft.Json.Linq.JObject profile = null;

            try
            {
                // All COM-touching work runs on the single dedicated STA thread (P0.1) — OWIN request
                // threads are MTA, which made sheet-metal calls return null and add_edge_feature deadlock.
                // Profiler: the call's phases (activity always, spans when the request asks).
                response = StaExecutor.Instance.Run(() =>
                {
                    Profiler.BeginCall(request.Tool, request.OperationId, request.Profile, arrived);
                    SolidWorksService.SetRequestReadOnlyPaths(request.ReadOnlyPaths);
                    try { return Dispatch(request); }
                    finally { profile = Profiler.EndCall(); SolidWorksService.SetRequestReadOnlyPaths(null); }
                }, $"{request.Tool} op={request.OperationId}", StaExecutor.DefaultStartTimeout);
            }
            catch (StaBusyException busy)
            {
                // Fail fast instead of queuing behind a call SolidWorks never returned from: a queued
                // request would block its caller and still run (stale) once SolidWorks recovered.
                string msg = busy.Message + " " + SolidWorksResponsiveNote() +
                             " This call was NOT run. Wait for that call to finish (or, if SolidWorks is " +
                             "hung, ask the user to clear it), then check the state before retrying.";
                ExecLog.Write($"<- {request.Tool} FAILED SOLIDWORKS_BUSY: {msg}");
                stored = new ExecutionResponse
                {
                    OperationId = request.OperationId,
                    Status = "FAILED",
                    Verified = false,
                    StateVersion = _guard.GetCurrentStateVersion(),
                    Error = new ExecutionError { Code = "SOLIDWORKS_BUSY", Message = msg }
                };
                return Request.CreateResponse(HttpStatusCode.OK, stored);
            }
            catch (System.Exception ex)
            {
                ExecLog.Write($"<- {request.Tool} UNHANDLED {ex.GetType().Name}: {ex.Message}\n{ex.StackTrace}");
                return Request.CreateResponse(HttpStatusCode.InternalServerError,
                    new { error = ex.Message });
            }

            if (response == null)
            {
                ExecLog.Write($"<- {request.Tool} UNKNOWN_TOOL");
                return Request.CreateResponse(HttpStatusCode.BadRequest,
                    new { error = $"Unknown tool: {request.Tool}" });
            }

            string took = $" in {(System.Diagnostics.Stopwatch.GetTimestamp() - arrived) * 1000.0 / System.Diagnostics.Stopwatch.Frequency:F0} ms";
            if (response.Status == "FAILED")
                ExecLog.Write($"<- {request.Tool} FAILED {response.Error?.Code}: {response.Error?.Message}{took}");
            else
                ExecLog.Write($"<- {request.Tool} {response.Status} sv={response.StateVersion}{took}");

            if (profile != null) response.Profile = profile;
            stored = response;
            return Request.CreateResponse(HttpStatusCode.OK, response);
        }

        // Routes a tool request to its service method. Runs on the STA thread (see Execute).
        // Returns null for an unknown tool so the caller can emit the BadRequest response.
        private ExecutionResponse Dispatch(ToolRequest request)
        {
            switch (request.Tool)
            {
                case "open_new_part":          return _service.OpenNewPart(request);
                case "open_document":          return _service.OpenDocument(request);
                case "create_sketch":          return _service.CreateSketch(request);
                case "add_sketch_entity":      return _service.AddSketchEntity(request);
                case "add_sketch_entities":    return _service.AddSketchEntities(request);
                case "add_dimension":          return _service.AddDimension(request);
                case "add_sketch_constraint":  return _service.AddSketchConstraint(request);
                case "add_edge_feature":       return _service.AddEdgeFeature(request);
                case "create_rib":             return _service.CreateRib(request);
                case "create_drawing":         return _service.CreateDrawing(request);
                case "add_drawing_view":       return _service.AddDrawingView(request);
                case "add_flat_pattern_view":  return _service.AddFlatPatternView(request);
                case "add_drawing_dimension":  return _service.AddDrawingDimension(request);
                case "auto_dimension_drawing": return _service.AutoDimensionDrawing(request);
                case "auto_center_marks":      return _service.AutoCenterMarks(request);
                case "add_hole_callout":       return _service.AddHoleCallout(request);
                case "add_section_view":       return _service.AddSectionView(request);
                case "save_document":          return _service.SaveDocument(request);
                case "export_document":        return _service.ExportDocument(request);
                case "batch_export":           return _service.BatchExport(request);
                case "extrude_feature":        return _service.ExtrudeFeature(request);
                case "verify_state":           return _service.VerifyState(request);
                case "close_document":         return _service.CloseDocument(request);
                case "analyze_model":          return _service.AnalyzeModel(request);
                case "measure_curves":         return _service.MeasureCurves(request);
                case "screenshot":             return _service.Screenshot(request);
                case "create_3d_path":         return _service.CreatePath3D(request);
                case "sweep_circular":         return _service.SweepCircular(request);
                case "place_component":        return _service.PlaceComponent(request);
                case "replace_component":      return _service.ReplaceComponent(request);
                case "insert_part":            return _service.InsertPart(request);
                case "edit_bodies":            return _service.EditBodies(request);
                case "check_rebuild":          return _service.CheckRebuild(request);
                case "component_status":       return _service.ComponentStatus(request);
                case "file_dependencies":      return _service.FileDependencies(request);
                case "set_component_state":    return _service.SetComponentState(request);
                case "delete_components":      return _service.DeleteComponents(request);
                case "manage_configurations":  return _service.ManageConfigurations(request);
                case "analyze_slddrw_test":    return _service.AnalyzeDrawing(request);
                case "get_selection":          return _service.GetSelection(request);
                case "edit_sketch":            return _service.EditSketch(request);
                case "add_reference_geometry": return _service.AddReferenceGeometry(request);
                case "create_pattern":         return _service.CreatePattern(request);
                case "set_part_material":      return _service.SetPartMaterial(request);
                case "sheet_metal_feature":    return _service.SheetMetalFeature(request);
                case "modify_dimension":       return _service.ModifyDimension(request);
                case "edit_feature":           return _service.EditFeature(request);
                case "activate_document":      return _service.ActivateDocument(request);
                case "analyze_assembly":       return _service.AnalyzeAssembly(request);
                case "open_new_assembly":      return _service.OpenNewAssembly(request);
                case "insert_component":       return _service.InsertComponent(request);
                case "add_mate":               return _service.AddMateTool(request);
                case "check_interference":     return _service.CheckInterference(request);
                case "check_path_clearance":   return _service.CheckPathClearance(request);
                case "occupancy_grid":         return _service.OccupancyGrid(request);
                case "import_step":            return _service.ImportStep(request);
                case "save_body_as_part":      return _service.SaveBodyAsPart(request);
                case "routing_status":         return _service.RoutingStatus(request);
                case "add_routing_point":      return _service.AddRoutingPoint(request);
                case "connector_cavities":     return _service.ConnectorCavities(request);
                case "add_connector_pins":     return _service.AddConnectorPins(request);
                case "make_routing_clip":      return _service.MakeRoutingClip(request);
                case "start_route":            return _service.StartRoute(request);
                case "route_path":             return _service.RoutePath(request);
                case "route_covering":         return _service.RouteCovering(request);
                case "flatten_route":          return _service.FlattenRoute(request);
                case "route_drawing":          return _service.RouteDrawing(request);
                case "import_from_to":         return _service.ImportFromTo(request);
                case "route_guidelines":       return _service.RouteGuidelines(request);
                default:                       return null;
            }
        }
    }
}
