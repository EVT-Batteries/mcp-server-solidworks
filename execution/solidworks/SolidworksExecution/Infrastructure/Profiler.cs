using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Threading;
using Newtonsoft.Json.Linq;

namespace SolidworksExecution.Infrastructure
{
    /// <summary>
    /// Phase spans of the tool call running on the STA thread.
    ///
    /// Two jobs, one mechanism:
    ///  - Activity (always on): which call runs, which phase it is in and since when, and the
    ///    phase that finished last. Read from any thread by <see cref="Activity"/> (GET
    ///    api/tool/activity), so a caller can tell a call that moves from phase to phase from one
    ///    that sits in a single COM call. Cost per span: one small object and a lock.
    ///  - Profile (opt-in): the spans of the call with their durations, returned in the response
    ///    (<c>profile</c>) when the request carries <c>profile: true</c> or the server's
    ///    environment has SOLIDPILOT_PROFILE=1. Nothing is collected otherwise.
    ///
    /// Use in a tool method (all on the STA thread; calls from other threads are ignored):
    ///   using (Profiler.Span("interference")) { ... }       a nested block
    ///   Profiler.Phase("ExitRoute"); rm.ExitRoute();         a linear step: ends the previous
    ///   Profiler.Phase("EditRebuild3"); doc.EditRebuild3();  Phase of the same block, starts this
    ///   Profiler.Phase(null);                                ends the last one
    ///   using (Profiler.Tally("GetModelDoc2")) { ... }       per-item cost of a loop: summed by
    ///                                                        name (count, total, max), no span
    /// A helper method that uses Phase opens its own block first (using Span), so its phases nest
    /// under the caller's instead of ending the caller's phase. A span left open (an early return,
    /// an exception) is closed by the block around it, at the latest by <see cref="EndCall"/>.
    /// Name a phase after the COM call it waits on when it is one call.
    /// </summary>
    public static class Profiler
    {
        /// <summary>Profile every call, whatever the request says (server environment).</summary>
        public static readonly bool EnvEnabled = IsOn(System.Environment.GetEnvironmentVariable("SOLIDPILOT_PROFILE"));

        /// <summary>Spans kept per call; later ones are counted in <c>dropped</c>.</summary>
        private const int MaxSpans = 4000;

        private static readonly object _lock = new object();
        private static readonly double MsPerTick = 1000.0 / Stopwatch.Frequency;

        // The running call. Written on the STA thread; the fields Activity reads are written
        // under _lock.
        private static int _threadId = -1;
        private static bool _collect;
        private static long _arrived;
        private static long _started;
        private static DateTime _startedUtc;
        private static string _tool;
        private static string _operationId;
        private static ProfSpan _top;
        private static List<ProfSpan> _spans;
        private static Dictionary<string, TallyEntry> _tallies;
        private static int _spanCount;
        private static int _dropped;

        private static string _lastPhase;
        private static double _lastPhaseMs;
        private static long _lastPhaseEnd;

        private static string _lastTool;
        private static double _lastCallMs;
        private static long _lastCallEnd;

        private sealed class TallyEntry
        {
            public int Count;
            public long Ticks;
            public long MaxTicks;
        }

        private static bool IsOn(string v)
        {
            if (string.IsNullOrWhiteSpace(v)) return false;
            v = v.Trim().ToLowerInvariant();
            return v == "1" || v == "true" || v == "yes" || v == "on";
        }

        private static bool OnCallThread => _threadId == Thread.CurrentThread.ManagedThreadId;

        /// <summary>
        /// Start of a tool call, on the STA thread. <paramref name="arrivedTicks"/>: the
        /// Stopwatch timestamp when the request arrived (queue wait = now - arrived).
        /// </summary>
        public static void BeginCall(string tool, string operationId, bool collect, long arrivedTicks)
        {
            lock (_lock)
            {
                _threadId = Thread.CurrentThread.ManagedThreadId;
                _collect = collect || EnvEnabled;
                _arrived = arrivedTicks;
                _started = Stopwatch.GetTimestamp();
                _startedUtc = DateTime.UtcNow;
                _tool = tool;
                _operationId = operationId;
                _top = null;
                _spans = _collect ? new List<ProfSpan>(64) : null;
                _tallies = null;
                _spanCount = 0;
                _dropped = 0;
                _lastPhase = null;
            }
        }

