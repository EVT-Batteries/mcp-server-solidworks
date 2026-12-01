using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.CompilerServices;
using SolidWorks.Interop.sldworks;
using SolidworksExecution.Infrastructure;

namespace SolidworksExecution.Services
{
    // SolidWorksService partial: reading the lines and arcs of a (route) sketch in bulk.
    // Every cross-process call costs ~1-5 ms, and a point read the usual way is four calls
    // (GetStartPoint2, X, Y, Z): 18-37 s for a 656-segment route sketch, read several times per
    // route_path / routing_status call. ISketch.GetLines2 / GetArcs2 return every line / arc in one
    // call each, in GetSketchSegments order (measured on a 656-segment route sketch: same order,
    // bit-identical coordinates, 0.03 s). Per segment only GetType and ConstructionGeometry remain
    // (~2 ms each), so the bulk values can be matched to their segment objects.
    public partial class SolidWorksService
    {
        // One sketch line (Kind 0) or arc (Kind 1); Kind -1 = another segment type (no points).
        // Coordinates in the sketch's own frame (m), as ISketchPoint.X / Y / Z give them.
        internal sealed class SketchSeg
        {
            public object Obj;
            public int Kind = -1;
            public bool Construction;
            public double[] Start, End, Center;
            public double Radius => Center == null || Start == null ? 0 : Dist(Start, Center);
        }

        private sealed class RefComparer : IEqualityComparer<object>
        {
            public new bool Equals(object a, object b) => ReferenceEquals(a, b);
            public int GetHashCode(object o) => RuntimeHelpers.GetHashCode(o);
        }

        private const int LineRecord = 12;   // GetLines2: colour, type, style, width, layer, layer override, start xyz, end xyz
        private const int ArcRecord = 16;    // GetArcs2: same 6 header values, start xyz, end xyz, centre xyz, direction

        // Every segment of the sketch, in GetSketchSegments order. Falls back to reading each
        // segment on its own when the bulk arrays do not match the segment list (counts per type, or
        // a spot check of the first and last line / arc).
        private static List<SketchSeg> ReadSketchSegments(ISketch sk)
        {
            var list = new List<SketchSeg>();
            object so;
            using (Profiler.Tally("GetSketchSegments(sketch)")) so = sk?.GetSketchSegments();
            if (!(so is object[] segs)) return list;
            using (Profiler.Span("sketch_read"))
            {
                foreach (var o in segs)
                {
                    var s = new SketchSeg { Obj = o };
                    if (o is ISketchSegment seg)
                    {
                        try { s.Kind = seg.GetType(); } catch { s.Kind = -1; }
                        if (s.Kind != 0 && s.Kind != 1) s.Kind = -1;
                        try { s.Construction = seg.ConstructionGeometry; } catch { }
                    }
                    list.Add(s);
                }
                double[] L = null, A = null;
                try { L = sk.GetLines2(1) as double[]; } catch { }
                try { A = sk.GetArcs2() as double[]; } catch { }
                var lines = list.Where(s => s.Kind == 0).ToList();
                var arcs = list.Where(s => s.Kind == 1).ToList();
                bool bulk = L != null && A != null && L.Length == lines.Count * LineRecord && A.Length == arcs.Count * ArcRecord;
                if (bulk)
                {
                    for (int i = 0; i < lines.Count; i++)
                    {
                        lines[i].Start = Slice(L, i * LineRecord + 6);
                        lines[i].End = Slice(L, i * LineRecord + 9);
                    }
                    for (int i = 0; i < arcs.Count; i++)
                    {
                        arcs[i].Start = Slice(A, i * ArcRecord + 6);
                        arcs[i].End = Slice(A, i * ArcRecord + 9);
                        arcs[i].Center = Slice(A, i * ArcRecord + 12);
                    }
                    // Spot check: the order matches when the first and last of each type agree.
                    foreach (var s in new[] { lines.FirstOrDefault(), lines.LastOrDefault(), arcs.FirstOrDefault(), arcs.LastOrDefault() })
                    {
                        if (s == null) continue;
                        var one = ReadSegment(s.Obj);
                        if (one?.Start == null || !Same(one.Start, s.Start) || !Same(one.End, s.End)) { bulk = false; break; }
                    }
                }
                if (!bulk)
                {
                    using (Profiler.Span("sketch_read_per_segment"))
                    for (int i = 0; i < list.Count; i++)
                    {
                        var one = ReadSegment(list[i].Obj);
                        if (one == null) continue;
                        list[i].Start = one.Start; list[i].End = one.End; list[i].Center = one.Center;
                    }
                }
            }
            return list;
        }

