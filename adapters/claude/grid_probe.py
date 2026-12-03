"""Offline clearance probe: candidate bundle paths against a saved occupancy grid.

No SOLIDWORKS, no HTTP. The grid is the JSON the `occupancy_grid` tool writes with out_path
(`{frame, origin, resolution, dims, occupied_rle, ...}`, meters); the paths take the shapes
`check_path_clearance` accepts. Each path is the same filleted polyline as route_path /
create_3d_path (a tangent arc of its bend radius at every interior point), sampled every
`step_mm` along the curve, arcs included.

Per sample: clearance = distance from the sample to the nearest occupied voxel CENTRE - half a
voxel - tube radius, the convention of corridor.py (find_corridor's min_clearance_mm), so a
corridor candidate and its offline probe agree. A sample is a hit when clearance < margin
(kind "clash" when < 0, else "margin"); consecutive hit samples merge into one run.

Voxel-resolution caveat: a voxel is occupied when any surface touches it, so the real surface
lies anywhere inside it. Clearances are accurate to about one voxel (an axis-aligned face on a
voxel boundary is exact; a face mid-voxel or a slanted face reads up to ~one voxel low), and
detail smaller than a voxel is lost. Keep margin >= one voxel where it matters and confirm a
final route with check_path_clearance in the live assembly. Space outside the grid box is
unknown: samples there are reported as outside_grid runs (not clear), and obstacles just
outside the box are not seen by samples near its faces.

A grid FILE is decoded once: the parsed JSON is kept per (path, modification time, size) and the
probe built on it (decoded occupancy, inflated map) per (file key, reach), in small LRU caches,
so repeated probes of one grid (check_plan iterations) skip the read and the decode. A rewritten
file has a new key and is read again.
"""

import json
import math
import os
import stat
from collections import OrderedDict
from pathlib import Path

import assembly_math as am
import corridor

NEAR_CORNER_M = 0.01  # a hit within this distance of a corner's arc reports near_corner
_PATH_KEYS = ("points", "bend_radii", "bend_radius", "diameter", "margin")


class GridProbeError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
def _json(value, name: str):
    """A JSON string, a path to a .json file, or an already parsed value."""
    if isinstance(value, Path):
        value = str(value)
    if isinstance(value, str):
        try:
            return am.load_json_arg(value, name)
        except (ValueError, json.JSONDecodeError) as exc:
            raise GridProbeError(f"{name}: {exc}") from exc
    return value


GRID_CACHE_SIZE = 4  # decoded grid files kept (JSON payloads)
PROBE_CACHE_SIZE = 2  # probes kept (decoded + inflated maps: the expensive part)
_GRID_CACHE: OrderedDict = OrderedDict()
_PROBE_CACHE: OrderedDict = OrderedDict()


def clear_cache() -> None:
    """Forget every cached grid file and probe."""
    _GRID_CACHE.clear()
    _PROBE_CACHE.clear()


def _file_key(grid) -> tuple | None:
    """(normalized path, mtime_ns, size) when `grid` names an existing file, else None."""
    if isinstance(grid, Path):
        grid = str(grid)
    if not isinstance(grid, str) or not grid.strip() or grid.lstrip()[:1] in ("{", "["):
        return None
    try:
        st = os.stat(grid)
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return (os.path.normcase(os.path.abspath(grid)), st.st_mtime_ns, st.st_size)


def _cache_put(cache: OrderedDict, key, value, size: int) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > size:
        cache.popitem(last=False)


def _load_grid_keyed(grid) -> tuple[dict, tuple | None, bool]:
    """(grid payload, file key or None, cache hit)."""
    key = _file_key(grid)
    if key is not None and key in _GRID_CACHE:
        _GRID_CACHE.move_to_end(key)
        return _GRID_CACHE[key], key, True
    g = _read_grid(grid)
    if key is not None:
        _cache_put(_GRID_CACHE, key, g, GRID_CACHE_SIZE)
    return g, key, False


def load_grid(grid) -> dict:
    """An occupancy_grid payload (dict) or the path of the JSON file written with out_path
    (cached per path, modification time and size: treat the result as read-only)."""
    return _load_grid_keyed(grid)[0]


