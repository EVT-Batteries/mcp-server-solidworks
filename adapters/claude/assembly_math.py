"""Pure helpers for the adapter-side composite tools (no SolidWorks, no HTTP).

Transforms are SOLIDWORKS' 13-number component transforms: a 3x3 rotation (row-major) +
translation (m) + scale, applied to row vectors: world = p . R + t.
"""

import heapq
import itertools
import json
import math
import os

IDENTITY = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]


# ---------------------------------------------------------------------------
# Vectors and transforms
# ---------------------------------------------------------------------------
def dot(a, b) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def sub(a, b) -> list:
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def add(a, b) -> list:
    return [a[0] + b[0], a[1] + b[1], a[2] + b[2]]


def scale(a, s: float) -> list:
    return [a[0] * s, a[1] * s, a[2] * s]


def norm(a) -> float:
    return math.sqrt(dot(a, a))


def unit(a) -> list:
    n = norm(a)
    return [a[0] / n, a[1] / n, a[2] / n] if n > 0 else [0.0, 0.0, 0.0]


def xf_point(t, p) -> list:
    return [
        p[0] * t[i] + p[1] * t[3 + i] + p[2] * t[6 + i] + t[9 + i] for i in range(3)
    ]


def xf_dir(t, d) -> list:
    return [d[0] * t[i] + d[1] * t[3 + i] + d[2] * t[6 + i] for i in range(3)]


def xf_mul(a, b) -> list:
    """The transform applying a, then b (row vectors: p . A . B)."""
    r = [
        sum(a[3 * i + k] * b[3 * k + j] for k in range(3))
        for i in range(3)
        for j in range(3)
    ]
    return r + xf_point(b, a[9:12]) + [1.0]


def xf_inv(t) -> list:
    rt = [t[0], t[3], t[6], t[1], t[4], t[7], t[2], t[5], t[8]]
    tr = [-sum(t[9 + k] * rt[3 * k + i] for k in range(3)) for i in range(3)]
    return rt + tr + [1.0]


def parse_numbers(text: str, name: str) -> list | None:
    """A JSON array of numbers, or None for an empty string."""
    if not text or not text.strip():
        return None
    try:
        v = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name}: not JSON ({exc})") from exc
    if not isinstance(v, list) or not all(isinstance(x, (int, float)) for x in v):
        raise ValueError(f"{name}: expected a JSON array of numbers")
    return [float(x) for x in v]


def target_world(
    current, world_transform: list | None, world_offset: list | None
) -> list:
    """The requested world transform: 13 numbers as given, 3 numbers = translation with the
    current rotation, world_offset = current moved by that vector (m)."""
    if world_transform is not None:
        if len(world_transform) == 13:
            target = list(world_transform)
        elif len(world_transform) == 3:
            target = list(current[:9]) + list(world_transform) + [1.0]
        else:
            raise ValueError(
                "world_transform: 13 numbers (rotation + translation + scale) or 3 (translation)"
            )
    else:
        target = list(current)
    if world_offset is not None:
        if len(world_offset) != 3:
            raise ValueError("world_offset: 3 numbers (m)")
        target = target[:9] + add(target[9:12], world_offset) + [1.0]
    return target


def max_dev_mm(a, b) -> float:
    """Largest difference between two transforms: translation in mm, rotation entries x 1000."""
    return round(max(abs(a[i] - b[i]) for i in range(12)) * 1000.0, 4)


# ---------------------------------------------------------------------------
# Faces (analyze_assembly faces payload)
# ---------------------------------------------------------------------------
def face_kind(f: dict) -> str:
    if f.get("planar"):
        return "plane"
    return f.get("kind") or "other"


def faces_to_world(faces: list, t) -> list:
    """Copies of the faces with point / origin / normal / axis mapped by t."""
    out = []
    for f in faces:
        g = dict(f)
        for k in ("point", "origin"):
            if isinstance(f.get(k), list):
                g[k] = [round(v, 7) for v in xf_point(t, f[k])]
        for k in ("normal", "axis"):
            if isinstance(f.get(k), list):
                g[k] = [round(v, 7) for v in unit(xf_dir(t, f[k]))]
        out.append(g)
    return out


def filter_faces(
    faces: list,
    kind: str = "",
    near=None,
    within: float = 0.0,
    axis=None,
    axis_tol_deg: float = 2.0,
    radius_min: float = 0.0,
    radius_max: float = 0.0,
) -> list:
    """Faces matching every given filter (all in one frame, m). axis: a cylinder's axis parallel
    either way, a plane's normal pointing along it. near: within `within` of the face's point;
    adds distance_mm (and axis_distance_mm for cylinders, plane_distance_mm for planes), sorted
    nearest first."""
    cos_tol = math.cos(math.radians(axis_tol_deg))
    a = unit(axis) if axis else None
    out = []
    for f in faces:
        k = face_kind(f)
        if kind and k != kind:
            continue
        r = f.get("radius")
        if (radius_min or radius_max) and (
            r is None or r < radius_min or (radius_max and r > radius_max)
        ):
            continue
        if a is not None:
            if k == "plane" and isinstance(f.get("normal"), list):
                if dot(unit(f["normal"]), a) < cos_tol:
                    continue
            elif k == "cylinder" and isinstance(f.get("axis"), list):
                if abs(dot(unit(f["axis"]), a)) < cos_tol:
                    continue
            else:
                continue
        g = dict(f)
        if near is not None:
            p = f.get("point") or f.get("origin")
            if not isinstance(p, list):
                continue
            d = norm(sub(p, near))
            if within and d > within:
                continue
            g["distance_mm"] = round(d * 1000.0, 3)
            if (
                k == "cylinder"
                and isinstance(f.get("axis"), list)
                and isinstance(f.get("origin"), list)
            ):
                g["axis_distance_mm"] = round(
                    line_distance(near, f["origin"], f["axis"]) * 1000.0, 3
                )
            if (
                k == "plane"
                and isinstance(f.get("normal"), list)
                and isinstance(f.get("point"), list)
            ):
                g["plane_distance_mm"] = round(
                    dot(sub(near, f["point"]), unit(f["normal"])) * 1000.0, 3
                )
        out.append(g)
    if near is not None:
        out.sort(key=lambda g: g["distance_mm"])
    return out


def line_distance(p, origin, direction) -> float:
    """Distance from p to the infinite line through origin along direction."""
    v = sub(p, origin)
    d = unit(direction)
    return norm(sub(v, scale(d, dot(v, d))))


