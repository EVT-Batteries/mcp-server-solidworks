"""Route plans from drawn geometry, and lengths of sketch-only routes (no SolidWorks, no HTTP).

``plan_from_sketches`` turns the line / arc segments of drawn 3D sketches (measure_curves with
``include_geometry``; a Routing route's sketch or plain create_3d_path sketches) into a route plan
``{fan_out, paths: [{name, points (m), bend_radii (m)}]}`` as route_path / route_follow /
check_plan / plan_probe_sizes take it: each branch between two nodes becomes one path (its
corners where each arc's two tangents meet, one bend radius per corner), the Routing stubs
(connection point -> stub end) are dropped, and the legs of the connectors fanned out with
``fan_out`` are dropped and their join filled in, so route_path draws them again.

``sketch_route_lengths`` adds up a sketch-only harness (no Routing route) connector to connector:
the filleted length along the plan between two ends, branches partway along a path included
(assembly_math.plan_graph).

Coordinates in metres unless a name ends in _mm.
"""

import math

import assembly_math as am
import wire_lengths as wl


def _pt(v) -> list | None:
    if isinstance(v, (list, tuple)) and len(v) == 3 and all(am._is_num(x) for x in v):
        return [float(x) for x in v]
    return None


def segments_of(sketch: dict) -> tuple:
    """Line and arc pieces of one measure_curves sketch entry read with include_geometry
    (per_segment [{kind, length_m, construction, start, end, center?, radius?}]).
    Returns ([{s, e, c (None for a line), r, sketch}], problems [{sketch, problem}])."""
    name = str(sketch.get("name") or "?")
    pieces, problems = [], []
    segs = sketch.get("per_segment")
    if not isinstance(segs, list):
        return [], [
            {
                "sketch": name,
                "problem": "no per_segment geometry (measure_curves "
                "include_geometry=True)",
            }
        ]
    for i, seg in enumerate(segs):
        if not isinstance(seg, dict) or seg.get("construction"):
            continue
        kind = seg.get("kind")
        s, e = _pt(seg.get("start")), _pt(seg.get("end"))
        if kind == "line" and s and e:
            if am.norm(am.sub(e, s)) > 1e-12:
                pieces.append({"s": s, "e": e, "c": None, "r": 0.0, "sketch": name})
            continue
        c, r = _pt(seg.get("center")), seg.get("radius")
        if kind == "arc" and s and e and c and am._is_num(r) and r > 0:
            if am.norm(am.sub(e, s)) < 1e-9:
                problems.append(
                    {"sketch": name, "problem": f"segment {i}: a full circle, left out"}
                )
                continue
            a, b = am.sub(s, c), am.sub(e, c)
            phi = math.acos(
                max(-1.0, min(1.0, am.dot(a, b) / (am.norm(a) * am.norm(b))))
            )
            length = seg.get("length_m")
            if am._is_num(length) and length > r * phi + max(1e-5, 1e-3 * r * phi):
                problems.append(
                    {
                        "sketch": name,
                        "problem": (
                            f"segment {i}: an arc over 180 deg ({length * 1000:.2f} mm long), left out"
                        ),
                    }
                )
                continue
            pieces.append({"s": s, "e": e, "c": c, "r": float(r), "sketch": name})
            continue
        problems.append(
            {
                "sketch": name,
                "problem": (
                    f"segment {i} ({kind}) left out: only lines and arcs with their geometry make a plan"
                ),
            }
        )
    return pieces, problems