def _read_grid(grid) -> dict:
    g = _json(grid, "grid_file")
    if not isinstance(g, dict):
        raise GridProbeError("grid_file must hold a JSON object")
    missing = [k for k in ("origin", "resolution", "dims") if k not in g]
    if missing:
        raise GridProbeError(f"grid has no {missing}: not an occupancy_grid payload")
    if "occupied_rle" not in g and (g.get("occupied_count") or g.get("runs")):
        raise GridProbeError(
            "grid has no occupied_rle (an occupancy_grid summary, not its out_path file)"
        )
    return g


def as_xf13(transform) -> list[float]:
    """A frame transform -> SOLIDWORKS' 13-number row-vector form (assembly_math).
    Accepts the 13 numbers (rotation row-major, translation in m, scale), a dict holding them
    under "transform" (as _component_transforms returns), or a 4x4 matrix (nested or 16 flat,
    row-major). A 4x4 with bottom row [0,0,0,1] is the column-vector form p' = M p
    (translation in the last column); one with last column [0,0,0,1] and a translation in the
    bottom row is the row-vector form p' = p M."""
    t = _json(transform, "frame_transform")
    if isinstance(t, dict):
        t = t.get("transform")
    if not isinstance(t, list):
        raise GridProbeError("frame_transform: 13 numbers or a 4x4 matrix")
    if len(t) == 4 and all(isinstance(r, list) and len(r) == 4 for r in t):
        t = [float(v) for r in t for v in r]
    t = [float(v) for v in t]
    if len(t) == 13:
        return t
    if len(t) != 16:
        raise GridProbeError("frame_transform: 13 numbers or a 4x4 matrix")
    m = [t[0:4], t[4:8], t[8:12], t[12:16]]
    tol = 1e-9
    if all(abs(v) < tol for v in m[3][:3]) and abs(m[3][3] - 1.0) < tol:
        rot = [m[j][i] for i in range(3) for j in range(3)]  # transpose to row-vector
        return rot + [m[0][3], m[1][3], m[2][3], 1.0]
    if all(abs(m[i][3]) < tol for i in range(3)) and abs(m[3][3] - 1.0) < tol:
        return [m[i][j] for i in range(3) for j in range(3)] + m[3][:3] + [1.0]
    raise GridProbeError(
        "frame_transform: a 4x4 needs [0,0,0,1] as its bottom row or column"
    )


def collect_paths(
    *,
    points=None,
    paths=None,
    paths_file=None,
    names=None,
    diameter: float = 0.0,
    bend_radius: float = 0.0,
    bend_radii=None,
) -> list[dict]:
    """The paths to probe, normalized to [{name, points, radii (one per corner), diameter,
    margin?}] in meters. Exactly one of points / paths / paths_file (a JSON file whose "paths"
    is the list: plan_probe_sizes' probe_out, a route_path / route_follow plan, or a bare list).
    names: probe only these paths (by name). A path without diameter takes `diameter`; without
    bend_radii / bend_radius it takes bend_radii / bend_radius."""
    pts = _json(points, "points")
    plist = _json(paths, "paths")
    given = [
        n
        for n, v in (("points", pts), ("paths", plist), ("paths_file", paths_file))
        if v not in (None, "", [])
    ]
    if len(given) != 1:
        raise GridProbeError(
            f"give exactly one of points / paths / paths_file (got {given})"
        )
    if paths_file not in (None, ""):
        loaded = _json(str(paths_file), "paths_file")
        plist = loaded.get("paths") if isinstance(loaded, dict) else loaded
        if not isinstance(plist, list) or not plist:
            raise GridProbeError(f"paths_file has no paths list: {paths_file}")
    elif pts not in (None, []):
        plist = [{"points": pts}]
        if bend_radii not in (None, "", []):
            plist[0]["bend_radii"] = _json(bend_radii, "bend_radii")
    if not isinstance(plist, list):
        raise GridProbeError("paths must be a list")
    plist = [p for p in plist if isinstance(p, dict)]
    wanted = _json(names, "names") if names not in (None, "", []) else None
    if wanted is not None:
        known = [str(p.get("name")) for p in plist]
        missing = [n for n in wanted if str(n) not in known]
        if missing:
            raise GridProbeError(
                f"names not in the paths: {missing}; known: {known[:60]}"
            )
        keep = {str(n) for n in wanted}
        plist = [p for p in plist if str(p.get("name")) in keep]
    default_radii = (
        _json(bend_radii, "bend_radii") if bend_radii not in (None, "") else None
    )
    out = []
    for i, p in enumerate(plist):
        name = str(p["name"]) if p.get("name") is not None else f"path_{i}"
        try:
            q = [[float(v) for v in xyz] for xyz in p.get("points") or []]
        except (TypeError, ValueError) as exc:
            raise GridProbeError(f"{name}: points must be [[x,y,z], ...]") from exc
        if len(q) < 2 or any(len(xyz) != 3 for xyz in q):
            raise GridProbeError(f"{name}: points needs at least 2 points [x, y, z]")
        radii = p.get("bend_radii")
        if radii in (None, []):
            radii = default_radii if default_radii not in (None, []) else None
        if radii in (None, []):
            r = p.get("bend_radius")
            r = bend_radius if r is None else r
            radii = [float(r)] * (len(q) - 2)
        radii = [float(r) for r in radii]
        if len(radii) != len(q) - 2 or any(r < 0 for r in radii):
            raise GridProbeError(
                f"{name}: bend_radii needs {len(q) - 2} values >= 0 (points - 2), got {radii}"
            )
        d = float(p.get("diameter") or diameter or 0.0)
        if d <= 0:
            raise GridProbeError(f"{name}: no diameter: pass diameter")
        item = {"name": name, "points": q, "radii": radii, "diameter": d}
        if p.get("margin") is not None:
            item["margin"] = float(p["margin"])
        out.append(item)
    if not out:
        raise GridProbeError("no paths to probe")
    return out