def hole_centre(lug_faces: list, parallel_tol_deg: float = 3.0) -> list | None:
    """A point on the axis of a ring part's hole (the cylinder perpendicular to its largest flat
    face that lies nearest that face's mid point), or None."""
    cos_tol = math.cos(math.radians(parallel_tol_deg))
    planes = [
        f
        for f in lug_faces
        if f.get("planar")
        and isinstance(f.get("normal"), list)
        and isinstance(f.get("point"), list)
    ]
    if not planes:
        return None
    ring = max(planes, key=lambda f: f.get("area") or 0)
    n = unit(ring["normal"])
    holes = [
        f
        for f in lug_faces
        if f.get("kind") == "cylinder"
        and isinstance(f.get("axis"), list)
        and isinstance(f.get("origin"), list)
        and abs(dot(unit(f["axis"]), n)) >= cos_tol
    ]
    if not holes:
        return None
    h = min(holes, key=lambda f: line_distance(ring["point"], f["origin"], f["axis"]))
    return list(h["origin"])


def seat_on_stud(
    lug_faces: list,
    stud_faces: list,
    stud_component: str,
    face_faces: list,
    face_component: str,
    stud_radius_min: float = 0.0,
    stud_radius_max: float = 0.0,
    face_index: int = -1,
    gap: float = 0.0,
    search: float = 0.015,
    parallel_tol_deg: float = 3.0,
    face_reach: float = 0.04,
) -> dict:
    """Where a ring terminal (lug) has to move to sit on a stud: its hole coaxial with the stud and
    its contact face on the terminal face. All faces in WORLD coordinates (m). Rotation is kept:
    the hole axis must already be parallel to the stud (within parallel_tol_deg). Terminal face
    candidates: planes perpendicular to the stud, facing the lug, whose mid point lies within
    face_reach of the stud axis; the one nearest the lug's contact face (within search) is used.
    Returns {delta (m), stud, hole, face, contact_face, other_faces, ...} or raises ValueError."""
    cos_tol = math.cos(math.radians(parallel_tol_deg))
    planes = [
        f for f in lug_faces if f.get("planar") and isinstance(f.get("normal"), list)
    ]
    if not planes:
        raise ValueError("the component has no planar face (not a ring terminal?)")
    ring_n = unit(max(planes, key=lambda f: f.get("area") or 0)["normal"])
    holes = [
        f
        for f in lug_faces
        if f.get("kind") == "cylinder"
        and isinstance(f.get("axis"), list)
        and abs(dot(unit(f["axis"]), ring_n)) >= cos_tol
    ]
    if not holes:
        raise ValueError(
            "no cylindrical face perpendicular to the component's largest flat face (its hole)"
        )
    best = None
    for s in stud_faces:
        if s.get("kind") != "cylinder" or not isinstance(s.get("axis"), list):
            continue
        r = s.get("radius") or 0
        if stud_radius_min and r < stud_radius_min:
            continue
        if stud_radius_max and r > stud_radius_max:
            continue
        sa = unit(s["axis"])
        if abs(dot(sa, ring_n)) < cos_tol:
            continue
        for h in holes:
            hr = h.get("radius") or 0
            if hr < r or hr > 2.0 * r:
                continue
            d = line_distance(h["origin"], s["origin"], sa)
            if d > search:
                continue
            key = (round(d, 4), hr - r)
            if best is None or key < best[0]:
                best = (key, s, h)
    if best is None:
        raise ValueError(
            f"no stud (cylinder parallel to the hole, radius below the hole's, axis within {search * 1000:.1f} mm) "
            f"on {stud_component}; set stud_radius_min / max or search"
        )
    _, stud, hole = best
    a = unit(stud["axis"])
    # Terminal faces: planes perpendicular to the stud, facing the lug, near the stud axis. Each
    # is paired with the lug face looking back at it (normal opposite), the one furthest toward it.
    ring = [f for f in planes if abs(dot(unit(f["normal"]), a)) >= cos_tol]
    h_mid = sum(dot(f["point"], a) for f in ring) / len(ring)
    cands = []
    for f in face_faces:
        if (
            not f.get("planar")
            or not isinstance(f.get("normal"), list)
            or not isinstance(f.get("point"), list)
        ):
            continue
        n = unit(f["normal"])
        if abs(dot(n, a)) < cos_tol:
            continue
        if dot(n, a) * (h_mid - dot(f["point"], a)) <= 0:
            continue  # faces away from the lug
        axis_d = line_distance(f["point"], stud["origin"], a)
        if face_index < 0 and axis_d > face_reach:
            continue  # another terminal's face (its point = mid of the face)
        back = [g for g in ring if dot(unit(g["normal"]), n) <= -cos_tol]
        if not back:
            continue
        contact_f = min(back, key=lambda g: dot(g["point"], n))
        move = dot(f["point"], n) - dot(contact_f["point"], n)
        cands.append(
            {"f": f, "n": n, "contact": contact_f, "move": move, "axis_d": axis_d}
        )
    if not cands:
        raise ValueError(
            f"no planar face of {face_component} perpendicular to the stud and facing the component"
        )
    listed = [
        {
            "i": c["f"].get("i"),
            "side": "+axis" if dot(c["n"], a) > 0 else "-axis",
            "move_mm": round(c["move"] * 1000.0, 3),
            "area_mm2": round((c["f"].get("area") or 0) * 1e6, 2),
            "axis_distance_mm": round(c["axis_d"] * 1000.0, 3),
        }
        for c in cands
    ]
    if face_index >= 0:
        chosen = next((c for c in cands if c["f"].get("i") == face_index), None)
        if chosen is None:
            raise ValueError(
                f"face {face_index} of {face_component} is not a candidate terminal face; candidates: {listed}"
            )
    else:
        near_ones = [c for c in cands if abs(c["move"]) <= search]
        if not near_ones:
            raise ValueError(
                f"no terminal face within {search * 1000:.1f} mm of the component's contact face; candidates: {listed}"
            )
        chosen = min(near_ones, key=lambda c: (round(abs(c["move"]), 5), c["axis_d"]))
    n = chosen["n"]
    v = sub(stud["origin"], hole["origin"])
    v_perp = sub(v, scale(a, dot(v, a)))
    delta = add(v_perp, scale(n, chosen["move"] + gap))
    return {
        "delta": [round(x, 7) for x in delta],
        "delta_mm": [round(x * 1000.0, 3) for x in delta],
        "move_mm": round(norm(delta) * 1000.0, 3),
        "stud": {
            "component": stud_component,
            "i": stud.get("i"),
            "radius_mm": round(stud["radius"] * 1000.0, 3),
            "axis": [round(x, 6) for x in a],
            "axis_point_mm": [round(x * 1000.0, 3) for x in stud["origin"]],
        },
        "hole": {
            "i": hole.get("i"),
            "radius_mm": round(hole["radius"] * 1000.0, 3),
            "axis_offset_mm": round(norm(v_perp) * 1000.0, 3),
        },
        "face": {
            "component": face_component,
            "i": chosen["f"].get("i"),
            "move_mm": round(chosen["move"] * 1000.0, 3),
            "area_mm2": round((chosen["f"].get("area") or 0) * 1e6, 2),
            "axis_distance_mm": round(chosen["axis_d"] * 1000.0, 3),
            "normal": [round(x, 6) for x in n],
        },
        "contact_face": {
            "i": chosen["contact"].get("i"),
            "area_mm2": round((chosen["contact"].get("area") or 0) * 1e6, 2),
        },
        "gap_mm": round(gap * 1000.0, 3),
        "other_faces": sorted(
            [c for c in listed if c["i"] != chosen["f"].get("i")],
            key=lambda c: abs(c["move_mm"]),
        )[:8],
    }


