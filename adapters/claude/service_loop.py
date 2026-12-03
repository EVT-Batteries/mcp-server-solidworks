"""Service loop / target length for a filleted 3D polyline (pure math, no SolidWorks, no HTTP).

Variants of one harness need equal bundle lengths: a route that is too short gets a loop on one
of its legs, sized so the route reaches a target length. The solver inserts the loop's corner
points into the polyline and gives every corner its radius; create_3d_path draws the result once.

Lengths are computed by `drawn_length`, the twin of the execution server's DrawFilletedPolyline
(SolidWorksService.Path3D.cs): every corner whose deflection is at least 1e-6 rad and whose radius
is > 0 gets one tangent arc; where two corners share a leg too short for both tangent lengths
(1e-9 m slack), both are scaled down together. Keep the two in step.

Loop styles (the leg runs along d from points[after_point]; s = the component of turn_toward
across the leg; h = d x s, so a positive step goes "up" for d = +x, s = +y):
- 'circle' (default): a square of side 2R, corners rounded with 0.95 R (so the loop is nearly a
  circle), crossing over its own incoming leg `step` higher. Corners C1 (on the leg, station_m
  from the leg start), C2 = C1 + 2R s, C3 = C2 - 2R d + step h, C4 = C1 - 2R d + step h; the route
  then runs on along d at height step over C1, to E = C1 + R d + step h, and back down onto the
  leg at F = C1 + 3R d. All four loop corners are 90 deg; E and F are a shallow jog. The incoming
  and outgoing legs run parallel `step` apart near C1, and no two non-adjacent legs come closer.
  R is solved by bisection on drawn_length (no draw per step); the length grows about 6.4 mm per
  mm of R (8 R of legs less four fillets), more while step is large against R.
- 'u': a U detour of depth D toward s, width w = max(2 r, step), four 90 deg corners of radius
  r = min_radius_m. Added length 2 D - 4 r (2 - pi / 2), so D in closed form (D >= 2 r).
"""

import math

CIRCLE_CORNER_RATIO = 0.95  # loop corner radius / R
_STRAIGHT_RAD = (
    1e-6  # deflection below which the execution server leaves a corner sharp
)
_LEG_SLACK = (
    1e-9  # the execution server's slack when fitting tangent lengths into a leg
)
_DIST_TOL = 1e-9

_AXES = {
    "+x": (1.0, 0.0, 0.0),
    "-x": (-1.0, 0.0, 0.0),
    "x": (1.0, 0.0, 0.0),
    "+y": (0.0, 1.0, 0.0),
    "-y": (0.0, -1.0, 0.0),
    "y": (0.0, 1.0, 0.0),
    "+z": (0.0, 0.0, 1.0),
    "-z": (0.0, 0.0, -1.0),
    "z": (0.0, 0.0, 1.0),
}


class ServiceLoopError(ValueError):
    """The loop cannot be built as asked (the message says why and what would work)."""


# ---------------------------------------------------------------------------
# Vectors (tuples / lists of 3 floats)
# ---------------------------------------------------------------------------
def _sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _add(a, b):
    return [a[0] + b[0], a[1] + b[1], a[2] + b[2]]


def _mul(a, s):
    return [a[0] * s, a[1] * s, a[2] * s]


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]


def _norm(a):
    return math.sqrt(_dot(a, a))


def _dist(a, b):
    return _norm(_sub(a, b))


def _unit(a):
    n = _norm(a)
    return a if n < 1e-15 else _mul(a, 1.0 / n)


# ---------------------------------------------------------------------------
# Fillet length: twin of DrawFilletedPolyline (C#)
# ---------------------------------------------------------------------------
def drawn_length(points, radii) -> float:
    """Length of the filleted polyline exactly as create_3d_path draws it (meters in, meters out).
    radii: one per interior corner (len(points) - 2)."""
    return _fillet(points, radii)[0]