# ---------------------------------------------------------------------------
# Sampling the filleted polyline (corridor's fillet math, per-corner radii)
# ---------------------------------------------------------------------------
def sample_path(points, radii, step: float) -> tuple[list, float, str | None]:
    """Samples of the filleted polyline every `step` (m): [(point, s along the curve, leg,
    near_corner | None)], the curve length and an error (fillets that do not fit, a reversal)
    or None. An arc's first half belongs to the leg before its corner, the second half to the
    leg after it."""
    n = len(points)
    err = None
    chk = corridor.fillet_check(points, radii)
    if not chk["ok"]:
        bad = [k for k, leg in enumerate(chk["legs"]) if leg["slack"] < -1e-9]
        err = (
            f"fillets do not fit on legs {bad} (leg shorter than its tangent lengths, or a "
            f"180 deg reversal): the curve probed overlaps itself there"
        )
    arcs = [None] * n
    tan = [0.0] * n
    for k in range(1, n - 1):
        th, t, t1, _t2, cen, e1, u1 = corridor._corner_arc(
            points[k - 1], points[k], points[k + 1], radii[k - 1]
        )
        if math.isinf(t):
            return [], 0.0, f"180 deg reversal at point {k}"
        tan[k] = t
        if t1 is not None:
            arcs[k] = (th, cen, e1, u1, radii[k - 1])
    out: list = []
    s = 0.0
    for k in range(n - 1):
        a, b = points[k], points[k + 1]
        u = corridor._unit(corridor._sub(b, a))
        p0 = corridor._add(a, corridor._mul(u, tan[k]))
        p1 = corridor._sub(b, corridor._mul(u, tan[k + 1]))
        seg = max(0.0, corridor._dist(a, b) - tan[k] - tan[k + 1])
        m = max(1, math.ceil(seg / step))
        for i in range(0 if not out else 1, m + 1):
            f = i / m
            near = None
            if k >= 1 and f * seg < NEAR_CORNER_M:
                near = k
            if (
                k + 1 <= n - 2
                and (1.0 - f) * seg < NEAR_CORNER_M
                and (near is None or (1.0 - f) < f)
            ):
                near = k + 1
            pt = corridor._add(p0, corridor._mul(corridor._sub(p1, p0), f))
            out.append((pt, s + seg * f, k, near))
        s += seg
        if k + 1 < n - 1 and arcs[k + 1] is not None:
            th, cen, e1, u1, r = arcs[k + 1]
            arc = corridor._arc_samples(th, cen, e1, u1, r, step)
            cnt = len(arc) - 1
            for j in range(1, cnt + 1):
                out.append(
                    (arc[j], s + r * th * j / cnt, k if 2 * j <= cnt else k + 1, k + 1)
                )
            s += r * th
    return out, s, err