# ---------------------------------------------------------------------------
# Route plans (route_follow)
# ---------------------------------------------------------------------------
def load_json_arg(text: str, name: str):
    """A JSON value given inline or as a path to a .json file."""
    s = (text or "").strip()
    if not s:
        return None
    if s[0] in "[{":
        return json.loads(s)
    if not os.path.isfile(s):
        raise ValueError(f"{name}: neither JSON nor an existing file: {s}")
    with open(s, encoding="utf-8") as fh:
        return json.load(fh)


def split_plan_ref(text: str) -> tuple[str, str | None]:
    """'<file>.json#<configuration>' -> (file, configuration); anything else -> (text, None)."""
    s = (text or "").strip()
    if s and s[0] not in "[{" and "#" in s:
        path, cfg = s.rsplit("#", 1)
        if os.path.isfile(path.strip()):
            return path.strip(), cfg.strip() or None
    return s, None


def load_plan_arg(text: str, name: str = "plan"):
    """A route plan inline or from a file. A stored file may hold one plan per configuration,
    {configurations: {<name>: {fan_out, paths, ...}}, ...}: '<file>#<name>' picks one
    (case-insensitive); a file with a single configuration needs no suffix."""
    src, cfg = split_plan_ref(text)
    obj = load_json_arg(src, name)
    confs = obj.get("configurations") if isinstance(obj, dict) else None
    if isinstance(obj, dict) and not obj.get("paths") and isinstance(confs, dict) and confs:
        if cfg is None:
            if len(confs) != 1:
                raise ValueError(
                    f"{name}: the file holds one plan per configuration ({', '.join(confs)}): "
                    f"pass '<file>#<configuration>'"
                )
            return next(iter(confs.values()))
        for key, val in confs.items():
            if key.lower() == cfg.lower():
                return val
        raise ValueError(f"{name}: no configuration '{cfg}' in the file ({', '.join(confs)})")
    if cfg is not None:
        raise ValueError(f"{name}: '#{cfg}' given but the file has no 'configurations'")
    return obj


def _key(p, digits: int = 5) -> tuple:
    return tuple(round(v, digits) for v in p)


def follow_plan(
    plan: dict,
    candidates: list,
    lead_points: dict | None = None,
    max_move: float = 0.02,
    ambiguity: float = 0.6,
) -> tuple[dict, list]:
    """Move each FREE end of the plan's paths onto its nearest candidate (a connector stub end or a
    fan join, [(label, [x,y,z] m)]), and its lead point(s) by the same vector.
    A free end is a path end that coincides (10 um) with no point of another path and lies on no
    other path's polyline (a branch starting partway along it): breakouts and junction nodes stay. lead_points: {"<path>.start" | "<path>.end": n} moves n interior points
    next to that end (default 1, never the other end). Ends with no candidate within max_move stay
    and are reported. Returns (new plan, moves)."""
    lead_points = lead_points or {}
    paths = plan.get("paths") or []
    owners: dict = {}
    for pi, p in enumerate(paths):
        for q in p.get("points") or []:
            owners.setdefault(_key(q), set()).add(pi)
    new_paths, moves = [], []
    for pi, p in enumerate(paths):
        q = json.loads(json.dumps(p))
        pts = q.get("points") or []
        name = q.get("name") or f"path{pi}"
        for end, k in (("start", 0), ("end", len(pts) - 1)):
            if len(pts) < 2:
                break
            pt = pts[k]
            if owners.get(_key(pt), set()) - {pi}:
                continue  # shared with another path: a node
            if any(
                oi != pi
                and len(op.get("points") or []) > 1
                and project_on_polyline(op["points"], pt)[0] <= 1e-5
                for oi, op in enumerate(paths)
            ):
                continue  # on another path's leg: a branch node partway along it
            ranked = sorted(candidates, key=lambda c: norm(sub(c[1], pt)))
            if not ranked:
                break
            label, target = ranked[0]
            d = norm(sub(target, pt))
            d2 = norm(sub(ranked[1][1], pt)) if len(ranked) > 1 else float("inf")
            mv = {
                "path": name,
                "end": end,
                "to": label,
                "move_mm": round(d * 1000.0, 3),
                "next_mm": None if d2 == float("inf") else round(d2 * 1000.0, 3),
            }
            if d > max_move:
                mv["skipped"] = (
                    f"nearest candidate beyond max_move ({max_move * 1000:.1f} mm)"
                )
                moves.append(mv)
                continue
            if d2 != float("inf") and d >= ambiguity * d2 and d > 1e-6:
                mv["ambiguous"] = True
            dv = sub(target, pt)
            pts[k] = [round(v, 7) for v in target]
            n = int(lead_points.get(f"{name}.{end}", 1))
            n = max(0, min(n, len(pts) - 2))
            for m in range(1, n + 1):
                idx = k + m if k == 0 else k - m
                pts[idx] = [round(v, 7) for v in add(pts[idx], dv)]
            if n:
                mv["lead_points"] = n
            moves.append(mv)
        new_paths.append(q)
    out = dict(plan)
    out["paths"] = new_paths
    return out, moves


def covering_rule_entry(entry) -> dict:
    """One covering rule entry as a dict (ValueError when malformed).
    [min_wires, od_mm] -> {"min_wires", "od_mm"} (fixed outside diameter). A dict may give
    min_wires (default 2), max_bundle_mm (largest bundle diameter the covering takes; the
    smallest fitting entry wins) and exactly one of: od_mm (fixed OD), wall_mm (tubular sleeve:
    bundle + 2 x wall) or self_wrap {nominal_mm, wall_mm, overlap (default 0.25)} (split braid
    wrapped round the bundle: see self_wrap_od_mm)."""
    if isinstance(entry, (list, tuple)):
        if len(entry) != 2 or not all(isinstance(x, (int, float)) for x in entry):
            raise ValueError(f"covering rule entry {entry!r}: [min_wires, od_mm]")
        return {"min_wires": int(entry[0]), "od_mm": float(entry[1])}
    if not isinstance(entry, dict):
        raise ValueError(f"covering rule entry {entry!r}: list or object")
    kinds = [k for k in ("od_mm", "wall_mm", "self_wrap") if entry.get(k) is not None]
    if len(kinds) != 1:
        raise ValueError(f"covering rule entry {entry!r}: exactly one of od_mm, wall_mm, self_wrap")
    out = {"min_wires": int(entry.get("min_wires", 2))}
    if entry.get("max_bundle_mm") is not None:
        out["max_bundle_mm"] = float(entry["max_bundle_mm"])
    if kinds[0] == "self_wrap":
        sw = entry["self_wrap"]
        if not isinstance(sw, dict) or not all(
                isinstance(sw.get(k), (int, float)) and sw[k] > 0 for k in ("nominal_mm", "wall_mm")):
            raise ValueError(f"covering rule entry {entry!r}: self_wrap {{nominal_mm, wall_mm, overlap}}")
        out["self_wrap"] = {"nominal_mm": float(sw["nominal_mm"]), "wall_mm": float(sw["wall_mm"]),
                            "overlap": float(sw.get("overlap", 0.25))}
    else:
        out[kinds[0]] = float(entry[kinds[0]])
    for k in ("name", "part_number"):
        if entry.get(k):
            out[k] = str(entry[k])
    return out