        /// <summary>
        /// End of the call started by <see cref="BeginCall"/>: closes what is still open and
        /// returns the profile ({queue_ms, exec_ms, spans [{n, d, t, ms, c?, x?}], tallies?,
        /// dropped?}; t = ms after the call started, d = nesting depth), or null when the call
        /// was not profiled.
        /// </summary>
        public static JObject EndCall()
        {
            if (!OnCallThread) return null;
            long now = Stopwatch.GetTimestamp();
            JObject profile = null;
            lock (_lock)
            {
                while (_top != null) Close(_top, now);
                if (_collect)
                {
                    var spans = new JArray();
                    foreach (var s in _spans)
                    {
                        var j = new JObject
                        {
                            ["n"] = s.Name,
                            ["d"] = s.Depth,
                            ["t"] = Math.Round((s.Start - _started) * MsPerTick, 1),
                            ["ms"] = Math.Round((s.End - s.Start) * MsPerTick, 1),
                        };
                        if (s.Count != 0) j["c"] = s.Count;
                        if (!string.IsNullOrEmpty(s.Detail)) j["x"] = s.Detail;
                        spans.Add(j);
                    }
                    profile = new JObject
                    {
                        ["tool"] = _tool,
                        ["queue_ms"] = Math.Round((_started - _arrived) * MsPerTick, 1),
                        ["exec_ms"] = Math.Round((now - _started) * MsPerTick, 1),
                        ["spans"] = spans,
                    };
                    if (_tallies != null && _tallies.Count > 0)
                    {
                        var tj = new JObject();
                        foreach (var kv in _tallies)
                            tj[kv.Key] = new JObject
                            {
                                ["c"] = kv.Value.Count,
                                ["ms"] = Math.Round(kv.Value.Ticks * MsPerTick, 1),
                                ["max_ms"] = Math.Round(kv.Value.MaxTicks * MsPerTick, 1),
                            };
                        profile["tallies"] = tj;
                    }
                    if (_dropped > 0) profile["dropped"] = _dropped;
                }
                _lastTool = _tool;
                _lastCallMs = (now - _started) * MsPerTick;
                _lastCallEnd = now;
                _tool = null;
                _operationId = null;
                _spans = null;
                _tallies = null;
                _collect = false;
                _threadId = -1;
            }
            return profile;
        }

        /// <summary>A nested block: <c>using (Profiler.Span("name")) { ... }</c>.</summary>
        public static ProfSpan Span(string name, string detail = null)
        {
            return Open(name, detail, false);
        }

        /// <summary>
        /// A linear step: ends the previous Phase of the current block (if one is open) and
        /// starts <paramref name="name"/>; null only ends. Returns the span (to set Count).
        /// </summary>
        public static ProfSpan Phase(string name, string detail = null)
        {
            if (!OnCallThread) return ProfSpan.None;
            if (_top != null && _top.IsPhase)
                lock (_lock) Close(_top, Stopwatch.GetTimestamp());
            return name == null ? ProfSpan.None : Open(name, detail, true);
        }

        /// <summary>
        /// The summed cost of one kind of step in a loop, when the call is profiled:
        /// <c>using (Profiler.Tally("name")) { ... }</c>. Does not change the current phase.
        /// </summary>
        public static ProfTally Tally(string name)
        {
            return _collect && OnCallThread ? new ProfTally(name, Stopwatch.GetTimestamp()) : default(ProfTally);
        }

        internal static void EndTally(string name, long start)
        {
            if (name == null || !_collect || !OnCallThread) return;
            long ticks = Stopwatch.GetTimestamp() - start;
            if (_tallies == null) _tallies = new Dictionary<string, TallyEntry>();
            TallyEntry e;
            if (!_tallies.TryGetValue(name, out e)) _tallies[name] = e = new TallyEntry();
            e.Count++;
            e.Ticks += ticks;
            if (ticks > e.MaxTicks) e.MaxTicks = ticks;
        }

        private static ProfSpan Open(string name, string detail, bool isPhase)
        {
            if (!OnCallThread) return ProfSpan.None;
            var s = new ProfSpan
            {
                Name = name,
                Detail = detail,
                IsPhase = isPhase,
                Parent = _top,
                Depth = _top == null ? 0 : _top.Depth + 1,
                Start = Stopwatch.GetTimestamp(),
            };
            lock (_lock)
            {
                _top = s;
                _spanCount++;
                if (_collect)
                {
                    if (_spans.Count < MaxSpans) _spans.Add(s);
                    else _dropped++;
                }
            }
            return s;
        }

