using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using Newtonsoft.Json.Linq;
using SolidWorks.Interop.sldworks;
using SolidworksExecution.Models;


namespace SolidworksExecution.Services
{
    // SolidWorksService partial: screenshot — saves the active document's graphics view as a PNG
    // (IModelDoc2.SaveBMP, an image capture that never writes the document file), optionally after
    // switching to a standard view orientation and zooming to fit, with an optional caption band
    // drawn under the image. Changes only the on-screen view; never bumps state_version.
    public partial class SolidWorksService
    {
        // swStandardViews_e, inlined (swconst enums must not be used as runtime types).
        private static readonly Dictionary<string, int> StandardViews = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase)
        {
            { "front", 1 }, { "back", 2 }, { "left", 3 }, { "right", 4 }, { "top", 5 }, { "bottom", 6 },
            { "isometric", 7 }, { "trimetric", 8 }, { "dimetric", 9 },
        };

        public ExecutionResponse Screenshot(ToolRequest request)
        {
            if (_guard.IsDuplicate(request.OperationId))
                return _guard.GetDuplicate(request.OperationId);

            if (!_guard.IsStateVersionValid(request.StateVersion))
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                    "INVALID_STATE_VERSION", "Incoming state_version does not match current state.");

            if (!EnsureConnected())
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                    "COM_ATTACH_FAILED", "SolidWorks process not found or COM not registered.");

            string tmpBmp = null;
            try
            {
                var p = request.Params as JObject;
                string filePath = p?.Value<string>("file_path") ?? "";
                string view = p?.Value<string>("view") ?? "current";
                bool fit = p?.Value<bool?>("zoom_to_fit") ?? true;
                int width = p?.Value<int?>("width") ?? 0;
                int height = p?.Value<int?>("height") ?? 0;
                // A caption typed with "\n" (backslash + n, as a tool argument often arrives) breaks
                // lines too.
                string caption = (p?.Value<string>("caption") ?? "").Replace("\\n", "\n");
                // up = "z": standard views for a Z-up model (SolidWorks' named views are Y-up, so a
                // Z-up assembly showed tipped over in 'isometric').
                string up = (p?.Value<string>("up") ?? "y").Trim().ToLowerInvariant();
                if (up != "y" && up != "z")
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "INVALID_PARAMETER", "up must be 'y' (SolidWorks' standard views) or 'z' (a Z-up model).");

                if (string.IsNullOrWhiteSpace(filePath) ||
                    !filePath.EndsWith(".png", StringComparison.OrdinalIgnoreCase))
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "INVALID_PARAMETER", "file_path must be a full path ending in .png.");

                var modelDoc = _solidWorks.IActiveDoc2 as IModelDoc2;
                if (modelDoc == null)
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "NO_ACTIVE_DOCUMENT", "No active document found in SolidWorks.");
                bool wasDirty = true;
                try { wasDirty = modelDoc.GetSaveFlag(); } catch { }

                if (!string.Equals(view, "current", StringComparison.OrdinalIgnoreCase))
                {
                    if (!StandardViews.TryGetValue(view, out int viewId))
                        return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                            "INVALID_PARAMETER",
                            $"view '{view}' is not supported. Supported: current, {string.Join(", ", StandardViews.Keys)}.");
                    modelDoc.ShowNamedView2("", viewId);
                    if (up == "z" && !ViewZUp(modelDoc))
                        return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                            "VIEW_FAILED", "Could not set the Z-up view orientation (IModelView.Orientation3).");
                }
                // focus: zoom to these components (instance names or paths; world boxes), optionally
                // with everything else hidden for the capture (isolate) and shown again afterwards.
                // zoom_box: [x1,y1,z1,x2,y2,z2] in meters, model (assembly) coordinates.
                var focus = ParseNameList(p?["focus"]);
                bool isolate = p?.Value<bool?>("isolate") ?? false;
                double margin = p?.Value<double?>("margin") ?? 0.1;
                double[] zb = null;
                var zbTok = p?["zoom_box"];
                if (zbTok != null && zbTok.Type != JTokenType.Null)
                {
                    var za = zbTok.Type == JTokenType.String ? JArray.Parse((string)zbTok) : zbTok as JArray;
                    zb = za?.Select(t => (double)t).ToArray();
                    if (zb != null && zb.Length != 6)
                        return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                            "INVALID_PARAMETER", "zoom_box needs 6 numbers [x1,y1,z1,x2,y2,z2] in meters.");
                }
                var info = new JObject();
                bool focusZoomed = false;
                if (focus.Count > 0)
                {
                    var asmF = modelDoc as IAssemblyDoc;
                    if (asmF == null)
                        return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                            "WRONG_DOCUMENT_TYPE", "focus needs an active assembly.");
                    var comps = new List<IComponent2>();
                    foreach (var n in focus)
                    {
                        var c = FindComponentByName(asmF, n);
                        if (c == null)
                            return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                                "COMPONENT_NOT_FOUND", ComponentNotFoundMessage(asmF, n));
                        comps.Add(c);
                    }
                    double[] u = null;
                    foreach (var c in comps)
                    {
                        var b = ComponentBox(c);
                        if (b == null) continue;
                        if (u == null) u = (double[])b.Clone();
                        else for (int i = 0; i < 3; i++) { u[i] = Math.Min(u[i], b[i]); u[i + 3] = Math.Max(u[i + 3], b[i + 3]); }
                    }
                    if (u == null)
                        return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                            "NO_GEOMETRY", "The focus components have no bounding box (suppressed or lightweight without graphics).");
                    info["focus_box_mm"] = new JArray(u.Select(v => Math.Round(v * 1000, 1)));
                    if (isolate && !IsolateComponents(asmF, comps)) info["isolate_failed"] = true;
                    if (zb == null)
                    {
                        // Zoom on the components' world box, projected into the view (after the
                        // isolate, which can re-frame the view). ViewZoomToSelection framed nested
                        // components poorly: off-centre, part of them outside the image.
                        modelDoc.ViewZoomtofit2();
                        ZoomToModelBox(modelDoc, u, margin);
                        focusZoomed = true;
                    }
                }
                // Isolate hides components, not sketches: the 3D sketches of route sub-assemblies
                // (and other sketches / curves shown in the assembly) stayed in the image as stray
                // lines. Hide sketches and curves for the capture; restored in finally.
                bool hideSketches = p?.Value<bool?>("hide_sketches") ?? isolate;
                if (hideSketches) HideSketchesForCapture(modelDoc);
                // zoom_box wins over the focus box when both are given: focus then only names what
                // isolate shows (a small region of a large assembly, isolated and zoomed in one capture).
                if (focusZoomed) info["zoomed_on"] = "focus";
                else if (zb != null)
                {
                    modelDoc.ViewZoomtofit2();
                    ZoomToModelBox(modelDoc, zb, margin);
                    info["zoomed_on"] = "zoom_box";
                }
                else if (fit) { modelDoc.ViewZoomtofit2(); info["zoomed_on"] = "fit"; }
                else info["zoomed_on"] = "none";
                modelDoc.GraphicsRedraw2();

                string dir = Path.GetDirectoryName(filePath);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                tmpBmp = Path.Combine(Path.GetTempPath(), "solidpilot_" + Guid.NewGuid().ToString("N") + ".bmp");

                if (!modelDoc.SaveBMP(tmpBmp, width, height) || !File.Exists(tmpBmp))
                    return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                        "SCREENSHOT_FAILED", "IModelDoc2.SaveBMP did not write an image (is the document window visible?).");

                int outW, outH;
                using (var shot = new Bitmap(tmpBmp))
                using (var composed = ComposeWithCaption(shot, caption))
                {
                    composed.Save(filePath, ImageFormat.Png);
                    outW = composed.Width;
                    outH = composed.Height;
                }

                info["file_path"] = filePath;
                info["width"] = outW;
                info["height"] = outH;
                info["view"] = view;
                if (up == "z" && !string.Equals(view, "current", StringComparison.OrdinalIgnoreCase)) info["up"] = "z";
                if (_isolated != null)
                {
                    info["isolated"] = true;
                    RestoreHidden(modelDoc);
                }
                if (_hiddenToggles != null)
                {
                    info["sketches_hidden"] = true;
                    RestoreSketchDisplay();
                }
                try { if (!wasDirty && modelDoc.GetSaveFlag()) info["marked_modified"] = true; } catch { }

                return new ExecutionResponse
                {
                    OperationId = request.OperationId,
                    Status = "COMPLETED",
                    Verified = true,
                    StateVersion = _guard.GetCurrentStateVersion(),
                    CadState = new CadState
                    {
                        StateVersion = _guard.GetCurrentStateVersion(),
                        ActiveDocument = modelDoc.GetTitle(),
                        DocumentType = null,
                        ActiveSketch = null,
                        Features = new List<string> { info.ToString(Newtonsoft.Json.Formatting.None) },
                        Dimensions = new List<string>()
                    },
                    Error = null
                };
            }
            catch (COMException ex)
            {
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                    "COM_ERROR", ex.Message);
            }
            catch (Exception ex)
            {
                return BuildFailed(request.OperationId, _guard.GetCurrentStateVersion(),
                    "UNEXPECTED_ERROR", ex.Message);
            }
            finally
            {
                if (tmpBmp != null) try { File.Delete(tmpBmp); } catch { }
                if (_isolated != null) try { RestoreHidden(_solidWorks.IActiveDoc2 as IModelDoc2); } catch { }
                if (_hiddenToggles != null) try { RestoreSketchDisplay(); } catch { }
            }
        }

        // Turn the current (standard, Y-up) view into the same view of a Z-up model: model Z is
        // shown where SolidWorks shows Y, and -Y faces the viewer in 'front'. The view rotation R
        // maps model points to view coordinates as row vectors (v = p * R, as ZoomToModelBox reads
        // it); the Z-up view is R' = M * R with M taking (x, y, z) to (x, z, -y).
        private bool ViewZUp(IModelDoc2 doc)
        {
            try
            {
                var view = doc.ActiveView as IModelView;
                var a = (view?.Orientation3 as MathTransform)?.ArrayData as double[];
                if (a == null || a.Length < 13) return false;
                var b = (double[])a.Clone();
                for (int j = 0; j < 3; j++)
                {
                    b[3 + j] = -a[6 + j];   // R'[1] = -R[2]
                    b[6 + j] = a[3 + j];    // R'[2] =  R[1]
                }
                var mu = _solidWorks.GetMathUtility() as IMathUtility;
                if (!(mu?.CreateTransform(b) is MathTransform t)) return false;
                view.Orientation3 = t;
                doc.GraphicsRedraw2();
                return true;
            }
            catch { return false; }
        }

        private IAssemblyDoc _isolated;

        // View > Hide/Show toggles switched off for a capture, with their previous values
        // (swUserPreferenceToggle_e: 196 swDisplaySketches, 195 swDisplayCurves).
        private static readonly int[] SketchDisplayToggles = { 196, 195 };
        private IModelDoc2 _hiddenTogglesDoc;
        private Dictionary<int, bool> _hiddenToggles;

        private void HideSketchesForCapture(IModelDoc2 doc)
        {
            var prev = new Dictionary<int, bool>();
            foreach (int t in SketchDisplayToggles)
            {
                try
                {
                    bool on = doc.GetUserPreferenceToggle(t);
                    prev[t] = on;
                    if (on) doc.SetUserPreferenceToggle(t, false);
                }
                catch { }
            }
            _hiddenTogglesDoc = doc;
            _hiddenToggles = prev;
        }

        private void RestoreSketchDisplay()
        {
            var doc = _hiddenTogglesDoc;
            var prev = _hiddenToggles;
            _hiddenTogglesDoc = null;
            _hiddenToggles = null;
            if (doc == null || prev == null) return;
            foreach (var kv in prev)
                if (kv.Value) try { doc.SetUserPreferenceToggle(kv.Key, true); } catch { }
            try { doc.GraphicsRedraw2(); } catch { }
        }

        // SolidWorks' own Isolate command on the selected components (IAssemblyDoc.Isolate, a
        // temporary view mode left with ExitIsolate). Setting IComponent2.Visible per component did
        // not show in the capture (and took 83 s for ~850 leaves).
        private bool IsolateComponents(IAssemblyDoc asm, List<IComponent2> comps)
        {
            var doc = asm as IModelDoc2;
            doc.ClearSelection2(true);
            foreach (var c in comps) try { c.Select4(true, null, false); } catch { }
            bool ok = false;
            try { asm.SetIsolateVisibility(0 /* hidden */); } catch { }
            try { ok = asm.Isolate(); } catch { }
            doc.ClearSelection2(true);
            if (ok) _isolated = asm;
            return ok;
        }

        private void RestoreHidden(IModelDoc2 doc)
        {
            var asm = _isolated;
            _isolated = null;
            if (asm == null) return;
            try { asm.ExitIsolate(); } catch { }
            try { (asm as IModelDoc2)?.GraphicsRedraw2(); } catch { }
        }

        // ViewZoomTo2 takes the zoom rectangle in VIEW coordinates (the screen-aligned frame of
        // IModelView.Orientation3), not the corners of a model-space box: passing a box's min / max
        // corners framed another region in an isometric view (found 2026-11-13 by comparing with
        // ViewZoomToSelection on the same component; only view coordinates matched). Project the 8
        // corners into the view frame (row vectors, v = p * R), take their 2D extent plus the margin.
        private static void ZoomToModelBox(IModelDoc2 doc, double[] b, double margin)
        {
            var view = doc.ActiveView as IModelView;
            var ori = view?.Orientation3 as MathTransform;
            var a = ori?.ArrayData as double[];
            if (a == null || a.Length < 9)
            {
                doc.ViewZoomTo2(b[0], b[1], b[2], b[3], b[4], b[5]);
                return;
            }
            double minX = double.MaxValue, minY = double.MaxValue, maxX = double.MinValue, maxY = double.MinValue, sumZ = 0;
            for (int m = 0; m < 8; m++)
            {
                double x = (m & 1) == 0 ? b[0] : b[3], y = (m & 2) == 0 ? b[1] : b[4], z = (m & 4) == 0 ? b[2] : b[5];
                double vx = x * a[0] + y * a[3] + z * a[6];
                double vy = x * a[1] + y * a[4] + z * a[7];
                sumZ += x * a[2] + y * a[5] + z * a[8];
                minX = Math.Min(minX, vx); maxX = Math.Max(maxX, vx);
                minY = Math.Min(minY, vy); maxY = Math.Max(maxY, vy);
            }
            double zc = sumZ / 8, mx = (maxX - minX) * margin, my = (maxY - minY) * margin;
            double x1 = minX - mx, y1 = minY - my, x2 = maxX + mx, y2 = maxY + my;
            doc.ViewZoomTo2(x1, y1, zc, x2, y2, zc);

            // ViewZoomTo2 sets the scale right but, depending on the pan before it, not the centre
            // (2026-11-13: the box landed 135 px right of the centre of a 1920 px view after a zoom
            // to fit of a large assembly). Measure where the box lands (IModelView.Transform: model
            // to window pixels) and shift the rectangle by the error until it is centred.
            int w, h;
            if (!ViewClientSize(view, out w, out h)) return;
            for (int pass = 0; pass < 3; pass++)
            {
                var px = LandedPixelBox(view, b);
                if (px == null) return;
                double s = px[4];
                if (s <= 0) return;
                double ex = (px[0] + px[2]) / 2 - w / 2.0, ey = (px[1] + px[3]) / 2 - h / 2.0;
                if (Math.Abs(ex) < 2 && Math.Abs(ey) < 2) return;
                // A rectangle moved by +d (view m) moves the model by -d*s px in x and +d*s px in y
                // (window y points down).
                double dx = ex / s, dy = -ey / s;
                x1 += dx; x2 += dx; y1 += dy; y2 += dy;
                doc.ViewZoomTo2(x1, y1, zc, x2, y2, zc);
            }
        }

        // Pixel box [xmin, ymin, xmax, ymax, scale] of a model box in the view window
        // (IModelView.Transform: rotation, translation in pixels, pixels per meter; row vectors).
        private static double[] LandedPixelBox(IModelView view, double[] b)
        {
            var x = (view?.Transform as MathTransform)?.ArrayData as double[];
            if (x == null || x.Length < 13) return null;
            double s = x[12];
            double a = double.MaxValue, c = double.MaxValue, d = double.MinValue, e = double.MinValue;
            for (int m = 0; m < 8; m++)
            {
                double px = (m & 1) == 0 ? b[0] : b[3], py = (m & 2) == 0 ? b[1] : b[4], pz = (m & 4) == 0 ? b[2] : b[5];
                double u = (px * x[0] + py * x[3] + pz * x[6]) * s + x[9];
                double v = (px * x[1] + py * x[4] + pz * x[7]) * s + x[10];
                a = Math.Min(a, u); d = Math.Max(d, u); c = Math.Min(c, v); e = Math.Max(e, v);
            }
            return new[] { a, c, d, e, s };
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct ClientRect { public int Left, Top, Right, Bottom; }

        [DllImport("user32.dll")]
        private static extern bool GetClientRect(IntPtr hWnd, out ClientRect rect);

        // Size in pixels of the view's graphics area (= the SaveBMP image at width / height 0).
        private static bool ViewClientSize(IModelView view, out int w, out int h)
        {
            w = h = 0;
            try
            {
                long hwnd = view.GetViewHWndx64();
                if (hwnd == 0 || !GetClientRect(new IntPtr(hwnd), out var r)) return false;
                w = r.Right - r.Left;
                h = r.Bottom - r.Top;
                return w > 0 && h > 0;
            }
            catch { return false; }
        }

        // The screenshot, with the caption's lines (split on '\n') in a white band below it.
        private static Bitmap ComposeWithCaption(Bitmap shot, string caption)
        {
            if (string.IsNullOrWhiteSpace(caption))
                return new Bitmap(shot);

            string[] lines = caption.Replace("\r\n", "\n").Split('\n');
            using (var font = new Font("Segoe UI", 13f, FontStyle.Regular, GraphicsUnit.Pixel))
            using (var bold = new Font("Segoe UI", 15f, FontStyle.Bold, GraphicsUnit.Pixel))
            {
                const int pad = 12, gap = 4;
                int bandH = pad * 2;
                using (var probe = Graphics.FromImage(shot))
                {
                    for (int i = 0; i < lines.Length; i++)
                        bandH += (int)Math.Ceiling(probe.MeasureString(lines[i], i == 0 ? bold : font).Height) + gap;
                }

                var outBmp = new Bitmap(shot.Width, shot.Height + bandH);
                using (var g = Graphics.FromImage(outBmp))
                {
                    g.Clear(Color.White);
                    g.DrawImage(shot, 0, 0, shot.Width, shot.Height);
                    g.DrawLine(Pens.Gray, 0, shot.Height, shot.Width, shot.Height);
                    g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
                    float y = shot.Height + pad;
                    for (int i = 0; i < lines.Length; i++)
                    {
                        var f = i == 0 ? bold : font;
                        g.DrawString(lines[i], f, Brushes.Black, pad, y);
                        y += g.MeasureString(lines[i], f).Height + gap;
                    }
                }
                return outBmp;
            }
        }
    }
}