def self_wrap_od_mm(bundle_mm: float, nominal_mm: float, wall_mm: float,
                    overlap: float = 0.25) -> dict:
    """Outside diameter of a split self-wrapping braid round a bundle, modelled as a strip of
    width (1 + overlap) * pi * nominal_mm (the edge overlap at nominal size) wound tightly as a
    spiral from the bundle surface, each turn 2 * wall_mm larger.
    Returns {turns, layers (most layers anywhere round the bundle), od_mm (worst diameter: the
    layers on two opposite sides), od_min_mm, closed (False: under one turn, the wrap gapes)}.
    The model assumes the braid lies tight on an under-filled bundle; a braid that keeps a looser
    roll is larger (towards the full-fill OD)."""
    d, t = float(bundle_mm), float(wall_mm)
    width = (1.0 + overlap) * math.pi * nominal_mm
    a, b = math.pi * t, math.pi * d
    turns = (-b + math.sqrt(b * b + 4.0 * a * width)) / (2.0 * a)
    k = math.floor(turns + 1e-9)
    frac = turns - k
    if frac < 1e-9:
        od_max = d + 2.0 * k * t
    else:
        od_max = d + t * (2 * k + 2 if frac > 0.5 else 2 * k + 1)
    return {"turns": round(turns, 3), "layers": k + (1 if frac >= 1e-9 else 0),
            "od_mm": round(od_max, 3), "od_min_mm": round(d + 2.0 * k * t, 3),
            "closed": turns >= 1.0}


def covered_od_mm(entry: dict, bundle_mm: float) -> float:
    """Outside diameter (mm) of a normalised covering rule entry over a bundle of bundle_mm."""
    if "od_mm" in entry:
        return entry["od_mm"]
    if "wall_mm" in entry:
        return bundle_mm + 2.0 * entry["wall_mm"]
    sw = entry["self_wrap"]
    return self_wrap_od_mm(bundle_mm, sw["nominal_mm"], sw["wall_mm"], sw["overlap"])["od_mm"]


def covering_diameter_mm(
    count: int, wire_ods_mm: list, rule: list, default_mm: float
) -> tuple[float, str]:
    """The outside diameter (mm) of a bundle of `count` wires and how it was chosen.
    rule: entries as covering_rule_entry takes ([min_wires, od_mm] or dicts). An entry applies
    when min_wires <= count and the bundle fits its max_bundle_mm; among those the largest
    min_wires, then the smallest max_bundle_mm wins ("covering"). Entries that match by count
    but are all too small for the bundle: the largest is used ("covering_too_small"). An entry
    that sizes from the bundle (wall_mm, self_wrap) with no wire OD known uses its max_bundle_mm
    or nominal size as the bundle ("covering_no_od"). No entry: one wire keeps its own OD
    ("wire"); several wires get bundle_estimate_mm ("bundle_estimate"). No wire, or no OD
    known: default_mm ("default")."""
    if count <= 0:
        return default_mm, "default"
    ods = [d for d in wire_ods_mm if d and d > 0]
    bundle = None
    if ods:
        bundle = float(ods[0]) if count == 1 else bundle_estimate_mm(ods)
    entries = [covering_rule_entry(e) for e in rule]
    by_count = [e for e in entries if e["min_wires"] <= count]
    if by_count:
        def size(e):
            return e.get("max_bundle_mm", math.inf)
        fits = [e for e in by_count if bundle is None or bundle <= size(e) + 1e-6]
        how = "covering"
        if fits:
            top = max(e["min_wires"] for e in fits)
            entry = min((e for e in fits if e["min_wires"] == top), key=size)
        else:
            entry, how = max(by_count, key=size), "covering_too_small"
        if bundle is None and "od_mm" not in entry:
            nominal = entry.get("max_bundle_mm") or (entry.get("self_wrap") or {}).get("nominal_mm")
            if nominal is None:
                return default_mm, "default"
            return covered_od_mm(entry, nominal), "covering_no_od"
        return covered_od_mm(entry, bundle if bundle is not None else 0.0), how
    if bundle is None:
        return default_mm, "default"
    return bundle, ("wire" if count == 1 else "bundle_estimate")


# SOLIDWORKS Routing's segment bundle diameter (IElectricalRouteProperty.BundleDiameter):
# D^2 = F(n) * sum(OD^2) for n >= 2 wires, a single wire is its own OD. F(n) read back from
# drawn routes (n = 2..34, uniform and mixed ODs; F constant per n to 1e-4). Each tuple:
# (smallest wire count the factor applies to, F). Above 34 wires F = 1.28 is an extrapolation:
# routing_status's bundle_check reports any segment where SOLIDWORKS differs.
BUNDLE_FACTORS = ((2, 2.00), (3, 1.55), (4, 1.45), (5, 1.40), (6, 1.35), (8, 1.30), (11, 1.28))
BUNDLE_FACTORS_VERIFIED_MAX_WIRES = 34


def bundle_factor(count: int) -> float:
    """F(n) of BUNDLE_FACTORS (1.0 for a single wire)."""
    f = 1.0
    for n, value in BUNDLE_FACTORS:
        if count >= n:
            f = value
    return f


def bundle_estimate_mm(wire_ods_mm: list) -> float:
    """Outside diameter of the wires of one route segment as SOLIDWORKS Routing computes it:
    sqrt(F(n) * sum OD^2) (BUNDLE_FACTORS); one wire: its OD."""
    ods = [d for d in wire_ods_mm if d and d > 0]
    if not ods:
        return 0.0
    if len(ods) == 1:
        return float(ods[0])
    return math.sqrt(bundle_factor(len(ods)) * sum(d * d for d in ods))