class _Nodes:
    """Points merged within tol (grid hash): id per distinct point."""

    def __init__(self, tol: float):
        self.tol = tol
        self.points: list = []
        self._grid: dict = {}

    def _cell(self, q) -> tuple:
        return tuple(math.floor(v / self.tol) for v in q)

    def find(self, q, tol: float | None = None) -> int | None:
        tol = self.tol if tol is None else tol
        reach = max(1, math.ceil(tol / self.tol))
        cx, cy, cz = self._cell(q)
        best, best_d = None, tol
        for dx in range(-reach, reach + 1):
            for dy in range(-reach, reach + 1):
                for dz in range(-reach, reach + 1):
                    for i in self._grid.get((cx + dx, cy + dy, cz + dz), ()):
                        d = am.norm(am.sub(self.points[i], q))
                        if d <= best_d:
                            best, best_d = i, d
        return best

    def id(self, q) -> int:
        i = self.find(q)
        if i is None:
            i = len(self.points)
            self.points.append(list(q))
            self._grid.setdefault(self._cell(q), []).append(i)
        return i


def _flip(pc: dict) -> dict:
    out = dict(pc)
    out["s"], out["e"], out["a"], out["b"] = pc["e"], pc["s"], pc["b"], pc["a"]
    return out


def chain_to_polyline(seq: list) -> tuple:
    """Corner points and bend radii of an oriented chain of line / arc pieces (as measure_curves
    as_route: where each arc's two tangents meet; two lines meeting at an angle are a sharp corner,
    radius 0; collinear lines are one leg). Returns (points, radii, problems)."""
    pts, radii, problems = [list(seq[0]["s"])], [], []
    for i, pc in enumerate(seq):
        if pc["c"] is not None:
            a, b = am.sub(pc["s"], pc["c"]), am.sub(pc["e"], pc["c"])
            cos_phi = am.dot(a, b) / (am.norm(a) * am.norm(b))
            phi = math.acos(max(-1.0, min(1.0, cos_phi)))
            n = [
                a[1] * b[2] - a[2] * b[1],
                a[2] * b[0] - a[0] * b[2],
                a[0] * b[1] - a[1] * b[0],
            ]
            if phi > math.pi - 1e-4 or am.norm(n) < 1e-15:
                problems.append(
                    f"arc {i} spans ~180 deg: its corner is undefined (drawn sharp)"
                )
                pts.append(list(pc["e"]))
                radii.append(0.0)
                continue
            nu = am.unit(n)
            t = am.unit(
                [
                    nu[1] * a[2] - nu[2] * a[1],
                    nu[2] * a[0] - nu[0] * a[2],
                    nu[0] * a[1] - nu[1] * a[0],
                ]
            )
            pts.append(am.add(pc["s"], am.scale(t, pc["r"] * math.tan(phi / 2.0))))
            radii.append(pc["r"])
        elif i + 1 < len(seq) and seq[i + 1]["c"] is None:
            d1 = am.unit(am.sub(pc["e"], pc["s"]))
            d2 = am.unit(am.sub(seq[i + 1]["e"], seq[i + 1]["s"]))
            if am.dot(d1, d2) < 1 - 1e-9:
                pts.append(list(pc["e"]))
                radii.append(0.0)
    pts.append(list(seq[-1]["e"]))
    return pts, radii, problems


def _same_instance(a: str, b: str) -> bool:
    if a == b:
        return True
    return a.split("/")[-1].lower() == b.split("/")[-1].lower()


