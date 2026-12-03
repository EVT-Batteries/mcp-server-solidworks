"""Wire lengths before drawing, and termination allowances from a table (no SolidWorks, no HTTP).

Two independent parts:

1. Terminations from a table. ``load_terminations_table`` reads a CSV with one row per housing
   (or part number): a key column, the termination allowance (mm beyond the route end at the
   connection point) and the strip length, any other columns kept. ``build_terminations`` turns it
   into the ``terminations`` JSON routing_status accepts ({"<REF>.<pin>" | "<REF>" | "*":
   allowance_mm | {"allowance_mm": a, "strip_mm": s, ...}}), mapping each reference designator to
   a row explicitly or automatically (part number, part file name, configuration or instance
   name of the connector).

2. Predicted wire lengths. ``predict_wire_lengths`` walks every from-to wire through a route plan
   (route_path / route_follow ``{fan_out, paths: [{name, points (m), bend_radii | bend_radius}]}``)
   exactly as plan_probe_sizes does (assembly_math.wire_end_points_mm + plan_graph + walk_wires)
   and adds up what SOLIDWORKS will route: the filleted length of each path (or piece of a path
   split by a branch starting partway along it) the wire runs through (tangent arcs at every corner, corridor.corner_tangents), its fan
   legs (from a fan_out dry run) and its stubs (connection point -> stub end).
   ``variant_deltas`` compares the same wires across builds / configurations.

All lengths returned are in mm.
"""

import csv
import math
import re
from pathlib import Path

import assembly_math as am
import corridor

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
_DEFAULT_KEY_COLUMNS = (
    "housing",
    "part_number",
    "part number",
    "partnumber",
    "part",
    "key",
)
_DEFAULT_ALLOWANCE_COLUMNS = ("allowance_mm", "allowance", "termination_mm")
_DEFAULT_STRIP_COLUMNS = ("strip_mm", "strip", "strip_length_mm")


def _snake(name: str) -> str:
    """Column name -> snake_case key ('Strip_tolerance_mm' -> 'strip_tolerance_mm')."""
    return re.sub(r"[^0-9a-z]+", "_", name.strip().lower()).strip("_")


def _squash(text: str) -> str:
    """Lower case, letters and digits only: 'ABC-12_x' -> 'abc12x' (for name matching)."""
    return re.sub(r"[^0-9a-z]", "", text.lower())


def _num(text: str) -> float | None:
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _find_column(
    header: list[str], wanted: str | None, defaults: tuple, what: str, required: bool
) -> str | None:
    """The header entry named `wanted` (case / punctuation-insensitive), else the first default
    present. Raises ValueError when a required column is missing."""
    by_snake = {_snake(h): h for h in header}
    names = (wanted,) if wanted else defaults
    for n in names:
        h = by_snake.get(_snake(n))
        if h is not None:
            return h
    if required:
        raise ValueError(
            f"terminations table: no {what} column (looked for {', '.join(names)}; "
            f"header: {', '.join(header)})"
        )
    return None


def _dist(a, b) -> float:
    return am.norm(am.sub(a, b))


def _angle(u, v) -> float:
    """Angle between two vectors, rad (0 for a zero vector)."""
    nu, nv = am.norm(u), am.norm(v)
    if nu < 1e-12 or nv < 1e-12:
        return 0.0
    return math.acos(max(-1.0, min(1.0, am.dot(u, v) / (nu * nv))))


def fillet_saving(radius: float, deflection_rad: float) -> float:
    """How much shorter a corner gets when filleted: r * (2 tan(theta / 2) - theta) (>= 0)."""
    if radius <= 0 or deflection_rad <= 1e-9:
        return 0.0
    return radius * (2.0 * math.tan(deflection_rad / 2.0) - deflection_rad)