def bundle_model_check(segments: list, wires: list, tol_pct: float = 1.0,
                       tol_mm: float = 0.02) -> dict:
    """Compare SOLIDWORKS' segment bundle diameters (routing_status route.segments
    bundle_diameter_mm) with bundle_estimate_mm of the wires through each segment (route.wires
    segments, diameter_mm). A segment deviates when |SW - model| exceeds both tol_mm and tol_pct.
    Segments whose wires lack an OD are skipped. Returns {checked, skipped, max_dev_mm,
    max_dev_pct, beyond_verified (segments with more wires than the factors were read back for),
    deviations: [{segment, wires_count, sw_mm, model_mm, dev_mm, dev_pct}]}."""
    od = {w.get("name"): w.get("diameter_mm") for w in wires if isinstance(w, dict)}
    through: dict = {}
    for w in wires:
        if not isinstance(w, dict):
            continue
        for s in w.get("segments") or []:
            sid = s.get("id") if isinstance(s, dict) else s
            through.setdefault(str(sid), []).append(w.get("name"))
    out = {"checked": 0, "skipped": 0, "max_dev_mm": 0.0, "max_dev_pct": 0.0,
           "beyond_verified": 0, "deviations": []}
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        sw = seg.get("bundle_diameter_mm")
        names = through.get(str(seg.get("id")), [])
        ods = [od.get(n) for n in names]
        if not sw or not names or not all(isinstance(x, (int, float)) and x > 0 for x in ods):
            out["skipped"] += 1
            continue
        model = bundle_estimate_mm(ods)
        dev = float(sw) - model
        pct = 100.0 * dev / model if model else 0.0
        out["checked"] += 1
        if len(ods) > BUNDLE_FACTORS_VERIFIED_MAX_WIRES:
            out["beyond_verified"] += 1
        if abs(dev) > abs(out["max_dev_mm"]):
            out["max_dev_mm"] = round(dev, 4)
        if abs(pct) > abs(out["max_dev_pct"]):
            out["max_dev_pct"] = round(pct, 3)
        if abs(dev) > tol_mm and abs(pct) > tol_pct:
            out["deviations"].append({"segment": seg.get("id"), "wires_count": len(ods),
                                      "sw_mm": round(float(sw), 4), "model_mm": round(model, 4),
                                      "dev_mm": round(dev, 4), "dev_pct": round(pct, 2)})
    return out


def _polyline_length(points) -> float:
    return sum(norm(sub(points[k + 1], points[k])) for k in range(len(points) - 1))


def wire_end_points_mm(stubs: list, fans: list) -> tuple[dict, list]:
    """Where each wire end 'REF.pin' enters a route plan (mm): its stub end
    (routing_status stub_check.stubs [{end, component, stub_end_mm}]), replaced by the fan join
    (route_path dry run fan_out [{connector, pins, join_mm}]) for the pins of a fanned connector.
    A fan's connector instance is mapped to its REF through the stubs' component (exact, else the
    last instance-path segment, case-insensitive). Returns ({end: [x,y,z] mm}, problems)."""
    ends: dict = {}
    refs: dict = {}
    for s in stubs:
        end = str(s.get("end") or "")
        if isinstance(s.get("stub_end_mm"), list) and end:
            ends[end] = [float(v) for v in s["stub_end_mm"]]
        comp = str(s.get("component") or "")
        if comp and "." in end:
            refs.setdefault(comp, end.rsplit(".", 1)[0])

    def ref_of(conn: str) -> str | None:
        if conn in refs:
            return refs[conn]
        last = conn.split("/")[-1].lower()
        for comp, ref in refs.items():
            if comp.split("/")[-1].lower() == last:
                return ref
        return None

    problems = []
    for f in fans:
        conn = str(f.get("connector") or "")
        join = f.get("join_mm")
        if not isinstance(join, list) and isinstance(f.get("join"), list):
            join = [v * 1000.0 for v in f["join"]]
        ref = ref_of(conn)
        if ref is None or not isinstance(join, list):
            problems.append(
                {
                    "fan": conn,
                    "problem": "no reference designator (no stub of this connector in the route)"
                    if ref is None
                    else "no join in the dry run",
                }
            )
            continue
        for pin in f.get("pins") or []:
            ends[f"{ref}.{pin}"] = [float(v) for v in join]
    return ends, problems


def project_on_polyline(points, q) -> tuple:
    """(distance, station, foot) of point q on a polyline (any unit): the nearest point of the
    polyline (foot), its distance from q and its arc-length station from the first point."""
    best = (math.inf, 0.0, [float(v) for v in points[0]])
    s0 = 0.0
    for k in range(len(points) - 1):
        a, b = points[k], points[k + 1]
        ab = sub(b, a)
        l2 = dot(ab, ab)
        leg = math.sqrt(l2)
        u = 0.0 if l2 <= 0.0 else max(0.0, min(1.0, dot(sub(q, a), ab) / l2))
        foot = add(a, scale(ab, u))
        d = norm(sub(q, foot))
        if d < best[0] - 1e-12:
            best = (d, s0 + u * leg, foot)
        s0 += leg
    return best


def plan_graph(paths_mm: list, snap_mm: float = 1.0) -> dict:
    """The wire-walk graph of a route plan (mm; the plan itself is not changed).
    paths_mm: [{name, points [[x,y,z] mm, ...]}]. Path END points are the nodes (ends within
    snap_mm are one node). A path end lying on the INTERIOR of another path (within snap_mm of
    its polyline, away from that path's own end nodes) is a branch junction: the host path is
    split there into pieces, so a wire can enter or leave it partway.
    Returns {nodes [[x,y,z] mm], ends [[a, b] | None per path], lengths [polyline mm per path],
    pieces [{path, a, b, from_mm, to_mm, length_mm}] (stations along the host; one piece per
    unsplit path, in path order), junctions [{path (host index), at_mm (station on the host),
    node, point_mm (the foot on the host), off_mm (branch end to the host), branch (path name)}]}.
    """
    nodes: list = []

    def node(q) -> int:
        for i, n in enumerate(nodes):
            if norm(sub(n, q)) <= snap_mm:
                return i
        nodes.append([float(v) for v in q])
        return len(nodes) - 1

    names, pts_of, ends, lengths = [], [], [], []
    for pi, p in enumerate(paths_mm):
        pts = [[float(v) for v in q] for q in p.get("points") or []]
        names.append(str(p.get("name") or f"path{pi}"))
        pts_of.append(pts)
        lengths.append(_polyline_length(pts) if len(pts) > 1 else 0.0)
        ends.append([node(pts[0]), node(pts[-1])] if len(pts) > 1 else None)

    cuts: list = [[] for _ in paths_mm]  # per host: [(station, node)]
    junctions: list = []
    for bj, be in enumerate(ends):
        if be is None:
            continue
        for k, nid in ((0, be[0]), (-1, be[1])):
            q = pts_of[bj][k]
            for hi, he in enumerate(ends):
                if he is None or hi == bj or nid in he:
                    continue
                if any(n == nid for _, n in cuts[hi]):
                    continue
                d, s, foot = project_on_polyline(pts_of[hi], q)
                if d > snap_mm or not 1e-6 < s < lengths[hi] - 1e-6:
                    continue
                cuts[hi].append((s, nid))
                junctions.append({"path": hi, "at_mm": round(s, 4), "node": nid,
                                  "point_mm": [round(v, 4) for v in foot],
                                  "off_mm": round(d, 4), "branch": names[bj]})

    pieces: list = []
    for pi, e in enumerate(ends):
        if e is None:
            continue
        stops = [(0.0, e[0])] + sorted(cuts[pi]) + [(lengths[pi], e[1])]
        for (s0, a), (s1, b) in itertools.pairwise(stops):
            pieces.append({"path": pi, "a": a, "b": b, "from_mm": s0, "to_mm": s1,
                           "length_mm": s1 - s0})
    return {"nodes": nodes, "ends": ends, "lengths": lengths, "names": names,
            "pieces": pieces, "junctions": junctions}