def measured_sketches(payload: dict, component: str = "") -> tuple:
    """The sketch entries of a measure_curves payload to build a plan from, and which source.
    component empty: the active document's own sketches (a part: the top level; an assembly: its
    root). Else the component entry one of whose instances is `component` (exact, else by the
    last instance-path segment, case-insensitive); measure_curves measures a file once and maps
    its geometry with its FIRST instance's transform, so another instance of the same file is
    refused. Suppressed sketches are left out. Returns (sketches, error or None)."""
    if not component.strip():
        src = payload.get("root") if isinstance(payload.get("root"), dict) else payload
        return [
            s
            for s in src.get("sketches") or []
            if isinstance(s, dict) and not s.get("suppressed")
        ], None
    comps = [c for c in payload.get("components") or [] if isinstance(c, dict)]
    hit = [c for c in comps if component in (c.get("instances") or [])]
    if not hit:
        hit = [
            c
            for c in comps
            if any(_same_instance(str(i), component) for i in c.get("instances") or [])
        ]
    if not hit:
        return (
            [],
            f"no measured component '{component}' (is it resolved, and has it 3D sketches?)",
        )
    if len(hit) > 1:
        return (
            [],
            f"'{component}' matches {len(hit)} components: give the full instance path",
        )
    inst = [str(i) for i in hit[0].get("instances") or []]
    if component in inst:
        first = inst[0] == component
    else:
        first = (
            _same_instance(inst[0], component)
            and sum(_same_instance(i, component) for i in inst) == 1
        )
    if not first:
        return [], (
            f"'{component}' shares its file with '{inst[0]}', whose transform "
            "measure_curves used: measure that instance"
        )
    return [
        s
        for s in hit[0].get("sketches") or []
        if isinstance(s, dict) and not s.get("suppressed")
    ], None