        internal static void End(ProfSpan span)
        {
            if (span == null || span.Closed || ReferenceEquals(span, ProfSpan.None) || !OnCallThread) return;
            long now = Stopwatch.GetTimestamp();
            lock (_lock)
            {
                // Close what was left open above it (phases, spans skipped by an early exit).
                bool open = false;
                for (var s = _top; s != null; s = s.Parent)
                    if (ReferenceEquals(s, span)) { open = true; break; }
                if (!open) { span.Closed = true; span.End = now; return; }
                while (!ReferenceEquals(_top, span)) Close(_top, now);
                Close(span, now);
            }
        }

        // Under _lock.
        private static void Close(ProfSpan s, long now)
        {
            s.End = now;
            s.Closed = true;
            _top = s.Parent;
            _lastPhase = s.Name;
            _lastPhaseMs = (now - s.Start) * MsPerTick;
            _lastPhaseEnd = now;
        }

        /// <summary>
        /// What the STA thread is doing now, for any thread: {busy, tool, operationId, runningS,
        /// phase, phasePath, phaseDetail, phaseS, lastPhase, lastPhaseMs, lastPhaseEndedS,
        /// spansDone} while a call runs, plus lastCall {tool, ms, endedS} and profiling.
        /// phase = the innermost open span (absent between spans: the call's own code runs).
        /// </summary>
        public static Dictionary<string, object> Activity()
        {
            var a = new Dictionary<string, object>();
            long now = Stopwatch.GetTimestamp();
            lock (_lock)
            {
                a["busy"] = _tool != null;
                a["profiling"] = _tool != null ? _collect : EnvEnabled;
                if (_tool != null)
                {
                    a["tool"] = _tool;
                    a["operationId"] = _operationId;
                    a["startedUtc"] = _startedUtc.ToString("o");
                    a["runningS"] = Math.Round((now - _started) * MsPerTick / 1000.0, 1);
                    a["spansDone"] = _spanCount;
                    if (_top != null)
                    {
                        var names = new List<string>();
                        for (var s = _top; s != null; s = s.Parent) names.Insert(0, s.Name);
                        a["phase"] = _top.Name;
                        a["phasePath"] = string.Join("/", names);
                        if (!string.IsNullOrEmpty(_top.Detail)) a["phaseDetail"] = _top.Detail;
                        a["phaseS"] = Math.Round((now - _top.Start) * MsPerTick / 1000.0, 1);
                    }
                    if (_lastPhase != null)
                    {
                        a["lastPhase"] = _lastPhase;
                        a["lastPhaseMs"] = Math.Round(_lastPhaseMs, 1);
                        a["lastPhaseEndedS"] = Math.Round((now - _lastPhaseEnd) * MsPerTick / 1000.0, 1);
                    }
                }
                if (_lastTool != null)
                    a["lastCall"] = new Dictionary<string, object>
                    {
                        ["tool"] = _lastTool,
                        ["ms"] = Math.Round(_lastCallMs, 1),
                        ["endedS"] = Math.Round((now - _lastCallEnd) * MsPerTick / 1000.0, 1),
                    };
            }
            return a;
        }
    }

    /// <summary>One phase of a tool call (see <see cref="Profiler"/>). Dispose ends it.</summary>
    public sealed class ProfSpan : IDisposable
    {
        internal static readonly ProfSpan None = new ProfSpan { Closed = true };

        internal string Name;
        internal bool IsPhase;
        internal ProfSpan Parent;
        internal int Depth;
        internal long Start;
        internal long End;
        internal bool Closed;

        /// <summary>Items the phase handled (components, wires, paths); 0 = not reported.</summary>
        public int Count;

        /// <summary>Short context (a path or component name, a mode); never a full file path.</summary>
        public string Detail;

        public void Dispose()
        {
            Profiler.End(this);
        }
    }

    /// <summary>One timed step of a <see cref="Profiler.Tally"/>; a no-op when not profiling.</summary>
    public struct ProfTally : IDisposable
    {
        private readonly string _name;
        private readonly long _start;

        internal ProfTally(string name, long start)
        {
            _name = name;
            _start = start;
        }

        public void Dispose()
        {
            Profiler.EndTally(_name, _start);
        }
    }
}