def walk_wires(graph: dict, wires: list, end_points_mm: dict, snap_mm: float = 1.0) -> dict:
    """Walk every from-to wire through a plan_graph: a wire end 'REF.pin' sits on the node nearest
    to its point in end_points_mm within snap_mm, and the wire runs along the shortest chain of
    pieces (Dijkstra on piece length) between its two ends.
    Returns {routes {wire name: [piece index, ...] in walk order}, placed, outside (no end on the
    plan: another stage), problems [{wire, problem}] (one end off the plan, no chain)}."""
    nodes, pieces = graph["nodes"], graph["pieces"]
    adj: dict = {}
    for k, pc in enumerate(pieces):
        adj.setdefault(pc["a"], []).append((pc["b"], k))
        adj.setdefault(pc["b"], []).append((pc["a"], k))

    def end_node(end: str) -> tuple:
        q = end_points_mm.get(end)
        if q is None:
            return None, "no position (no stub end or fan join found for it)"
        if not nodes:
            return None, "no path in the plan"
        best = min(range(len(nodes)), key=lambda i: norm(sub(nodes[i], q)))
        d = norm(sub(nodes[best], q))
        if d <= snap_mm:
            return best, ""
        return None, f"nearest path end {d:.1f} mm away"

    def chain(a: int, b: int) -> list | None:
        best = {a: 0.0}
        prev: dict = {a: None}
        heap = [(0.0, a)]
        while heap:
            d, u = heapq.heappop(heap)
            if u == b:
                out = []
                while prev[u] is not None:
                    u, k = prev[u]
                    out.append(k)
                return out[::-1]
            if d > best.get(u, float("inf")):
                continue
            for v, k in adj.get(u, []):
                nd = d + pieces[k]["length_mm"]
                if nd < best.get(v, float("inf")):
                    best[v] = nd
                    prev[v] = (u, k)
                    heapq.heappush(heap, (nd, v))
        return None

    routes: dict = {}
    placed, outside, problems = [], [], []
    for w in wires:
        wname = str(w.get("name"))
        ends = [str(w.get("from") or ""), str(w.get("to") or "")]
        (a, why_a), (b, why_b) = end_node(ends[0]), end_node(ends[1])
        if a is None and b is None:
            outside.append(wname)
            continue
        if a is None or b is None:
            off, why = (ends[0], why_a) if a is None else (ends[1], why_b)
            problems.append({"wire": wname, "problem": f"end {off} not on the plan: {why}"})
            continue
        route = chain(a, b)
        if route is None:
            problems.append({"wire": wname,
                             "problem": f"no chain of paths between {ends[0]} and {ends[1]}"})
            continue
        placed.append(wname)
        routes[wname] = route
    return {"routes": routes, "placed": placed, "outside": outside, "problems": problems}


