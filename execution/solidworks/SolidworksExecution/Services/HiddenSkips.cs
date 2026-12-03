using System;
using System.Collections.Generic;
using System.Linq;
using Newtonsoft.Json.Linq;

namespace SolidworksExecution.Services
{
    // Hidden components a clash check left out (include_hidden=false) in or near its region. A hidden
    // part is still there (an enclosure hidden for a better view): the checks name what they
    // skipped instead of saying nothing. COM-free: the callers pass instance paths and world boxes.
    internal sealed class HiddenSkips
    {
        private readonly List<KeyValuePair<string, double[]>> _items = new List<KeyValuePair<string, double[]>>();
        private readonly HashSet<string> _seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        private readonly List<string> _noBox = new List<string>();

        // box: world bounding box [x0,y0,z0,x1,y1,z1] (m), or null when SOLIDWORKS gave none (then
        // it is counted apart: its position is unknown).
        public void Add(string path, double[] box)
        {
            if (path == null || !_seen.Add(path)) return;
            if (box == null || box.Length < 6) _noBox.Add(path);
            else _items.Add(new KeyValuePair<string, double[]>(path, box));
        }

        public int Count { get { return _items.Count + _noBox.Count; } }

        private static double Diagonal(double[] b)
        {
            double dx = b[3] - b[0], dy = b[4] - b[1], dz = b[5] - b[2];
            return Math.Sqrt(dx * dx + dy * dy + dz * dz);
        }

        // {count, largest [{component, box_mm, size_mm}] (by box diagonal: a thin wall has a large
        // diagonal but a small volume), components (every path, capped), without_box, note}; null
        // when nothing was skipped.
        public JObject ToJson(int largest = 5, int maxNames = 100)
        {
            if (Count == 0) return null;
            var sorted = _items.OrderByDescending(kv => Diagonal(kv.Value)).ToList();
            var top = new JArray();
            foreach (var kv in sorted.Take(largest))
            {
                var b = kv.Value;
                top.Add(new JObject
                {
                    ["component"] = kv.Key,
                    ["box_mm"] = new JArray(b.Take(6).Select(v => Math.Round(v * 1000, 1))),
                    ["size_mm"] = new JArray(Math.Round((b[3] - b[0]) * 1000, 1), Math.Round((b[4] - b[1]) * 1000, 1), Math.Round((b[5] - b[2]) * 1000, 1)),
                });
            }
            var o = new JObject
            {
                ["count"] = Count,
                ["largest"] = top,
                ["components"] = new JArray(sorted.Take(maxNames).Select(kv => kv.Key).ToArray()),
            };
            if (_noBox.Count > 0)
            {
                o["without_box"] = _noBox.Count;
                o["without_box_components"] = new JArray(_noBox.Take(20).ToArray());
            }
            o["note"] = "Hidden components still occupy space and were NOT checked: pass include_hidden=true to check them.";
            return o;
        }
    }
}