def _fillet(points, radii):
    """(length, [corner indices whose radius the leg fit scaled down])."""
    n = len(points)
    t = [0.0] * n
    half = [0.0] * n
    for i in range(1, n - 1):
        r = radii[i - 1]
        if r <= 0:
            continue
        u = _unit(_sub(points[i - 1], points[i]))
        v = _unit(_sub(points[i + 1], points[i]))
        theta = math.acos(max(-1.0, min(1.0, _dot(u, v))))  # angle between the legs
        if math.pi - theta < _STRAIGHT_RAD:
            continue  # straight through
        half[i] = theta / 2.0
        t[i] = r / math.tan(half[i])
    scale = [1.0] * n
    for k in range(n - 1):
        leg = _dist(points[k], points[k + 1]) + _LEG_SLACK
        need = (t[k] if k > 0 else 0.0) + (t[k + 1] if k + 1 < n - 1 else 0.0)
        if need > leg:
            s = leg / need
            if k > 0:
                scale[k] = min(scale[k], s)
            if k + 1 < n - 1:
                scale[k + 1] = min(scale[k + 1], s)
    length = 0.0
    scaled = []
    for i in range(1, n - 1):
        if t[i] <= 0:
            continue
        ti = t[i] * scale[i]
        r = ti * math.tan(half[i])
        if scale[i] < 1.0:
            scaled.append(i)
        length += (
            r * (math.pi - 2.0 * half[i]) - 2.0 * ti
        )  # arc replaces two tangent stubs
    for k in range(n - 1):
        length += _dist(points[k], points[k + 1])
    return length, scaled


def _tangents(points, radii):
    """Tangent length per point (0 at the ends, at straight-through and radius-0 corners)."""
    n = len(points)
    t = [0.0] * n
    for i in range(1, n - 1):
        r = radii[i - 1]
        if r <= 0:
            continue
        u = _unit(_sub(points[i - 1], points[i]))
        v = _unit(_sub(points[i + 1], points[i]))
        theta = math.acos(max(-1.0, min(1.0, _dot(u, v))))
        if math.pi - theta < _STRAIGHT_RAD:
            continue
        t[i] = r / math.tan(theta / 2.0)
    return t


def _legs_fit(points, radii, legs) -> int | None:
    """First leg index of `legs` whose two tangent lengths do not fit (None: all fit)."""
    t = _tangents(points, radii)
    n = len(points)
    for k in legs:
        need = (t[k] if k > 0 else 0.0) + (t[k + 1] if k + 1 < n - 1 else 0.0)
        if need > _dist(points[k], points[k + 1]) + _LEG_SLACK:
            return k
    return None


# ---------------------------------------------------------------------------
# Segment distance
# ---------------------------------------------------------------------------
def segment_distance(p1, q1, p2, q2) -> float:
    """Shortest distance between the segments p1-q1 and p2-q2 (Ericson, closest points)."""
    d1, d2, r = _sub(q1, p1), _sub(q2, p2), _sub(p1, p2)
    a, e, f = _dot(d1, d1), _dot(d2, d2), _dot(d2, r)
    eps = 1e-30
    if a <= eps and e <= eps:
        return _dist(p1, p2)
    if a <= eps:
        s, t = 0.0, min(1.0, max(0.0, f / e))
    else:
        c = _dot(d1, r)
        if e <= eps:
            t, s = 0.0, min(1.0, max(0.0, -c / a))
        else:
            b = _dot(d1, d2)
            denom = a * e - b * b
            s = min(1.0, max(0.0, (b * f - c * e) / denom)) if denom > eps else 0.0
            t = (b * s + f) / e
            if t < 0.0:
                t, s = 0.0, min(1.0, max(0.0, -c / a))
            elif t > 1.0:
                t, s = 1.0, min(1.0, max(0.0, (b - c) / a))
    return _dist(_add(p1, _mul(d1, s)), _add(p2, _mul(d2, t)))