        // One segment on its own: GetType, then the array getters (one call per point instead of four).
        private static SketchSeg ReadSegment(object o)
        {
            var s = new SketchSeg { Obj = o };
            if (!(o is ISketchSegment seg)) return s;
            try { s.Kind = seg.GetType(); } catch { return s; }
            try { s.Construction = seg.ConstructionGeometry; } catch { }
            try
            {
                if (s.Kind == 0 && o is ISketchLine ln)
                {
                    s.Start = ln.GetStartPoint() as double[];
                    s.End = ln.GetEndPoint() as double[];
                }
                else if (s.Kind == 1 && o is ISketchArc arc)
                {
                    s.Start = arc.GetStartPoint() as double[];
                    s.End = arc.GetEndPoint() as double[];
                    s.Center = arc.GetCenterPoint() as double[];
                }
                else s.Kind = -1;
            }
            catch { s.Kind = -1; s.Start = s.End = s.Center = null; }
            if (s.Kind >= 0 && (s.Start == null || s.End == null || (s.Kind == 1 && s.Center == null))) s.Kind = -1;
            return s;
        }

        // The sketch's segments by object, for lookups of the segments another API returns (route
        // segment IDs -> IElectricalRoute.GetSketchSegments: the same objects as GetSketchSegments).
        private static Dictionary<object, SketchSeg> SketchSegIndex(ISketch sk) => SketchSegIndex(ReadSketchSegments(sk));

        private static Dictionary<object, SketchSeg> SketchSegIndex(IEnumerable<SketchSeg> segs)
        {
            var d = new Dictionary<object, SketchSeg>(new RefComparer());
            foreach (var s in segs)
                if (s.Obj != null) d[s.Obj] = s;
            return d;
        }

        private static double[] Slice(double[] a, int i) => new[] { a[i], a[i + 1], a[i + 2] };

        private static bool Same(double[] a, double[] b) =>
            a != null && b != null && a.Length >= 3 && b.Length >= 3 && a[0] == b[0] && a[1] == b[1] && a[2] == b[2];

        // The two ends of a line or arc, each with the unit tangent pointing from that end into the
        // segment (arcs: the part of the chord perpendicular to the radius; route fillets sweep less
        // than 180 deg). Null for other segment types or a degenerate line.
        private static List<Tuple<double[], double[]>> SegmentEnds(SketchSeg s)
        {
            if (s == null || s.Start == null || s.End == null) return null;
            var a = s.Start; var b = s.End;
            if (s.Kind == 0)
            {
                if (Dist(a, b) < 1e-12) return null;
                return new List<Tuple<double[], double[]>>
                {
                    Tuple.Create(a, Unit(Sub(b, a))),
                    Tuple.Create(b, Unit(Sub(a, b))),
                };
            }
            if (s.Kind == 1 && s.Center != null)
            {
                var c = s.Center;
                double[] Tan(double[] p, double[] q)
                {
                    double[] rad = Unit(Sub(p, c));
                    double[] chord = Sub(q, p);
                    return Unit(Sub(chord, Scale(rad, Dot(chord, rad))));
                }
                return new List<Tuple<double[], double[]>> { Tuple.Create(a, Tan(a, b)), Tuple.Create(b, Tan(b, a)) };
            }
            return null;
        }
    }
}