def size_paths_by_wire_sets(
    paths_mm: list,
    wires: list,
    end_points_mm: dict,
    rule: list,
    default_mm: float,
    snap_mm: float = 1.0,
) -> dict:
    """Which wires run through each path of a route plan, and the bundle diameter there.
    paths_mm: [{name, points [[x,y,z] mm, ...]}]: the plan's polylines (graph: plan_graph). Their
    END points are the nodes (ends within snap_mm are one node); a path end on the interior of
    another path splits that path into pieces there (a branch partway along it). wires: [{name,
    from, to ('REF.pin'), diameter_mm}]. end_points_mm: {'REF.pin': [x,y,z] mm}: where each wire
    end enters the plan (its connector's fan join, else its stub end); an end sits on the node
    nearest to it within snap_mm. Each wire with both ends on the plan runs along the shortest
    chain of paths (pieces) between them. rule / default_mm: see covering_diameter_mm.
    Returns {paths: [{name, wire_count, wires, diameter_mm, sized_by, bundle_estimate_mm,
    pieces?}], junctions?, placed, outside (wires with no end on the plan: another stage),
    problems [{wire | path, problem}] (one end off the plan, no chain of paths between the ends,
    a path or a piece of it with no wire)}. A split path lists its pieces [{from_mm, to_mm,
    wire_count, wires, diameter_mm}]; its wires are all the wires of its pieces, its wire_count,
    diameter and sizing those of its biggest piece (the probe is sized for the thickest part)."""
    graph = plan_graph(paths_mm, snap_mm)
    walk = walk_wires(graph, wires, end_points_mm, snap_mm)
    by_name = {str(w.get("name")): w for w in wires}
    on_piece: list = [[] for _ in graph["pieces"]]
    for wname, route in walk["routes"].items():
        for k in route:
            on_piece[k].append(wname)
    order = {str(w.get("name")): i for i, w in enumerate(wires)}
    problems = list(walk["problems"])

    def sized(ws: list) -> tuple:
        ods = [float(by_name[n].get("diameter_mm") or 0.0) for n in ws]
        dia, how = covering_diameter_mm(len(ws), ods, rule, default_mm)
        return dia, how, ods

    out_paths = []
    for pi, name in enumerate(graph["names"]):
        ks = [k for k, pc in enumerate(graph["pieces"]) if pc["path"] == pi]
        union = sorted({n for k in ks for n in on_piece[k]}, key=lambda n: order[n])
        rows = []
        for k in ks:
            ws = sorted(on_piece[k], key=lambda n: order[n])
            dia, how, ods = sized(ws)
            rows.append((dia, len(ws), ws, how, ods, graph["pieces"][k]))
        if rows:
            dia, count, _, how, ods, _ = max(rows, key=lambda r: (r[0], r[1]))
        else:  # fewer than 2 points: not in the graph
            (dia, how, ods), count = sized([]), 0
        if not union:
            problems.append({"path": name, "problem": "carries no wire"})
        elif how == "covering_too_small":
            problems.append({"path": name, "problem": (
                f"bundle {bundle_estimate_mm(ods):.2f} mm exceeds every covering_rule size for "
                f"{count} wires: sized with the largest")})
        row = {
            "name": name,
            "wire_count": count,
            "wires": union,
            "diameter_mm": round(dia, 4),
            "sized_by": how,
            "bundle_estimate_mm": round(bundle_estimate_mm(ods), 3) if count else None,
        }
        if len(ks) > 1:
            row["pieces"] = [{"from_mm": round(pc["from_mm"], 3), "to_mm": round(pc["to_mm"], 3),
                              "wire_count": n, "wires": ws, "diameter_mm": round(d, 4)}
                             for d, n, ws, _, _, pc in rows]
            if union:
                for d, n, ws, _, _, pc in rows:
                    if not n:
                        problems.append({"path": name, "problem": (
                            f"carries no wire from {pc['from_mm']:.1f} to {pc['to_mm']:.1f} mm "
                            "along it")})
        out_paths.append(row)
    out = {
        "paths": out_paths,
        "placed": walk["placed"],
        "outside": walk["outside"],
        "problems": problems,
    }
    if graph["junctions"]:
        out["junctions"] = [{"path": graph["names"][j["path"]], "at_mm": j["at_mm"],
                             "branch": j["branch"], "off_mm": j["off_mm"]}
                            for j in graph["junctions"]]
    return out


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def validate_plan(plan, lead_points: dict | None = None) -> list[str]:
    """Shape errors of a route plan {fan_out?, paths: [{name, points, bend_radii | bend_radius}]}
    and of lead_points keys ("<path>.start" | "<path>.end"); [] when it is well formed. Pure: it
    looks at the plan only, never at the model."""
    errors: list[str] = []
    if not isinstance(plan, dict):
        return ["plan is not a JSON object"]
    paths = plan.get("paths")
    if not isinstance(paths, list) or not paths:
        return ["plan has no paths list"]
    fan_out = plan.get("fan_out")
    if fan_out is not None and not (
        isinstance(fan_out, list) and all(isinstance(f, dict) for f in fan_out)
    ):
        errors.append("fan_out is not a list of objects")
    seen: set[str] = set()
    for i, p in enumerate(paths):
        if not isinstance(p, dict):
            errors.append(f"paths[{i}] is not an object")
            continue
        name = p.get("name")
        label = (
            f"path '{name}'"
            if isinstance(name, str) and name.strip()
            else f"paths[{i}]"
        )
        if not isinstance(name, str) or not name.strip():
            errors.append(f"paths[{i}] has no name")
        elif name in seen:
            errors.append(f"duplicate path name '{name}'")
        else:
            seen.add(name)
        pts = p.get("points")
        if not isinstance(pts, list) or len(pts) < 2:
            errors.append(f"{label}: points needs at least 2 points")
            continue
        if not all(
            isinstance(q, (list, tuple)) and len(q) == 3 and all(_is_num(v) for v in q)
            for q in pts
        ):
            errors.append(
                f"{label}: every point must be three finite numbers [x, y, z]"
            )
            continue
        radii = p.get("bend_radii")
        if radii not in (None, []):
            if not isinstance(radii, list) or not all(
                _is_num(r) and r >= 0 for r in radii
            ):
                errors.append(f"{label}: bend_radii must be a list of numbers >= 0")
            elif len(radii) != len(pts) - 2:
                errors.append(
                    f"{label}: bend_radii has {len(radii)} values but the path has "
                    f"{len(pts) - 2} corners (points - 2)"
                )
        br = p.get("bend_radius")
        if br is not None and not (_is_num(br) and br >= 0):
            errors.append(f"{label}: bend_radius must be a number >= 0")
    for key in lead_points or {}:
        path_name, _, end = str(key).rpartition(".")
        if end not in ("start", "end") or path_name not in seen:
            errors.append(
                f"lead_points key '{key}' names no '<path>.start' / '<path>.end' of the plan"
            )
    return errors


def wires_without_path(wires: list) -> list[str] | None:
    """Names of the routing_status wires that run through no route segment (stubs detached, no
    path). None when no wire carries a `segments` field at all (nothing can be concluded)."""
    if not any(isinstance(w, dict) and "segments" in w for w in wires):
        return None
    return [
        str(w.get("name"))
        for w in wires
        if isinstance(w, dict) and not w.get("segments")
    ]


def limit_ignored_hits(pl: dict, limit: int) -> None:
    """Keep a check_path_clearance payload small (in place): `ignored_hits` beyond `limit` (largest
    volume first) are dropped, `ignored_hits_count` gives the full count and, when cut,
    `ignored_hits_by_component` groups all of them per component set (count, total and max volume)."""
    hits = pl.get("ignored_hits")
    if not isinstance(hits, list):
        return
    pl["ignored_hits_count"] = len(hits)
    if len(hits) <= limit:
        return
    pl["ignored_hits_by_component"] = group_interferences(
        [h for h in hits if isinstance(h, dict)], limit
    )
    pl["ignored_hits"] = sorted(
        hits, key=lambda h: -float((h or {}).get("volume_mm3") or 0)
    )[:limit]
    pl["ignored_hits_truncated"] = True


def batches(items: list, size: int) -> list:
    """items cut into consecutive lists of at most `size` (at least one list)."""
    size = max(1, int(size))
    return [items[i : i + size] for i in range(0, len(items), size)] or [[]]