def min_leg_distance(points, legs) -> tuple:
    """(distance, (i, j)): the closest pair of non-adjacent legs (|i - j| >= 2) with at least one
    of them in `legs`; (inf, None) when there is no such pair."""
    best, pair = math.inf, None
    n_legs = len(points) - 1
    chosen = set(legs)
    for i in range(n_legs):
        for j in range(i + 2, n_legs):
            if i not in chosen and j not in chosen:
                continue
            d = segment_distance(points[i], points[i + 1], points[j], points[j + 1])
            if d < best:
                best, pair = d, (i, j)
    return best, pair


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
def corner_radii(n_points: int, bend_radius: float, bend_radii) -> list:
    """One radius per interior corner, as create_3d_path reads bend_radius / bend_radii."""
    n_corners = max(0, n_points - 2)
    if bend_radii:
        rr = [float(r) for r in bend_radii]
        if len(rr) != n_corners:
            raise ServiceLoopError(
                f"bend_radii needs one radius per corner: {n_corners} for {n_points} points"
            )
        if any(r < 0 for r in rr):
            raise ServiceLoopError("bend_radii values must be >= 0")
        return rr
    return [float(bend_radius)] * n_corners


def _direction(value, name: str):
    if isinstance(value, str):
        key = value.strip().lower()
        if key in _AXES:
            return list(_AXES[key])
        raise ServiceLoopError(
            f"{name}: '{value}' is not a direction ([x,y,z] or '+x'..'-z')"
        )
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ServiceLoopError(f"{name} must be [x,y,z] or '+x'..'-z'")
    return [float(v) for v in value]


def _number(spec: dict, key: str, default=None, *, required=False):
    v = spec.get(key, default)
    if v is None:
        if required:
            raise ServiceLoopError(f"service_loop.{key} is required")
        return None
    try:
        return float(v)
    except (TypeError, ValueError) as exc:
        raise ServiceLoopError(f"service_loop.{key} must be a number") from exc


# ---------------------------------------------------------------------------
# Loop geometry
# ---------------------------------------------------------------------------
def _circle_points(c1, d, s, h, R, step):
    """C1..C4, E, F of a circle loop of half side R (see the module doc)."""
    c2 = _add(c1, _mul(s, 2.0 * R))
    up = _mul(h, step)
    c3 = _add(_add(c2, _mul(d, -2.0 * R)), up)
    c4 = _add(_add(c1, _mul(d, -2.0 * R)), up)
    e = _add(_add(c1, _mul(d, R)), up)
    f = _add(c1, _mul(d, 3.0 * R))
    return [c1, c2, c3, c4, e, f]


def _u_points(c1, d, s, depth, width):
    c2 = _add(c1, _mul(s, depth))
    c3 = _add(c2, _mul(d, width))
    c4 = _add(c1, _mul(d, width))
    return [c1, c2, c3, c4]