# ---------------------------------------------------------------------------
# (25) Terminations from a table
# ---------------------------------------------------------------------------
def load_terminations_table(
    csv_path: str | Path,
    key_column: str | None = None,
    allowance_column: str | None = None,
    strip_column: str | None = None,
    keep_columns: list[str] | None = None,
) -> dict:
    """Read a termination table (CSV, UTF-8, '#' comment lines skipped): one row per housing or
    part number. Columns (header names matched ignoring case and punctuation):
    key_column (default the first of Housing, Part_number, Part, Key), allowance_column (default
    Allowance_mm / Allowance: housing rear face -> conductor end, mm; may be negative when the
    route already runs into the contact), strip_column (default Strip_mm / Strip; optional).
    keep_columns: other columns to keep in each entry (default all), under snake_case names;
    numeric cells become floats, empty cells are left out.
    Returns {key: {"allowance_mm": float | None, "strip_mm": float | None, <kept>: ...}}; an
    allowance cell that is empty or not a number gives allowance_mm None (build_terminations
    reports such rows). A key listed twice: the last row wins."""
    path = Path(csv_path)
    with path.open(encoding="utf-8-sig", newline="") as fh:
        lines = [ln for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
    reader = csv.DictReader(lines)
    header = [h for h in (reader.fieldnames or []) if h is not None]
    if not header:
        raise ValueError(f"terminations table: {path.name} has no header row")
    kcol = _find_column(header, key_column, _DEFAULT_KEY_COLUMNS, "key", True)
    acol = _find_column(
        header, allowance_column, _DEFAULT_ALLOWANCE_COLUMNS, "allowance", True
    )
    scol = _find_column(
        header, strip_column, _DEFAULT_STRIP_COLUMNS, "strip", strip_column is not None
    )
    if keep_columns is None:
        kept = [h for h in header if h not in (acol, scol)]
    else:
        kept = [_find_column(header, c, (), c, True) for c in keep_columns]
    table: dict = {}
    for row in reader:
        key = (row.get(kcol) or "").strip()
        if not key:
            continue
        entry: dict = {
            "allowance_mm": _num((row.get(acol) or "").strip()),
            "strip_mm": _num((row.get(scol) or "").strip()) if scol else None,
        }
        for h in kept:
            cell = (row.get(h) or "").strip()
            if not cell:
                continue
            v = _num(cell)
            entry[_snake(h)] = v if v is not None and h != kcol else cell
        table[key] = entry
    return table


def _instance_base(component: str) -> str:
    """'Sub-1/Plug_A-2' -> 'Plug_A' (last path segment, '<config>' and the '-<n>' instance
    number removed)."""
    last = component.replace("\\", "/").split("/")[-1]
    last = re.sub(r"<[^>]*>$", "", last)
    return re.sub(r"-\d+$", "", last)


def _candidates(conn: dict) -> list[tuple[str, str]]:
    """(source, name) pairs to match a connector by, most reliable first."""
    out = []
    for k in ("part_number", "partnumber", "part_no"):
        v = conn.get(k)
        if v:
            out.append(("part_number", str(v)))
    f = conn.get("file") or conn.get("path")
    if f:
        out.append(("file", Path(str(f).replace("\\", "/")).stem))
    if conn.get("configuration"):
        out.append(("configuration", str(conn["configuration"])))
    if conn.get("component"):
        out.append(("component", _instance_base(str(conn["component"]))))
    return out


def match_housing(conn: dict, keys: list[str]) -> tuple[str | None, str, list[str]]:
    """Which table key fits a connector {part_number?, file?, configuration?, component?}.
    Per candidate name in that order: an exact match (ignoring case and punctuation), else the
    longest key contained in it. Returns (key | None, how, ambiguous_keys)."""
    squashed = {k: _squash(k) for k in keys}
    for source, name in _candidates(conn):
        n = _squash(name)
        if not n:
            continue
        exact = [k for k, s in squashed.items() if s and s == n]
        if len(exact) == 1:
            return exact[0], f"{source} = {name}", []
        if len(exact) > 1:
            return None, f"{source} = {name}", exact
        inside = [k for k, s in squashed.items() if s and s in n]
        if inside:
            longest = max(len(squashed[k]) for k in inside)
            best = [k for k in inside if len(squashed[k]) == longest]
            if len(best) == 1:
                return best[0], f"{source} {name} contains it", []
            return None, f"{source} {name}", best
    return None, "", []


def _entry(row: dict, key: str) -> dict:
    e = {k: v for k, v in row.items() if v is not None}
    e.setdefault("table_key", key)
    return e


def build_terminations(
    table: dict,
    mapping: dict | str,
    connectors: list | None = None,
    default: float | dict | str | None = None,
) -> dict:
    """The `terminations` JSON for routing_status from a table (load_terminations_table).
    mapping: {"<REF>" | "<REF>.<pin>": table key | "auto"} or "auto" (every connector).
    connectors: [{reference | ref, component?, file?, configuration?, part_number?}] (the
        connectors of routing_status(connectors=...) carry reference + component, component_status
        adds file + configuration; a part-number property can be added by the caller), needed for
        "auto": each one is matched by part_number, then the part file name, then the
        configuration, then the instance name (exact, else the longest table key contained).
    default: allowance_mm, an entry dict or a table key for "*" (every end without its own entry).
    Returns {terminations: {...} (entries carry allowance_mm, strip_mm, the kept columns and
    table_key), matched: {ref: {key, how}}, unmatched: [{ref, reason}] (no row found, key not in
    the table, ambiguous, no allowance in the row, no reference designator)}."""
    if not isinstance(table, dict):
        raise TypeError("build_terminations: table must be {key: row}")
    keys = list(table)
    by_ref: dict = {}
    nameless = []
    for c in connectors or []:
        if not isinstance(c, dict):
            continue
        ref = str(c.get("reference") or c.get("ref") or "").strip()
        if ref:
            by_ref.setdefault(ref, c)
        elif c.get("component"):
            nameless.append(str(c["component"]))
    if isinstance(mapping, str):
        if mapping.strip().lower() != "auto":
            raise ValueError("build_terminations: mapping must be a dict or 'auto'")
        wanted = {ref: "auto" for ref in by_ref}
    elif isinstance(mapping, dict):
        wanted = {str(k): str(v) for k, v in mapping.items()}
    else:
        raise TypeError("build_terminations: mapping must be a dict or 'auto'")

    terms: dict = {}
    matched: dict = {}
    unmatched: list = [
        {"ref": comp, "reason": "no reference designator on this connector"}
        for comp in nameless
    ]
    for ref, key in wanted.items():
        how = "given"
        if key.lower() == "auto":
            conn = by_ref.get(ref.split(".", 1)[0])
            if conn is None:
                unmatched.append(
                    {"ref": ref, "reason": "auto: not among the connectors given"}
                )
                continue
            found, how, ambiguous = match_housing(conn, keys)
            if found is None:
                tried = (
                    ", ".join(f"{s}={n}" for s, n in _candidates(conn))
                    or "nothing to match"
                )
                reason = (
                    f"ambiguous ({how}): {', '.join(ambiguous)}"
                    if ambiguous
                    else f"no table row matches ({tried})"
                )
                unmatched.append({"ref": ref, "reason": reason})
                continue
            key = found
        row = table.get(key)
        if row is None:
            unmatched.append({"ref": ref, "reason": f"{key} is not in the table"})
            continue
        if row.get("allowance_mm") is None:
            unmatched.append(
                {"ref": ref, "reason": f"{key}: no allowance in the table"}
            )
            continue
        terms[ref] = _entry(row, key)
        matched[ref] = {"key": key, "how": how}
    if default is not None:
        if isinstance(default, str):
            row = table.get(default)
            if row is None or row.get("allowance_mm") is None:
                raise ValueError(
                    f"build_terminations: default {default!r} is not a table row with an allowance"
                )
            terms["*"] = _entry(row, default)
        else:
            terms["*"] = default
    return {"terminations": terms, "matched": matched, "unmatched": unmatched}


def termination_for(terms: dict, end: str):
    """The terminations entry for a wire end 'REF.pin' (most specific key wins: 'REF.pin', then
    'REF', then '*'), as routing_status picks it; None when nothing applies."""
    ref = end.split(".", 1)[0]
    for k in (end, ref, "*"):
        if k in terms:
            return terms[k]
    return None


def _allowance(entry) -> float | None:
    if isinstance(entry, (int, float)) and not isinstance(entry, bool):
        return float(entry)
    if isinstance(entry, dict):
        return _num(entry.get("allowance_mm"))
    return None


# ---------------------------------------------------------------------------
# (22) Predicted wire lengths
# ---------------------------------------------------------------------------
def filleted_length(points, radii) -> dict:
    """Length of a polyline whose interior corners get tangent arcs (any length unit; radii in
    the same unit, one per interior corner or one number): polyline - sum(2 t - r theta),
    t = r tan(theta / 2). Repeated points are dropped first.
    Returns {length, polyline, corners, fits (every leg holds its two tangent lengths), problem}."""
    pts = []
    for p in points:
        q = [float(v) for v in p]
        if not pts or _dist(pts[-1], q) > 1e-9:
            pts.append(q)
    polyline = sum(_dist(pts[k], pts[k + 1]) for k in range(len(pts) - 1))
    n_corners = max(0, len(pts) - 2)
    if isinstance(radii, (list, tuple)):
        rr = [float(r) for r in radii]
        if len(rr) != n_corners:
            return {
                "length": polyline,
                "polyline": polyline,
                "corners": n_corners,
                "fits": False,
                "problem": f"{len(rr)} bend radii for {n_corners} corners: polyline length used",
            }
    else:
        rr = [float(radii or 0.0)] * n_corners
    if n_corners == 0:
        return {
            "length": polyline,
            "polyline": polyline,
            "corners": 0,
            "fits": True,
            "problem": "",
        }
    tans = corridor.corner_tangents(pts, rr)
    if any(math.isinf(t) for _, t in tans):
        return {
            "length": polyline,
            "polyline": polyline,
            "corners": n_corners,
            "fits": False,
            "problem": "a 180 deg reversal cannot be filleted: polyline length used",
        }
    length = polyline - sum(2.0 * t - r * th for (th, t), r in zip(tans, rr))
    fits = corridor.fillet_check(pts, rr, tol=1e-6)["ok"]
    return {
        "length": length,
        "polyline": polyline,
        "corners": n_corners,
        "fits": fits,
        "problem": ""
        if fits
        else "fillets overlap on a leg: SOLIDWORKS will not draw it as planned",
    }


def _path_radii_mm(p: dict):
    if isinstance(p.get("bend_radii"), (list, tuple)):
        return [float(r) * 1000.0 for r in p["bend_radii"]]
    return float(p.get("bend_radius") or 0.0) * 1000.0


def _ref_map(stubs: list) -> dict:
    refs: dict = {}
    for s in stubs:
        end, comp = str(s.get("end") or ""), str(s.get("component") or "")
        if comp and end:
            refs.setdefault(comp, end.split(".", 1)[0])
    return refs


def _ref_of(conn: str, refs: dict) -> str | None:
    """Same mapping as assembly_math.wire_end_points_mm: the stubs' component, exact, else by the
    last instance-path segment (case-insensitive)."""
    if conn in refs:
        return refs[conn]
    last = conn.split("/")[-1].lower()
    for comp, ref in refs.items():
        if comp.split("/")[-1].lower() == last:
            return ref
    return None


def fan_leg_lengths_mm(fans: list, stubs: list) -> tuple[dict, list]:
    """Routed length of every fan-out leg (stub end -> fan join), from a route_path fan_out dry
    run [{connector, pins, join_mm, legs [{k, straight_out_mm, radius_mm, bend_deg, length_mm?,
    bends?}]}] and the stubs (routing_status stub_check.stubs [{end, component, stub_end_mm,
    direction}]).
    Smooth single-bend legs: stub end -> straight_out along the cavity axis -> join, filleted at
    radius_mm. Converging legs (length_mm given): their polyline length less the fillet saving of
    each bend (a two-bend leg's second bend is taken as large as its first: estimated, within a
    fraction of a mm). Straight legs (no legs list): stub end -> join.
    Returns ({'REF.pin': {length_mm, kind, estimated}}, problems)."""
    refs = _ref_map(stubs)
    stub_by_end = {str(s.get("end")): s for s in stubs if s.get("end")}
    out: dict = {}
    problems: list = []
    for f in fans:
        conn = str(f.get("connector") or "")
        ref = _ref_of(conn, refs)
        join = f.get("join_mm")
        if not isinstance(join, list) and isinstance(f.get("join"), list):
            join = [v * 1000.0 for v in f["join"]]
        if ref is None or not isinstance(join, list):
            continue  # wire_end_points_mm reports these
        join = [float(v) for v in join]
        pins = [str(p) for p in f.get("pins") or []]
        legs = [lg for lg in f.get("legs") or [] if isinstance(lg, dict)]
        by_k = {
            int(lg["k"]): lg for lg in legs if isinstance(lg.get("k"), (int, float))
        }
        for k, pin in enumerate(pins):
            end = f"{ref}.{pin}"
            stub = stub_by_end.get(end) or stub_by_end.get(ref)
            e = stub.get("stub_end_mm") if stub else None
            e = [float(v) for v in e] if isinstance(e, list) else None
            lg = by_k.get(k)
            if lg is not None and _num(lg.get("length_mm")) is not None:
                r = _num(lg.get("radius_mm")) or 0.0
                th = math.radians(_num(lg.get("bend_deg")) or 0.0)
                nb = int(lg.get("bends") or 1)
                out[end] = {
                    "length_mm": float(lg["length_mm"]) - nb * fillet_saving(r, th),
                    "kind": "converge",
                    "estimated": nb > 1,
                }
                continue
            if e is None:
                problems.append(
                    {"end": end, "problem": "fan leg: no stub end for this pin"}
                )
                continue
            if lg is None or not legs:
                # straight leg, or no leg drawn (the join is the stub end)
                out[end] = {
                    "length_mm": _dist(e, join),
                    "kind": "straight",
                    "estimated": False,
                }
                continue
            d = stub.get("direction") if stub else None
            s = _num(lg.get("straight_out_mm"))
            if not isinstance(d, list) or s is None:
                problems.append(
                    {"end": end, "problem": "fan leg: no direction / straight_out_mm"}
                )
                continue
            u = am.unit([float(v) for v in d])
            c = am.add(e, am.scale(u, s))
            r = _num(lg.get("radius_mm")) or 0.0
            fl = filleted_length([e, c, join], r)
            out[end] = {"length_mm": fl["length"], "kind": "smooth", "estimated": False}
    return out, problems


def _stub_length_mm(stub: dict | None) -> float | None:
    if not stub:
        return None
    loc, se = stub.get("location_mm"), stub.get("stub_end_mm")
    if not (isinstance(loc, list) and isinstance(se, list)):
        return None
    return _dist([float(v) for v in loc], [float(v) for v in se])


def _stations(pts) -> list:
    st = [0.0]
    for k in range(len(pts) - 1):
        st.append(st[-1] + _dist(pts[k], pts[k + 1]))
    return st


def _point_at(pts, st, s) -> list:
    for k in range(len(pts) - 1):
        if st[k + 1] >= s and st[k + 1] > st[k]:
            u = max(0.0, min(1.0, (s - st[k]) / (st[k + 1] - st[k])))
            return [a + (b - a) * u for a, b in zip(pts[k], pts[k + 1])]
    return list(pts[-1])


def sub_polyline(points, radii, s0: float, s1: float) -> tuple:
    """The part of a polyline between stations s0 < s1 (arc length from its first point, any
    unit), with the bend radii of the corners strictly inside it (radii: one per interior point
    or one number). Returns (points, radii list)."""
    pts = [[float(v) for v in q] for q in points]
    st = _stations(pts)
    rr = radii if isinstance(radii, (list, tuple)) else [float(radii or 0.0)] * max(0, len(pts) - 2)
    out_pts, out_r = [_point_at(pts, st, s0)], []
    for k in range(1, len(pts) - 1):
        if s0 + 1e-9 < st[k] < s1 - 1e-9:
            out_pts.append(pts[k])
            out_r.append(float(rr[k - 1]) if k - 1 < len(rr) else 0.0)
    out_pts.append(_point_at(pts, st, s1))
    return out_pts, out_r


def piece_lengths_mm(graph: dict, plan_paths: list) -> tuple:
    """Filleted length (mm) of every piece of an assembly_math.plan_graph built from the plan's
    paths (points in m, bend_radii | bend_radius in m). An unsplit path is one piece of its full
    filleted length. A path split by a branch junction: each piece is the filleted length of its
    part of the polyline, exact when the junction lies on a straight stretch (outside every
    corner's tangent length r tan(theta / 2)); a junction inside a fillet is reported (SOLIDWORKS
    removes the corner there and the branch misses the arc): a wire using only one of its two
    pieces is estimated, one running through both is still exact (the pieces add up to the path).
    Returns (lengths [mm per piece], flagged [(piece before, piece after) per junction inside a
    fillet], problems [{path, problem}])."""
    pieces = graph["pieces"]
    lengths = [0.0] * len(pieces)
    flagged: list = []
    problems: list = []
    pts_mm = [[[float(v) * 1000.0 for v in q] for q in p.get("points") or []] for p in plan_paths]
    radii = [_path_radii_mm(p) for p in plan_paths]
    whole = [sum(1 for pc in pieces if pc["path"] == pi) == 1 for pi in range(len(plan_paths))]
    for k, pc in enumerate(pieces):
        pi = pc["path"]
        if whole[pi]:
            lengths[k] = round(filleted_length(pts_mm[pi], radii[pi])["length"], 3)
            continue
        sp, sr = sub_polyline(pts_mm[pi], radii[pi], pc["from_mm"], pc["to_mm"])
        lengths[k] = filleted_length(sp, sr)["length"]
    for j in graph["junctions"]:
        pi, s = j["path"], j["at_mm"]
        pts = pts_mm[pi]
        rr = radii[pi]
        if isinstance(rr, list) and len(rr) != len(pts) - 2:
            continue  # reported as the path's own problem
        st = _stations(pts)
        for c, (th, t) in enumerate(corridor.corner_tangents(pts, rr), start=1):
            gap = abs(s - st[c])
            if t <= 1e-9 or th < 1e-7 or gap >= t - 1e-6:
                continue
            problems.append({"path": graph["names"][pi], "problem": (
                f"branch '{j['branch']}' joins it {s:.1f} mm along, {gap:.1f} mm from its corner "
                f"{c}, inside that corner's fillet (tangent length {t:.1f} mm): SOLIDWORKS "
                "removes the corner there and the branch misses the arc. Put the branch node on a "
                "straight leg, at least r*tan(deflection/2) from the corner (lengths through it "
                "are estimated)")})
            pair = [q for q, pq in enumerate(pieces) if pq["path"] == pi and (
                abs(pq["to_mm"] - s) < 1e-3 or abs(pq["from_mm"] - s) < 1e-3)]
            if len(pair) == 2:
                flagged.append(tuple(pair))
            break
    return lengths, flagged, problems


def predict_wire_lengths(
    plan: dict,
    wires: list,
    fan_out: list | None = None,
    stubs: list | None = None,
    snap_mm: float = 1.0,
    include_stubs: bool = True,
    terminations: dict | None = None,
) -> dict:
    """Predicted routed length of every from-to wire of a route plan, before it is drawn.
    plan: {fan_out?, paths: [{name, points [[x,y,z] m], bend_radii [m] | bend_radius m}]} as
        route_path / route_follow take it.
    wires: routing_status route.wires [{name, from 'REF.pin', to, diameter_mm?}].
    fan_out: the fan joins and legs of a route_path fan_out dry run (needed when the plan fans
        connectors out). stubs: routing_status stub_check.stubs [{end, component, location_mm,
        stub_end_mm, direction}].
    Wire walk as plan_probe_sizes: path ends within snap_mm are one node; a path end on another
    path's interior (within snap_mm) splits that path into pieces (assembly_math.plan_graph); a
    wire end enters at its fan join (fanned connector) or stub end; the wire runs along the
    shortest chain of pieces, each counted with its filleted length (piece_lengths_mm: exact on a
    straight stretch; a junction inside a fillet is a problem and makes the wires that turn there
    estimated).
    predicted_mm = sum of the filleted lengths of its paths + its fan legs + (include_stubs) its
    two stubs (connection point -> stub end), i.e. what routing_status reports as cut_length_mm
    once drawn. terminations ({"REF.pin" | "REF" | "*": allowance_mm | {allowance_mm, ...}}):
    adds predicted_total_mm = predicted_mm + both allowances (None if an end has none).
    Returns {wires: [{name, from, to, predicted_mm, path_mm, paths, fan_mm [from, to], stub_mm
    [from, to], estimated, predicted_total_mm?}], paths: [{name, length_mm, polyline_mm, fits}],
    junctions? [{path, at_mm, branch}], outside (wires with no end on the plan), problems [{wire |
    path | end | fan, problem}]}."""
    if not isinstance(plan, dict) or not isinstance(plan.get("paths"), list):
        raise TypeError("predict_wire_lengths: plan needs {paths: [...]}")
    stubs = [s for s in stubs or [] if isinstance(s, dict)]
    fans = [f for f in fan_out or [] if isinstance(f, dict)]
    wires = [w for w in wires if isinstance(w, dict)]
    problems: list = []
    if plan.get("fan_out") and not fans:
        problems.append(
            {
                "fan": "*",
                "problem": "the plan fans connectors out but no fan_out dry "
                "run was given: their wires are not on the plan",
            }
        )

    ends, fan_problems = am.wire_end_points_mm(stubs, fans)
    problems += fan_problems
    # A connector with one connection point for all its wires has its stub under 'REF'.
    for w in wires:
        for k in ("from", "to"):
            end = str(w.get(k) or "")
            ref = end.split(".", 1)[0]
            if end and end not in ends and ref in ends:
                ends[end] = ends[ref]

    plan_paths = [p for p in plan["paths"] if isinstance(p, dict)]
    paths_mm, path_info = [], []
    for i, p in enumerate(plan_paths):
        name = str(p.get("name") or f"path{i}")
        pts = [[float(v) * 1000.0 for v in q] for q in p.get("points") or []]
        paths_mm.append({"name": name, "points": pts})
        fl = (
            filleted_length(pts, _path_radii_mm(p))
            if len(pts) > 1
            else {
                "length": 0.0,
                "polyline": 0.0,
                "fits": False,
                "problem": "fewer than 2 points",
            }
        )
        path_info.append(
            {
                "name": name,
                "length_mm": round(fl["length"], 3),
                "polyline_mm": round(fl["polyline"], 3),
                "fits": fl["fits"],
            }
        )
        if fl["problem"]:
            problems.append({"path": name, "problem": fl["problem"]})
    graph = am.plan_graph(paths_mm, snap_mm)
    walk = am.walk_wires(graph, wires, ends, snap_mm)
    problems += walk["problems"]
    piece_mm, flagged, junction_problems = piece_lengths_mm(graph, plan_paths)
    problems += junction_problems

    legs, leg_problems = fan_leg_lengths_mm(fans, stubs)
    problems += leg_problems
    stub_by_end = {str(s.get("end")): s for s in stubs if s.get("end")}
    out_wires = []
    for w in wires:
        wname = str(w.get("name"))
        if wname not in walk["routes"]:
            continue
        frm, to = str(w.get("from") or ""), str(w.get("to") or "")
        route = walk["routes"][wname]
        pis: list = []
        for k in route:
            pi = graph["pieces"][k]["path"]
            if pi not in pis:
                pis.append(pi)
        path_mm = sum(piece_mm[k] for k in route)
        fan_mm, stub_mm = [], []
        estimated = any((a in route) != (b in route) for a, b in flagged)
        for end in (frm, to):
            lg = legs.get(end)
            fan_mm.append(round(lg["length_mm"], 3) if lg else 0.0)
            estimated = estimated or bool(lg and lg["estimated"])
            if include_stubs:
                sl = _stub_length_mm(
                    stub_by_end.get(end) or stub_by_end.get(end.split(".", 1)[0])
                )
                if sl is None:
                    problems.append(
                        {"wire": wname, "problem": f"no stub length for {end}: 0 used"}
                    )
                    sl = 0.0
                stub_mm.append(round(sl, 3))
            else:
                stub_mm.append(0.0)
        row = {
            "name": wname,
            "from": frm,
            "to": to,
            "predicted_mm": round(path_mm + sum(fan_mm) + sum(stub_mm), 2),
            "path_mm": round(path_mm, 3),
            "paths": [path_info[pi]["name"] for pi in pis],
            "fan_mm": fan_mm,
            "stub_mm": stub_mm,
            "estimated": estimated,
        }
        if terminations is not None:
            a = [_allowance(termination_for(terminations, e)) for e in (frm, to)]
            row["predicted_total_mm"] = (
                None if None in a else round(row["predicted_mm"] + a[0] + a[1], 2)
            )
        out_wires.append(row)
    out = {
        "wires": out_wires,
        "paths": path_info,
        "outside": walk["outside"],
        "problems": problems,
    }
    if graph["junctions"]:
        out["junctions"] = [{"path": graph["names"][j["path"]], "at_mm": j["at_mm"],
                             "branch": j["branch"]} for j in graph["junctions"]]
    return out


_LENGTH_FIELDS = ("predicted_mm", "total_cut_length_mm", "cut_length_mm", "length_mm")


def _lengths_of(pred, field: str | None) -> dict:
    """{wire: mm} from a predict_wire_lengths result, a routing_status wire list / route, a list
    of rows, or an already flat {wire: mm}."""
    if isinstance(pred, dict) and isinstance(pred.get("route"), dict):
        pred = pred["route"]
    if isinstance(pred, dict) and isinstance(pred.get("wires"), list):
        pred = pred["wires"]
    if isinstance(pred, dict):
        return {str(k): float(v) for k, v in pred.items() if _num(v) is not None}
    out = {}
    for row in pred or []:
        if not isinstance(row, dict) or row.get("name") is None:
            continue
        for f in (field,) if field else _LENGTH_FIELDS:
            v = _num(row.get(f)) if f else None
            if v is not None:
                out[str(row["name"])] = v
                break
    return out


def variant_deltas(
    predictions_by_variant: dict, tolerance_mm: float = 1.0, field: str | None = None
) -> dict:
    """Compare the same wires across builds / configurations.
    predictions_by_variant: {variant: predict_wire_lengths result | routing_status payload or
        wire list | [{name, <length>}] | {wire: mm}}; field: the length key of a row (default
        the first of predicted_mm, total_cut_length_mm, cut_length_mm, length_mm).
    Returns {variants, tolerance_mm, wires: [{name, lengths {variant: mm}, min_mm, max_mm,
    delta_mm (max - min), shortest, longest, missing_in}] (largest delta first), out_of_tolerance
    (wires whose delta exceeds tolerance_mm), max_delta_mm}. A wire found in only one variant has
    delta_mm None and is listed by its missing_in."""
    variants = list(predictions_by_variant)
    per = {v: _lengths_of(predictions_by_variant[v], field) for v in variants}
    names: list = []
    for v in variants:
        names += [n for n in per[v] if n not in names]
    rows = []
    for n in names:
        lengths = {v: round(per[v][n], 3) for v in variants if n in per[v]}
        missing = [v for v in variants if n not in per[v]]
        row = {"name": n, "lengths": lengths, "missing_in": missing}
        if len(lengths) >= 2:
            lo = min(lengths, key=lengths.get)
            hi = max(lengths, key=lengths.get)
            row.update(
                min_mm=lengths[lo],
                max_mm=lengths[hi],
                delta_mm=round(lengths[hi] - lengths[lo], 3),
                shortest=lo,
                longest=hi,
            )
        else:
            row.update(
                min_mm=None, max_mm=None, delta_mm=None, shortest=None, longest=None
            )
        rows.append(row)
    rows.sort(key=lambda r: (r["delta_mm"] is None, -(r["delta_mm"] or 0.0), r["name"]))
    deltas = [r["delta_mm"] for r in rows if r["delta_mm"] is not None]
    return {
        "variants": variants,
        "tolerance_mm": tolerance_mm,
        "wires": rows,
        "out_of_tolerance": [
            r["name"]
            for r in rows
            if r["delta_mm"] is not None and r["delta_mm"] > tolerance_mm
        ],
        "max_delta_mm": max(deltas) if deltas else None,
    }
