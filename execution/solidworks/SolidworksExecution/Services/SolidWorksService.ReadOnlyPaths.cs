using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;

namespace SolidworksExecution.Services
{
    // SolidWorksService partial: the read-only path fragments the save guard (SaveBlockReason) and
    // file_dependencies' read_only_location use. They come from two places: the server's own
    // environment (SOLIDPILOT_READONLY_PATHS, inherited from whoever started the exe) and the
    // adapter, which sends its own fragments with each request (ToolRequest.ReadOnlyPaths). The guard
    // uses both, so an exe started without the variable still refuses the adapter's read-only paths.
    // /health and /ensure_ready report the server's own fragments, so the adapter can tell an exe
    // started with another environment.
    public partial class SolidWorksService
    {
        public const string ReadOnlyPathsVariable = "SOLIDPILOT_READONLY_PATHS";

        // The fragments of the request running on this (STA) thread; set by the controller around
        // Dispatch, so nested calls (import_step -> open_document) see them too.
        [ThreadStatic] private static string[] _requestReadOnly;

        public static void SetRequestReadOnlyPaths(string raw)
        {
            _requestReadOnly = string.IsNullOrEmpty(raw) ? null : SplitFragments(raw);
        }

        // ';'-separated fragments, trimmed, '/' written as '\' (paths are compared normalised).
        private static string[] SplitFragments(string raw)
        {
            if (string.IsNullOrEmpty(raw)) return new string[0];
            return raw.Split(new[] { ';' }, StringSplitOptions.RemoveEmptyEntries)
                .Select(f => f.Trim().Replace('/', '\\'))
                .Where(f => f.Length > 0)
                .Distinct(StringComparer.OrdinalIgnoreCase)
                .ToArray();
        }

        public static string[] EnvReadOnlyFragments() =>
            SplitFragments(System.Environment.GetEnvironmentVariable(ReadOnlyPathsVariable));

        // The server's own fragments plus the running request's.
        private static IEnumerable<string> ReadOnlyFragments()
        {
            var own = EnvReadOnlyFragments();
            var req = _requestReadOnly;
            return req == null || req.Length == 0 ? own : own.Concat(req).Distinct(StringComparer.OrdinalIgnoreCase);
        }

        // For /health and /ensure_ready, read without SolidWorks: the server's own read-only
        // fragments, that it also accepts the adapter's, and which exe runs (path, build time, pid).
        public static void AddServerInfo(IDictionary<string, object> info)
        {
            info["readOnlyPaths"] = EnvReadOnlyFragments();
            info["acceptsRequestReadOnlyPaths"] = true;
            try
            {
                string exe = Assembly.GetExecutingAssembly().Location;
                info["exePath"] = exe;
                info["exeBuiltUtc"] = File.GetLastWriteTimeUtc(exe).ToString("o");
            }
            catch { /* diagnostic only */ }
            try
            {
                using (var me = Process.GetCurrentProcess())
                {
                    info["serverPid"] = me.Id;
                    info["serverStartedUtc"] = me.StartTime.ToUniversalTime().ToString("o");
                }
            }
            catch { /* diagnostic only */ }
        }
    }
}