def plan_service_loop(
    points, radii, spec: dict, default_min_radius: float = 0.0
) -> dict:
    """Insert a service loop into the polyline `points` (radii: one per corner) so that its drawn
    length reaches spec['target_length_m'].

    spec: {after_point (leg index: the loop goes on the leg points[k] -> points[k+1]),
    station_m (from points[k] along the leg to the loop's first corner), turn_toward ([x,y,z] or
    '+x'..'-z', its component across the leg is the side the loop goes to), step (m: circle: how
    far the crossing passes over the incoming leg, at least the bundle diameter; u: minimum gap
    between the two arms), target_length_m, min_radius_m (default: default_min_radius),
    style ('circle' | 'u'), max_size_m (optional: largest loop extent across the leg, circle 2 R,
    u depth D)}.
    Returns {points, bend_radii, length_m, base_length_m, extra_m, target_length_m, style,
    after_point, inserted (indices of the new points), size, min_leg_distance_m, closest_legs}.
    Raises ServiceLoopError when the loop cannot be built (too little or too much extra length,
    legs too short, clearance below step)."""
    if not isinstance(spec, dict):
        raise ServiceLoopError("service_loop must be a JSON object")
    pts = [[float(v) for v in p] for p in points]
    n = len(pts)
    if n < 2:
        raise ServiceLoopError("at least 2 points are needed")
    rr = [float(r) for r in radii]
    if len(rr) != n - 2:
        raise ServiceLoopError(f"{len(rr)} radii for {n - 2} corners")
    style = str(spec.get("style") or "circle").strip().lower()
    if style not in ("circle", "u"):
        raise ServiceLoopError("service_loop.style must be 'circle' or 'u'")
    if "after_point" not in spec:
        raise ServiceLoopError(
            "service_loop.after_point (the leg's start point index) is required"
        )
    try:
        k = int(spec["after_point"])
    except (TypeError, ValueError) as exc:
        raise ServiceLoopError("service_loop.after_point must be an integer") from exc
    if k < 0:
        k += n - 1
    if not 0 <= k < n - 1:
        raise ServiceLoopError(
            f"service_loop.after_point must name a leg start 0..{n - 2}"
        )
    station = _number(spec, "station_m", required=True)
    target = _number(spec, "target_length_m", required=True)
    step = _number(spec, "step", 0.0)
    min_r = _number(
        spec,
        "min_radius_m",
        default_min_radius if default_min_radius > 0 else None,
        required=True,
    )
    max_size = _number(spec, "max_size_m")
    if min_r <= 0:
        raise ServiceLoopError("service_loop.min_radius_m must be > 0")
    if step < 0:
        raise ServiceLoopError(
            "service_loop.step must be >= 0 (the side is set by turn_toward)"
        )
    if style == "circle" and step <= 0:
        raise ServiceLoopError(
            "service_loop.step must be > 0 for a circle loop: the crossing "
            "passes over the incoming leg step higher (at least the bundle "
            "diameter)"
        )
    if "turn_toward" not in spec:
        raise ServiceLoopError(
            "service_loop.turn_toward is required ([x,y,z] or '+x'..'-z')"
        )
    turn = _direction(spec["turn_toward"], "service_loop.turn_toward")

    a, b = pts[k], pts[k + 1]
    leg_len = _dist(a, b)
    d = _unit(_sub(b, a))
    across = _sub(turn, _mul(d, _dot(turn, d)))
    if _norm(across) < 1e-6 * max(1.0, _norm(turn)):
        raise ServiceLoopError(
            "service_loop.turn_toward is parallel to the leg: give a direction "
            "across it"
        )
    s = _unit(across)
    h = _cross(d, s)
    if not 0.0 < station < leg_len:
        raise ServiceLoopError(
            f"service_loop.station_m must lie inside leg {k} (0..{leg_len:.6f} m)"
        )
    c1 = _add(a, _mul(d, station))

    base = drawn_length(pts, rr)
    extra = target - base
    if extra <= 0:
        raise ServiceLoopError(
            f"target_length_m {target:.6f} m is not longer than the route "
            f"({base:.6f} m): no loop needed"
        )

    def build(loop_pts, loop_r):
        new_pts = pts[: k + 1] + loop_pts + pts[k + 1 :]
        new_r = rr[:k] + loop_r + rr[k:]
        return new_pts, new_r

    n_loop = 6 if style == "circle" else 4
    loop_legs = list(range(k, k + n_loop + 1))

    if style == "circle":
        ratio = CIRCLE_CORNER_RATIO

        def route(R):
            return build(_circle_points(c1, d, s, h, R, step), [ratio * R] * n_loop)

        r_lo = max(min_r / ratio, step / 2.0)
        r_hi = (leg_len - station) / 3.0
        if max_size is not None:
            r_hi = min(r_hi, max_size / 2.0)
        if r_hi < r_lo or _legs_fit(*route(r_lo), loop_legs) is not None:
            raise ServiceLoopError(
                f"no room for a circle loop of R >= {r_lo:.6f} m (min_radius_m / {ratio}, "
                f"step / 2) on leg {k} at station {station:.6f} m: it needs about "
                f"{0.95 * r_lo:.6f} m before and {3 * r_lo:.6f} m after the station plus the "
                f"neighbouring bends"
                + (
                    f", and max_size_m {max_size:.6f} m allows R <= {max_size / 2:.6f} m"
                    if max_size is not None
                    else ""
                )
            )
        # Largest R whose loop legs still hold their bends (fits is monotone in R).
        if _legs_fit(*route(r_hi), loop_legs) is not None:
            lo, hi = r_lo, r_hi
            for _ in range(200):
                mid = 0.5 * (lo + hi)
                if _legs_fit(*route(mid), loop_legs) is None:
                    lo = mid
                else:
                    hi = mid
                if hi - lo < 1e-12:
                    break
            r_hi = lo
        len_lo = drawn_length(*route(r_lo))
        len_hi = drawn_length(*route(r_hi))
        if target < len_lo - _DIST_TOL:
            raise ServiceLoopError(
                f"extra length {extra * 1000:.3f} mm is too small for a circle loop whose bends "
                f"keep min_radius_m {min_r:.6f} m: the smallest loop (R {r_lo:.6f} m) gives "
                f"{len_lo:.6f} m (+{(len_lo - base) * 1000:.3f} mm); use style 'u', a smaller "
                f"min_radius_m or a longer target"
            )
        if target > len_hi + _DIST_TOL:
            raise ServiceLoopError(
                f"extra length {extra * 1000:.3f} mm is too large: the largest circle loop that "
                f"fits on leg {k} after station {station:.6f} m"
                + (" and max_size_m" if max_size is not None else "")
                + f" (R {r_hi:.6f} m) gives {len_hi:.6f} m (+{(len_hi - base) * 1000:.3f} mm); "
                "move the station back, use a longer leg or add a second loop"
            )
        lo, hi = r_lo, r_hi
        for _ in range(200):
            mid = 0.5 * (lo + hi)
            if drawn_length(*route(mid)) < target:
                lo = mid
            else:
                hi = mid
            if hi - lo < 1e-14:
                break
        R = (
            hi
            if abs(drawn_length(*route(hi)) - target)
            <= abs(drawn_length(*route(lo)) - target)
            else lo
        )
        new_pts, new_r = route(R)
        size = {
            "loop_radius_m": R,
            "diameter_m": 2.0 * R,
            "corner_radius_m": ratio * R,
            "step_m": step,
        }
    else:
        r = min_r
        width = max(2.0 * r, step)
        saving = 4.0 * r * (2.0 - math.pi / 2.0)
        depth = (extra + saving) / 2.0
        min_extra = 2.0 * (2.0 * r) - saving
        if depth < 2.0 * r - 1e-12:
            raise ServiceLoopError(
                f"extra length {extra * 1000:.3f} mm is too small for a U loop whose bends keep "
                f"min_radius_m {r:.6f} m: it adds at least {min_extra * 1000:.3f} mm "
                f"(depth 2 r); use a smaller min_radius_m or a longer target"
            )
        if max_size is not None and depth > max_size + 1e-12:
            raise ServiceLoopError(
                f"extra length {extra * 1000:.3f} mm needs a U loop {depth:.6f} m deep, more than "
                f"max_size_m {max_size:.6f} m (it allows +{(2 * max_size - saving) * 1000:.3f} mm)"
            )
        if station + width > leg_len:
            raise ServiceLoopError(
                f"a U loop {width:.6f} m wide does not fit on leg {k} after "
                f"station {station:.6f} m"
            )
        new_pts, new_r = build(_u_points(c1, d, s, depth, width), [r] * n_loop)
        size = {
            "depth_m": depth,
            "width_m": width,
            "corner_radius_m": r,
            "step_m": step,
        }

    bad = _legs_fit(new_pts, new_r, loop_legs)
    if bad is not None:
        raise ServiceLoopError(
            f"leg {bad} of the looped route is too short for its two bends: move station_m "
            f"(the loop needs room on leg {k} before and after the station)"
        )
    length, scaled = _fillet(new_pts, new_r)
    if abs(length - target) > 1e-7:
        raise ServiceLoopError(
            f"the solver reached {length:.9f} m, not {target:.9f} m "
            f"(scaled corners {scaled})"
        )
    gap, pair = min_leg_distance(new_pts, loop_legs)
    if step > 0 and gap < step - _DIST_TOL:
        raise ServiceLoopError(
            f"legs {pair[0]} and {pair[1]} of the looped route come {gap * 1000:.3f} mm close, "
            f"less than step {step * 1000:.3f} mm: move station_m away from the neighbouring "
            f"bends or turn the loop to the other side"
        )
    return {
        "style": style,
        "after_point": k,
        "points": new_pts,
        "bend_radii": new_r,
        "length_m": length,
        "base_length_m": base,
        "extra_m": length - base,
        "target_length_m": target,
        "inserted": list(range(k + 1, k + 1 + n_loop)),
        "size": size,
        "min_leg_distance_m": gap if pair is not None else None,
        "closest_legs": list(pair) if pair is not None else None,
    }