def plan_from_sketches(
    sketches: list,
    stubs: list | None = None,
    fan_out: list | None = None,
    tol: float = 1e-5,
    stub_tolerance_mm: float = 0.05,
    prefix: str = "b",
) -> dict:
    """A route plan from drawn sketches (measure_curves entries read with include_geometry).
    sketches: [{name, per_segment [{kind, start, end, center?, radius?, length_m, construction}]}]
        in one coordinate frame (an assembly's: measure_curves maps component sketches there).
    Nodes: segment end points within tol (m) are one point; a segment end on another line's
    interior (a branch drawn from partway along a leg) splits that line there; a branch is the
    chain of segments between two nodes (a point where other than two segments meet, or a
    connection point).
    stubs: routing_status stub_check.stubs [{end, component, location_mm, stub_end_mm}]: the
        first segment from each connection point (a line ending within stub_tolerance_mm of the
        stub end) is the Routing stub: dropped, the branch starts at the stub end.
    fan_out: the fan_out entries the route was drawn with ([{connector, ...}]): the branches from
        the stub ends of a fanned connector to the next node are its legs: dropped, and the node
        where they all meet becomes the entry's join (unless it has one, or converge). Legs that
        do not meet at one node are kept as paths and the entry is left out.
    Paths are listed from the stub ends / fan joins outward, each oriented away from them (a
    branch starts where the bundle it continues ends), as route_path draws them in order.
    Returns {plan {fan_out, paths [{name, points, bend_radii}]}, nodes, split (lines split at a
    branch start), dropped {stubs, fan_legs},
    joins {connector: [x,y,z]}, problems [{sketch | stub | fan | path, problem}]}."""
    problems: list = []
    raw: list = []
    for sk in sketches:
        if isinstance(sk, dict):
            pcs, probs = segments_of(sk)
            raw += pcs
            problems += probs
    nodes = _Nodes(tol)
    pieces = []
    for pc in raw:
        a, b = nodes.id(pc["s"]), nodes.id(pc["e"])
        if a == b:
            continue
        pieces.append(dict(pc, a=a, b=b))
    # A segment end lying on another line's interior (a branch drawn from partway along a leg):
    # split that line there, so every branch point is a node.
    degree: dict = {}
    for pc in pieces:
        degree[pc["a"]] = degree.get(pc["a"], 0) + 1
        degree[pc["b"]] = degree.get(pc["b"], 0) + 1
    t_splits = 0
    for n in [n for n, d in degree.items() if d == 1]:
        q = nodes.points[n]
        for k, pc in enumerate(pieces):
            if pc["c"] is not None or n in (pc["a"], pc["b"]):
                continue
            d, st, _ = am.project_on_polyline([pc["s"], pc["e"]], q)
            if d > tol or st <= tol or st >= am.norm(am.sub(pc["e"], pc["s"])) - tol:
                continue
            pieces.append(dict(pc, s=list(q), a=n))
            pieces[k] = dict(pc, e=list(q), b=n)
            t_splits += 1
            break
    adj: dict = {}
    for k, pc in enumerate(pieces):
        adj.setdefault(pc["a"], []).append(k)
        adj.setdefault(pc["b"], []).append(k)

    stubs = [s for s in stubs or [] if isinstance(s, dict)]
    stub_at: dict = {}  # node of a connection point -> stub
    for s in stubs:
        loc = _pt(s.get("location_mm"))
        if loc is None:
            continue
        n = nodes.find([v / 1000.0 for v in loc], max(tol, stub_tolerance_mm / 1000.0))
        if n is None:
            problems.append(
                {
                    "stub": str(s.get("end")),
                    "problem": (
                        "connection point not on the sketch (stub detached: the connector moved?)"
                    ),
                }
            )
            continue
        stub_at[n] = s

    def stop(n: int) -> bool:
        return len(adj.get(n, ())) != 2 or n in stub_at

    used: set = set()
    chains: list = []

    def walk(n: int, k: int) -> list:
        seq, cur = [], n
        while True:
            pc = pieces[k]
            pc = pc if pc["a"] == cur else _flip(pc)
            seq.append(pc)
            used.add(k)
            cur = pc["b"]
            if stop(cur):
                return seq
            nxt = [j for j in adj[cur] if j not in used]
            if not nxt:
                return seq
            k = nxt[0]

    for n in range(len(nodes.points)):
        if n in adj and stop(n):
            for k in adj[n]:
                if k not in used:
                    chains.append(walk(n, k))
    for k in range(len(pieces)):
        if k not in used:
            seq = walk(pieces[k]["a"], k)
            problems.append(
                {
                    "sketch": seq[0]["sketch"],
                    "problem": (
                        "a closed loop of segments (no node on it): route_path refuses cycles"
                    ),
                }
            )
            chains.append(seq)

    # Stubs: drop the segment from each connection point to its stub end.
    def is_stub(pc: dict, s: dict, at_start: bool) -> bool:
        se = _pt(s.get("stub_end_mm"))
        if pc["c"] is not None or se is None:
            return False
        far = pc["e"] if at_start else pc["s"]
        return (
            am.norm(am.sub(far, [v / 1000.0 for v in se])) * 1000.0 <= stub_tolerance_mm
        )

    dropped_stubs = 0
    anchors: list = []  # stub end nodes
    stub_of_chain: dict = {}  # kept chain index -> stub at its start
    kept: list = []
    for seq in chains:
        s0, s1 = stub_at.get(seq[0]["a"]), stub_at.get(seq[-1]["b"])
        if s1 is not None and s0 is None:  # put the stub first
            seq = [_flip(pc) for pc in reversed(seq)]
            s0, s1 = s1, None
        first = None
        for s, at_start in ((s0, True), (s1, False)):
            if s is None or not seq:
                continue
            if not is_stub(seq[0] if at_start else seq[-1], s, at_start):
                problems.append(
                    {
                        "stub": str(s.get("end")),
                        "problem": (
                            "the first segment from the connection point does not end at the stub end: kept"
                        ),
                    }
                )
                continue
            dropped_stubs += 1
            anchors.append(seq[0]["b"] if at_start else seq[-1]["a"])
            seq = seq[1:] if at_start else seq[:-1]
            if at_start:
                first = s
        if seq:
            if first is not None:
                stub_of_chain[len(kept)] = first
            kept.append(seq)

    # Fan legs: chains from a fanned connector's stub ends to the next node.
    fans_out, joins, dropped_legs = [], {}, 0
    drop: set = set()
    for f in fan_out or []:
        if not isinstance(f, dict):
            continue
        conn = str(f.get("connector") or "")
        legs = [
            ci
            for ci, s in stub_of_chain.items()
            if _same_instance(str(s.get("component") or ""), conn)
        ]
        if len(legs) < 2:
            problems.append(
                {
                    "fan": conn,
                    "problem": (
                        f"{len(legs)} leg(s) found from its stub ends (needs 2+): fan entry left out, "
                        "its geometry kept as paths"
                    ),
                }
            )
            continue
        ends = {kept[ci][-1]["b"] for ci in legs}
        if len(ends) != 1:
            problems.append(
                {
                    "fan": conn,
                    "problem": (
                        f"its {len(legs)} legs end at {len(ends)} different nodes: fan entry left out, "
                        "the legs kept as paths"
                    ),
                }
            )
            continue
        join = nodes.points[ends.pop()]
        drop.update(legs)
        dropped_legs += len(legs)
        entry = dict(f)
        if "join" not in entry and not entry.get("converge"):
            entry["join"] = [round(v, 7) for v in join]
        joins[conn] = [round(v, 7) for v in join]
        fans_out.append(entry)

    rest = [(ci, seq) for ci, seq in enumerate(kept) if ci not in drop]
    # Order: outward from the anchors (stub ends, fan joins), each path oriented away from them.
    for j in joins.values():
        n = nodes.find(j, tol * 2)
        if n is not None:
            anchors.append(n)
    by_node: dict = {}
    for idx, (_, seq) in enumerate(rest):
        by_node.setdefault(seq[0]["a"], []).append(idx)
        by_node.setdefault(seq[-1]["b"], []).append(idx)
    order: list = []
    done: set = set()
    queue = list(dict.fromkeys(anchors))
    seen_nodes = set(queue)
    while len(done) < len(rest):
        if not queue:
            # an unreached part: start at a free end of it (or anywhere on a loop)
            left = [i for i in range(len(rest)) if i not in done]
            leaf = next(
                (i for i in left if len(by_node[rest[i][1][0]["a"]]) == 1), left[0]
            )
            if stubs:
                problems.append(
                    {
                        "path": f"{prefix}{len(order) + 1}",
                        "problem": ("not connected to a stub end or fan join"),
                    }
                )
            queue.append(rest[leaf][1][0]["a"])
            seen_nodes.add(queue[-1])
        u = queue.pop(0)
        for idx in by_node.get(u, []):
            if idx in done:
                continue
            done.add(idx)
            seq = rest[idx][1]
            if seq[0]["a"] != u:
                seq = [_flip(pc) for pc in reversed(seq)]
            order.append(seq)
            v = seq[-1]["b"]
            if v not in seen_nodes:
                seen_nodes.add(v)
                queue.append(v)

    paths = []
    for k, seq in enumerate(order, start=1):
        pts, radii, probs = chain_to_polyline(seq)
        pts[0] = list(nodes.points[seq[0]["a"]])
        pts[-1] = list(nodes.points[seq[-1]["b"]])
        name = f"{prefix}{k}"
        problems += [{"path": name, "problem": p} for p in probs]
        paths.append(
            {
                "name": name,
                "points": [[round(v, 7) for v in q] for q in pts],
                "bend_radii": [round(r, 7) for r in radii],
            }
        )
    plan = {"fan_out": fans_out, "paths": paths}
    if paths:
        problems += [{"path": "*", "problem": e} for e in am.validate_plan(plan)]
    return {
        "plan": plan,
        "nodes": len(nodes.points),
        "split": t_splits,
        "dropped": {"stubs": dropped_stubs, "fan_legs": dropped_legs},
        "joins": joins,
        "problems": problems,
    }