# ---------------------------------------------------------------------------
# The probe
# ---------------------------------------------------------------------------
class GridProbe:
    """One loaded grid, ready to probe paths whose tube radius + margin + search_m stays
    within `reach_m` (distances beyond it are reported as lower bounds)."""

    def __init__(self, grid: dict, reach_m: float):
        self.grid = grid
        res = float(grid["resolution"])
        # Voxels farther than cap_v from every occupied centre are skipped by the inflated
        # (blocked) map: a sample lies within 0.87 voxel of its voxel's centre.
        self.cap_v = reach_m / res + 0.5
        try:
            self.pl = corridor._Planner(
                grid, 0.0, 0.0, (self.cap_v + 0.87) * res, 60_000
            )
        except corridor.CorridorError as exc:
            raise GridProbeError(str(exc)) from exc
        self.pl.inflate()
        kc = math.ceil(self.cap_v) + 1
        self.offsets = sorted(
            (math.sqrt(dx * dx + dy * dy + dz * dz), dx, dy, dz)
            for dz in range(-kc, kc + 1)
            for dy in range(-kc, kc + 1)
            for dx in range(-kc, kc + 1)
            if dx * dx + dy * dy + dz * dz <= kc * kc
        )

    def distance_v(self, u) -> float | None:
        """Distance (voxels) from padded-grid point u to the nearest occupied voxel centre,
        capped at cap_v; None outside the grid box."""
        pl = self.pl
        if not pl.in_region(u):
            return None
        if pl.free[pl.vidx(u)]:
            return self.cap_v
        best, _ = corridor._clearance(pl, [u], self.offsets, self.cap_v)
        return best

    def probe(
        self,
        path: dict,
        *,
        margin: float,
        step: float,
        xf=None,
        ignore_ends: float | tuple[float, float] = 0.0,
        limit: int = 50,
    ) -> dict:
        skip0, skip1 = (
            ignore_ends
            if isinstance(ignore_ends, tuple)
            else (ignore_ends, ignore_ends)
        )
        res = self.pl.res
        radius = path["diameter"] / 2.0
        margin = path.get("margin", margin)
        pts = path["points"]
        grid_pts = [am.xf_point(xf, q) for q in pts] if xf else pts
        samples, length, err = sample_path(grid_pts, path["radii"], step)
        out = {
            "name": path["name"],
            "diameter_mm": _mm(path["diameter"]),
            "margin_mm": _mm(margin),
            "path_length_mm": round(length * 1000.0, 1),
        }
        if err:
            out["error"] = err
        if not samples:
            out.update(
                clear=False,
                min_clearance_mm=None,
                samples_checked=0,
                hits_count=0,
                hits=[],
                outside_grid=[],
            )
            return out
        inv = am.xf_inv(xf) if xf else None
        runs, outside = [], []
        cur = None  # the open run: dict, or ("out", dict)
        best = (math.inf, None)
        checked = 0
        for pt, s, leg, near in samples:
            if s < skip0 or s > length - skip1:
                cur = None
                continue
            d = self.distance_v(self.pl.to_u(pt))
            if d is None:
                if not (isinstance(cur, dict) and cur.get("_out")):
                    cur = {
                        "_out": True,
                        "from_mm": s,
                        "to_mm": s,
                        "leg": leg,
                        "point": pt,
                    }
                    outside.append(cur)
                cur["to_mm"] = s
                continue
            checked += 1
            c = (d - 0.5) * res - radius
            if c < best[0]:
                best = (c, (s, leg, near, pt, d >= self.cap_v))
            if c >= margin - 1e-12:
                cur = None
                continue
            if not (isinstance(cur, dict) and not cur.get("_out")):
                cur = {"from_mm": s, "to_mm": s, "worst": math.inf}
                runs.append(cur)
            cur["to_mm"] = s
            if c < cur["worst"]:
                cur.update(worst=c, at=s, leg=leg, near=near, point=pt)
        hits = [
            {
                "kind": "clash" if r["worst"] < 0 else "margin",
                "leg": r["leg"],
                "at_mm_along_path": round(r["at"] * 1000.0, 1),
                "from_mm": round(r["from_mm"] * 1000.0, 1),
                "to_mm": round(r["to_mm"] * 1000.0, 1),
                "clearance_mm": round(r["worst"] * 1000.0, 2),
                "point_mm": [round(v * 1000.0, 2) for v in r["point"]],
            }
            | ({"near_corner": r["near"]} if r["near"] is not None else {})
            | ({"point_path_mm": _pt_mm(am.xf_point(inv, r["point"]))} if inv else {})
            for r in sorted(runs, key=lambda r: r["worst"])
        ]
        out_runs = [
            {
                "leg": o["leg"],
                "from_mm": round(o["from_mm"] * 1000.0, 1),
                "to_mm": round(o["to_mm"] * 1000.0, 1),
                "point_mm": _pt_mm(o["point"]),
            }
            for o in outside
        ]
        out["clear"] = bool(checked and not err and not hits and not out_runs)
        out["samples_checked"] = checked
        if best[1] is not None:
            s, leg, near, pt, capped = best[1]
            out["min_clearance_mm"] = round(best[0] * 1000.0, 2)
            if capped:
                out["min_clearance_at_least"] = True
            else:
                out["min_clearance_at"] = {
                    "at_mm_along_path": round(s * 1000.0, 1),
                    "leg": leg,
                    "point_mm": _pt_mm(pt),
                }
                if near is not None:
                    out["min_clearance_at"]["near_corner"] = near
        else:
            out["min_clearance_mm"] = None
        out["hits_count"] = len(hits)
        out["hits"] = hits[:limit]
        if len(hits) > limit:
            out["hits_truncated"] = True
        out["outside_grid"] = out_runs[:limit]
        if not checked:
            out.setdefault(
                "error", "no sample checked (ignore_ends_mm covers the whole path)"
            )
        return out