def merge_clearance_results(results: list, names: list, limit: int) -> dict:
    """One check_path_clearance payload from the payloads of consecutive batches.
    results: [(first global path index, payload)], names: every probed path's name (global
    order). Interferences, ignored hits and unswept paths get the global `path` index and
    `path_name`; counts are summed, `clear` is true only when every batch is clear."""
    merged: dict = {"paths": 0, "path_length_mm": [], "interference_count": 0}
    hits, ignored_hits, unswept, violations, ignored_viol = [], [], [], [], []
    warnings, cleanup, probes, per_batch = [], [], [], []
    clear = True
    nearest = None
    hidden = None
    for start, pl in results:
        n = int(pl.get("paths") or 0)
        batch_names = names[start : start + n]
        label_hits(pl, start, names)
        merged["paths"] += n
        merged.setdefault("assembly", pl.get("assembly"))
        merged["path_length_mm"] += list(pl.get("path_length_mm") or [])
        merged["interference_count"] += int(pl.get("interference_count") or 0)
        hits += pl.get("interferences") or []
        ignored_hits += pl.get("ignored_hits") or []
        unswept += pl.get("unswept_paths") or []
        violations += pl.get("clearance_violations") or []
        ignored_viol += pl.get("ignored_violations") or []
        warnings += pl.get("path_warnings") or []
        cleanup += pl.get("cleanup") or []
        hidden = merge_hidden_skipped(hidden, pl.get("hidden_skipped"))
        if pl.get("probe_component"):
            probes.append(pl["probe_component"])
        if pl.get("nearest_mm") is not None and (
            nearest is None or pl["nearest_mm"] < nearest[0]
        ):
            nearest = (pl["nearest_mm"], pl.get("nearest"))
        ok = bool(pl.get("clear"))
        clear = clear and ok
        per_batch.append(
            {
                "paths": batch_names,
                "clear": ok,
                "interference_count": pl.get("interference_count"),
            }
        )
        for k in ("neighbours_checked", "clearance_mm", "ignored", "note") + _PASS_KEYS:
            if k not in pl:
                continue
            v, old = pl[k], merged.get(k)
            if k == "ignored":
                merged[k] = (old or 0) + int(v or 0)
            elif old is None:
                merged[k] = v
            elif isinstance(v, list):
                merged[k] = old + [x for x in v if x not in old]
            elif isinstance(v, (int, float)) and isinstance(old, (int, float)):
                merged[k] = max(old, v)
            elif isinstance(v, str) and v not in str(old).split(" | "):
                merged[k] = f"{old} | {v}"
    merged["interferences"] = sorted(
        hits, key=lambda h: -float(h.get("volume_mm3") or 0)
    )[:limit]
    if ignored_hits:
        merged["ignored_hits"] = ignored_hits
        limit_ignored_hits(merged, limit)
    if any("clearance_violations" in pl for _, pl in results):
        merged["clearance_violations"] = violations
    if ignored_viol:
        merged["ignored_violations"] = ignored_viol
    if nearest is not None:
        merged["nearest_mm"], merged["nearest"] = nearest
    if warnings:
        merged["path_warnings"] = warnings
    if unswept:
        merged["unswept_paths"] = unswept
    if probes:
        merged["probe_components"] = probes
    if hidden:
        merged["hidden_skipped"] = hidden
    merged["batches"] = per_batch
    merged["clear"] = clear
    merged["cleanup"] = cleanup
    return merged


# Keys of a check_path_clearance payload passed on as they are (warnings of the inner check).
_PASS_KEYS = (
    "warning",
    "lightweight_not_checked",
    "resolved_from_lightweight_count",
    "surface_only_count",
    "surface_only_neighbours",
    "surface_only_warning",
    "not_measured_neighbours",
    "include_hidden",
)


def merge_hidden_skipped(
    a: dict | None, b: dict | None, largest: int = 5
) -> dict | None:
    """Union of two hidden_skipped reports (check_interference / check_path_clearance /
    occupancy_grid with include_hidden=False): components and without_box_components by name,
    largest by box diagonal (the `largest` biggest kept), count = distinct components named
    (at least each report's own count)."""
    if not a:
        return dict(b) if b else None
    if not b:
        return dict(a)

    def _names(key: str) -> list:
        out: list = []
        for r in (a, b):
            out += [n for n in r.get(key) or [] if n not in out]
        return out

    def _diag(e: dict) -> float:
        s = e.get("size_mm") or [0, 0, 0]
        return math.sqrt(sum(float(v) ** 2 for v in s))

    big: dict = {}
    for e in (a.get("largest") or []) + (b.get("largest") or []):
        big.setdefault(e.get("component"), e)
    names = _names("components")
    no_box = _names("without_box_components")
    out = dict(a)
    out["components"] = names
    out["largest"] = sorted(big.values(), key=_diag, reverse=True)[:largest]
    out["count"] = max(
        len(names) + len(no_box), int(a.get("count") or 0), int(b.get("count") or 0)
    )
    if no_box or a.get("without_box") or b.get("without_box"):
        out["without_box"] = max(
            len(no_box), int(a.get("without_box") or 0), int(b.get("without_box") or 0)
        )
        out["without_box_components"] = no_box
    return out


def hidden_skipped_summary(h: dict, largest: int = 3) -> dict:
    """A short hidden_skipped for a verdict: count, the largest few (component, size_mm),
    without_box."""
    out = {
        "count": h.get("count"),
        "largest": [
            {"component": e.get("component"), "size_mm": e.get("size_mm")}
            for e in (h.get("largest") or [])[:largest]
        ],
    }
    if h.get("without_box"):
        out["without_box"] = h["without_box"]
    return out


def hidden_skipped_warning(h: dict) -> str:
    """One line naming the hidden components a grid or check left out."""
    names = [e.get("component") for e in (h.get("largest") or [])[:3]]
    more = f" (largest: {', '.join(str(n) for n in names)})" if names else ""
    return (
        f"{h.get('count')} hidden component(s) in or near the region were left out "
        f"(include_hidden=false){more}: their space shows free; rebuild with include_hidden=true"
    )


def label_hits(pl: dict, start: int, names: list) -> None:
    """Global path index and path_name on a check_path_clearance payload's located items (in
    place). The server numbers the paths of its own call from 0 and leaves `path` out when the
    call had one path; path_warnings 'path <i>: ...' are renumbered too."""
    n = int(pl.get("paths") or 1)

    def name_of(g: int):
        return names[g] if 0 <= g < len(names) else None

    for key in ("interferences", "ignored_hits", "unswept_paths"):
        for h in pl.get(key) or []:
            if not isinstance(h, dict):
                continue
            local = h.get("path")
            if not isinstance(local, int):
                if n != 1:
                    continue
                local = 0
            g = start + local
            h["path"] = g
            if name_of(g) is not None:
                h["path_name"] = name_of(g)
    ws = pl.get("path_warnings")
    if isinstance(ws, list):
        out = []
        for w in ws:
            s = str(w)
            if s.startswith("path ") and ":" in s:
                head, rest = s.split(":", 1)
                try:
                    g = start + int(head[5:])
                    nm = name_of(g)
                    s = f"path {g}" + (f" ({nm})" if nm else "") + ":" + rest
                except ValueError:
                    pass
            out.append(s)
        pl["path_warnings"] = out


def group_interferences(items: list, limit: int) -> list:
    """Interferences grouped by component pair: count, total and max volume, largest total first."""
    groups: dict = {}
    for it in items:
        comps = tuple(sorted(it.get("components") or []))
        v = float(it.get("volume_mm3") or 0.0)
        g = groups.setdefault(
            comps,
            {"components": list(comps), "count": 0, "total_mm3": 0.0, "max_mm3": 0.0},
        )
        g["count"] += 1
        g["total_mm3"] += v
        g["max_mm3"] = max(g["max_mm3"], v)
    out = sorted(groups.values(), key=lambda g: -g["total_mm3"])
    for g in out:
        g["total_mm3"] = round(g["total_mm3"], 3)
        g["max_mm3"] = round(g["max_mm3"], 3)
    return out[:limit]