def plan_from_route_points(sketches: list, prefix: str = "b") -> dict:
    """A plan from measure_curves as_route entries without per-segment geometry: one path per
    sketch from its route_points / route_bend_radii (a branched sketch gives a route_warning and
    only its first chain: read it with include_geometry for plan_from_sketches instead).
    Returns {plan {fan_out [], paths}, problems}."""
    paths, problems = [], []
    for sk in sketches:
        if not isinstance(sk, dict):
            continue
        name = str(sk.get("name") or "?")
        pts = sk.get("route_points")
        if not isinstance(pts, list) or len(pts) < 2:
            continue
        if sk.get("route_warning"):
            problems.append({"sketch": name, "problem": str(sk["route_warning"])})
        paths.append(
            {
                "name": f"{prefix}{len(paths) + 1}",
                "points": pts,
                "bend_radii": list(sk.get("route_bend_radii") or []),
            }
        )
    return {"plan": {"fan_out": [], "paths": paths}, "problems": problems}


def free_ends_mm(plan: dict, snap_mm: float = 1.0) -> list:
    """The free ends of a plan's network (mm): nodes of assembly_math.plan_graph met by one
    piece only (a connector end of a sketch-only harness). [[x,y,z] mm, ...] in node order."""
    paths_mm = [
        {
            "name": p.get("name"),
            "points": [[v * 1000.0 for v in q] for q in p["points"]],
        }
        for p in plan.get("paths") or []
        if isinstance(p, dict) and p.get("points")
    ]
    g = am.plan_graph(paths_mm, snap_mm)
    degree: dict = {}
    for pc in g["pieces"]:
        degree[pc["a"]] = degree.get(pc["a"], 0) + 1
        degree[pc["b"]] = degree.get(pc["b"], 0) + 1
    return [g["nodes"][n] for n in sorted(degree) if degree[n] == 1]