def _mm(v: float) -> float:
    return round(v * 1000.0, 3)


def _pt_mm(p) -> list[float]:
    return [round(v * 1000.0, 2) for v in p]


def probe_grid(
    grid,
    *,
    points=None,
    paths=None,
    paths_file=None,
    names=None,
    diameter: float = 0.0,
    bend_radius: float = 0.0,
    bend_radii=None,
    margin: float = 0.0,
    step_mm: float = 0.5,
    frame_transform=None,
    ignore_ends_mm: float = 0.0,
    limit: int = 50,
    search_mm: float = 10.0,
) -> dict:
    """Probe candidate bundle paths against a saved occupancy grid (no SOLIDWORKS call).

    grid: the occupancy_grid payload (dict) or the JSON file written with its out_path.
    points / paths / paths_file / names / diameter / bend_radius / bend_radii: the shapes
    check_path_clearance accepts (meters; see collect_paths). A path may carry its own margin.
    margin (m): a sample closer than this to an occupied voxel is a hit (0: clashes only).
    step_mm: sampling step along the filleted curve. search_mm: clearances above
    margin + search_mm are reported as lower bounds (min_clearance_at_least).
    frame_transform: the paths' points are in a sub-frame; this maps them into the grid's
    frame (13-number SOLIDWORKS transform or 4x4, see as_xf13). None when the grid was taken
    in the paths' own frame (occupancy_grid frame_component = the route's sub-assembly).
    ignore_ends_mm: samples within this distance (along the curve) of a FREE path end are
    skipped: free ends touch their connectors by design. An end shared with another path of
    the same input (within 1 mm, names filter not applied) is a junction and is checked.
    limit: caps each path's hits and outside_grid lists (hits_count is the full count).

    Returns {grid {frame, dims, resolution_mm, origin_mm}, paths [{name, clear,
    min_clearance_mm (surface-to-occupied: distance - tube radius; None when nothing was
    checked), min_clearance_at, path_length_mm (filleted curve), samples_checked, hits
    [{kind clash|margin, leg, at_mm_along_path (worst sample), from_mm, to_mm, near_corner?,
    clearance_mm (worst), point_mm (grid frame), point_path_mm? (path frame)}] worst first,
    hits_count, hits_truncated?, outside_grid [{leg, from_mm, to_mm, point_mm}], error?}],
    summary {paths, clear_count, worst {name, min_clearance_mm} | None, hits_total,
    outside_grid_paths}, warnings}. clear = checked, no hits, no outside_grid run, no error.

    Accuracy is about one voxel (see the module docstring): confirm final routes with
    check_path_clearance in the live assembly."""
    if step_mm <= 0:
        raise GridProbeError("step_mm must be > 0")
    if limit < 1:
        raise GridProbeError("limit must be >= 1")
    g, gkey, ghit = _load_grid_keyed(grid)
    plist = collect_paths(
        points=points,
        paths=paths,
        paths_file=paths_file,
        names=names,
        diameter=diameter,
        bend_radius=bend_radius,
        bend_radii=bend_radii,
    )
    xf = as_xf13(frame_transform) if frame_transform not in (None, "", []) else None
    every = (
        collect_paths(
            points=points,
            paths=paths,
            paths_file=paths_file,
            names=None,
            diameter=diameter,
            bend_radius=bend_radius,
            bend_radii=bend_radii,
        )
        if names
        else plist
    )
    ends = [
        (i, k, p["points"][0 if k == 0 else -1])
        for i, p in enumerate(every)
        for k in (0, 1)
    ]

    def _free(path: dict, k: int) -> bool:
        q = path["points"][0 if k == 0 else -1]
        return not any(
            (
                every[i] is not path
                if every is plist
                else every[i]["name"] != path["name"]
            )
            and math.dist(q, e) <= 0.001
            for i, _, e in ends
        )

    def _skip(path: dict) -> tuple[float, float]:
        s = ignore_ends_mm / 1000.0
        return (s if _free(path, 0) else 0.0, s if _free(path, 1) else 0.0)

    reach = max(p["diameter"] / 2.0 + max(p.get("margin", margin), 0.0) for p in plist)
    reach_m = reach + max(search_mm, 0.0) / 1000.0
    pkey = (gkey, reach_m) if gkey is not None else None
    probe = _PROBE_CACHE.get(pkey) if pkey is not None else None
    if probe is None:
        probe = GridProbe(g, reach_m)
        if pkey is not None:
            _cache_put(_PROBE_CACHE, pkey, probe, PROBE_CACHE_SIZE)
    else:
        _PROBE_CACHE.move_to_end(pkey)
    warnings = []
    if g.get("truncated"):
        warnings.append(
            "grid truncated (time budget): components in not_processed show as free"
        )
    if g.get("skipped_lightweight"):
        warnings.append(
            "grid skipped lightweight components: their space shows as free"
        )
    if g.get("hidden_skipped"):
        warnings.append(am.hidden_skipped_warning(g["hidden_skipped"]))
    results = [
        probe.probe(
            p,
            margin=margin,
            step=step_mm / 1000.0,
            xf=xf,
            ignore_ends=_skip(p),
            limit=limit,
        )
        for p in plist
    ]
    scored = [r for r in results if r.get("min_clearance_mm") is not None]
    worst = min(scored, key=lambda r: r["min_clearance_mm"]) if scored else None
    res = float(g["resolution"])
    out = {
        "grid": {
            "frame": g.get("frame", "world"),
            "dims": [int(v) for v in g["dims"]],
            "resolution_mm": res * 1000.0,
            "origin_mm": _pt_mm([float(v) for v in g["origin"]]),
        },
        "paths": results,
        "summary": {
            "paths": len(results),
            "clear_count": sum(1 for r in results if r["clear"]),
            "worst": {
                "name": worst["name"],
                "min_clearance_mm": worst["min_clearance_mm"],
            }
            if worst
            else None,
            "hits_total": sum(r["hits_count"] for r in results),
            "outside_grid_paths": sum(1 for r in results if r["outside_grid"]),
        },
        "warnings": warnings,
    }
    if gkey is not None:
        out["grid_cache"] = "hit" if ghit else "read"
    if xf:
        out["frame_transform"] = xf
    return out