def sketch_route_lengths(
    plan: dict,
    ends: dict | None = None,
    wires: list | None = None,
    snap_mm: float = 1.0,
    max_pairs: int = 500,
) -> dict:
    """Lengths of a sketch-only harness (create_3d_path sketches, no Routing route), connector
    to connector along the plan: each wire's length is the filleted length of the paths (and
    pieces of paths split by a branch partway along them) between its two ends.
    plan: {paths [{name, points (m), bend_radii | bend_radius}]} (plan_from_sketches).
    ends: {label: [x,y,z] m}: where the connectors meet the plan (a label 'REF.pin' or 'REF');
        default: the plan's free ends, labelled end1, end2, ... in node order.
    wires: [{name, from, to}] by those labels; default: every pair of ends (at most max_pairs).
    Returns {ends [{label, point_mm}], wires [{name, from, to, length_mm, paths, estimated}],
    junctions?, outside, problems}."""
    if ends:
        labelled = {str(k): [float(v) * 1000.0 for v in p] for k, p in ends.items()}
    else:
        labelled = {
            f"end{i}": p for i, p in enumerate(free_ends_mm(plan, snap_mm), start=1)
        }
    problems: list = []
    if wires is None:
        labels = list(labelled)
        wires = [
            {"name": f"{a}-{b}", "from": a, "to": b}
            for i, a in enumerate(labels)
            for b in labels[i + 1 :]
        ]
        if len(wires) > max_pairs:
            problems.append(
                {
                    "wire": "*",
                    "problem": (
                        f"{len(wires)} end pairs: only the first {max_pairs} measured (pass wires)"
                    ),
                }
            )
            wires = wires[:max_pairs]
    stubs = [
        {"end": k, "stub_end_mm": p, "location_mm": p} for k, p in labelled.items()
    ]
    pred = wl.predict_wire_lengths(
        plan, wires, stubs=stubs, snap_mm=snap_mm, include_stubs=False
    )
    out = {
        "ends": [
            {"label": k, "point_mm": [round(v, 3) for v in p]}
            for k, p in labelled.items()
        ],
        "wires": [
            {
                "name": w["name"],
                "from": w["from"],
                "to": w["to"],
                "length_mm": w["predicted_mm"],
                "paths": w["paths"],
                "estimated": w["estimated"],
            }
            for w in pred["wires"]
        ],
        "outside": pred["outside"],
        "problems": problems + pred["problems"],
    }
    if pred.get("junctions"):
        out["junctions"] = pred["junctions"]
    return out
