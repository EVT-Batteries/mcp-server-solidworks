"""Harness drawing bundle lengths from a routed SOLIDWORKS Routing route.

A harness drawing (a 2D layout tree) gives each wire the sum of the bundles it passes. To make
every drawn wire equal its routed cut length, each drawn bundle needs one length. This module
derives those lengths from a `routing_status(route=...)` payload (wires with their cut length and
route segment ids, segments with their length) and the drawing's bundles:

1. exact_set: route segments are grouped by the set of wires through them (a wire's own
   single-wire segments at each end of its segment list are its connector end leg: stub +
   fan-out leg, kept apart; a wire alone along its whole route has no legs, its run is the
   group {wire}). A drawn bundle whose wire set equals one group's set takes the group's
   summed length.
2. end_leg: a drawn bundle whose wire set equals all the wires of one connector is that
   connector's end bundle: it also takes the mean end leg of those wires at that connector.
   A single-wire end bundle without a group takes the wire's own run (leg) alone.
3. lsq: every other bundle is solved by least squares over the wires (sum of a wire's bundles =
   its routed length, minus the bundles already fixed by 1-2), with a weak prior toward a
   segment estimate (groups sharing its wire set split equally, unclaimed groups given to the
   bundle(s) with the most similar wire set, plus end legs) so an under-determined system still
   gives sensible values.

Pure functions, offline-testable; `route_bundle_lengths` fetches the payload through an injected
`call(tool, params) -> payload dict`.
"""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

_TOL = 1e-9


# ---------------------------------------------------------------------------
# Small dense linear algebra (no numpy dependency).
# ---------------------------------------------------------------------------
def matrix_rank(rows: list[list[float]], tol: float = 1e-9) -> int:
    """Rank of a dense matrix by Gaussian elimination with partial pivoting."""
    m = [list(r) for r in rows if r]
    if not m:
        return 0
    n_cols = len(m[0])
    rank = 0
    for col in range(n_cols):
        piv = max(range(rank, len(m)), key=lambda i: abs(m[i][col]), default=None)
        if piv is None or abs(m[piv][col]) <= tol:
            continue
        m[rank], m[piv] = m[piv], m[rank]
        p = m[rank][col]
        for i in range(len(m)):
            if i != rank and abs(m[i][col]) > tol:
                f = m[i][col] / p
                m[i] = [a - f * b for a, b in zip(m[i], m[rank])]
        rank += 1
        if rank == len(m):
            break
    return rank


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Solve a square, non-singular system (Gauss-Jordan, partial pivoting)."""
    n = len(b)
    m = [list(a[i]) + [b[i]] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda i: abs(m[i][col]))
        if abs(m[piv][col]) <= 1e-14:
            raise ValueError("singular system")
        m[col], m[piv] = m[piv], m[col]
        p = m[col][col]
        m[col] = [v / p for v in m[col]]
        for i in range(n):
            if i != col and m[i][col] != 0.0:
                f = m[i][col]
                m[i] = [x - f * y for x, y in zip(m[i], m[col])]
    return [m[i][n] for i in range(n)]


def least_squares(
    rows: list[list[float]],
    rhs: list[float],
    prior: list[float | None],
    prior_weight: float,
) -> list[float]:
    """min |A x - b|^2 + prior_weight^2 * sum_j |x_j - p_j|^2 (over j with a prior p_j).

    A tiny ridge (toward the prior, else 0) keeps an under-determined system solvable."""
    n = len(prior)
    ata = [[0.0] * n for _ in range(n)]
    atb = [0.0] * n
    for r, y in zip(rows, rhs):
        nz = [(j, v) for j, v in enumerate(r) if v]
        for j, vj in nz:
            atb[j] += vj * y
            for k, vk in nz:
                ata[j][k] += vj * vk
    w2 = prior_weight * prior_weight
    scale = max(1.0, max((ata[j][j] for j in range(n)), default=1.0))
    ridge = 1e-9 * scale
    for j in range(n):
        p = prior[j]
        if p is not None and w2 > 0:
            ata[j][j] += w2
            atb[j] += w2 * p
        ata[j][j] += ridge
        atb[j] += ridge * (p if p is not None else 0.0)
    return _solve(ata, atb)


# ---------------------------------------------------------------------------
# Input normalisation.
# ---------------------------------------------------------------------------
def _route_of(route_status: Mapping) -> Mapping:
    """The route object of a routing_status payload ({route: {...}}) or the route itself."""
    r = route_status.get("route") if isinstance(route_status, Mapping) else None
    if isinstance(r, Mapping) and ("wires" in r or "segments" in r):
        return r
    return route_status


def _ref(end: str) -> str:
    end = str(end or "")
    dot = end.rfind(".")
    return end[:dot] if dot > 0 else end


def normalize_bundles(
    bundles: Mapping | str,
) -> tuple[dict[str, list[str]], dict[str, tuple[str, str]]]:
    """{name: [wires]} and {name: (end1, end2)} from the accepted bundle forms.

    Each value is either a list of wire names (membership only) or a dict
    {"wires": [...], "ends": [end1, end2]} (ends: the bundle's end point names in the drawn tree,
    e.g. connection points or connector references; used for the path check only)."""
    if isinstance(bundles, str):
        bundles = json.loads(bundles) if bundles.strip() else {}
    if not isinstance(bundles, Mapping):
        raise TypeError("bundles must be a JSON object {bundle: [wires]}")
    members: dict[str, list[str]] = {}
    ends: dict[str, tuple[str, str]] = {}
    for name, val in bundles.items():
        if isinstance(val, Mapping):
            wires = val.get("wires") or []
            e = val.get("ends")
            if isinstance(e, (list, tuple)) and len(e) == 2 and all(e):
                ends[str(name)] = (str(e[0]), str(e[1]))
        else:
            wires = val or []
        if isinstance(wires, str) or not isinstance(wires, Iterable):
            raise TypeError(f"bundle {name}: wires must be a list of wire names")
        members[str(name)] = [str(w) for w in wires]
    return members, ends


def normalize_terminations(terminations: Mapping | str | None) -> dict[str, dict]:
    """routing_status terminations: {"REF.pin" | "REF" | "*": mm | {allowance_mm, ...}}."""
    if terminations is None:
        return {}
    if isinstance(terminations, str):
        terminations = json.loads(terminations) if terminations.strip() else {}
    out: dict[str, dict] = {}
    for k, v in terminations.items():
        out[str(k)] = dict(v) if isinstance(v, Mapping) else {"allowance_mm": float(v)}
    return out


def termination_for(terms: Mapping[str, dict], end: str) -> dict | None:
    """Most specific entry for a wire end 'REF.pin': 'REF.pin', then 'REF', then '*'."""
    if not end:
        return None
    lower = {k.lower(): v for k, v in terms.items()}
    for key in (end, _ref(end), "*"):
        if key.lower() in lower:
            return lower[key.lower()]
    return None


# ---------------------------------------------------------------------------
# Path check (only with bundle ends).
# ---------------------------------------------------------------------------
def _path_problem(
    wire_bundles: list[str],
    ends: Mapping[str, tuple[str, str]],
    refs: tuple[str, str],
    all_nodes: set[str],
) -> str | None:
    """Why the wire's bundles are not one simple path between its connectors, or None."""
    adj: dict[str, list[str]] = defaultdict(list)
    for b in wire_bundles:
        u, v = ends[b]
        adj[u].append(v)
        adj[v].append(u)
    nodes = list(adj)
    seen = {nodes[0]}
    stack = [nodes[0]]
    while stack:
        for m in adj[stack.pop()]:
            if m not in seen:
                seen.add(m)
                stack.append(m)
    if len(seen) != len(nodes):
        return "bundles are not connected"
    if len(wire_bundles) != len(nodes) - 1 or any(len(x) > 2 for x in adj.values()):
        return "bundles do not form a single path (branch or loop)"
    tips = {n for n, x in adj.items() if len(x) == 1}
    lower_nodes = {n.lower() for n in all_nodes}
    want = {r for r in refs if r and r.lower() in lower_nodes}
    tips_l = {t.lower() for t in tips}
    missing = [r for r in want if r.lower() not in tips_l]
    if missing:
        return f"path ends at {sorted(tips)}, not at connector(s) {sorted(missing)}"
    return None


# ---------------------------------------------------------------------------
# Main solver.
# ---------------------------------------------------------------------------
def _r(x: float | None) -> float | None:
    return None if x is None else round(x + 0.0, 2)


AUTO_REFIT_MM = 1.0


def solve_bundle_lengths(
    route_status: Mapping,
    bundles: Mapping | str,
    terminations: Mapping | str | None = None,
    prior_weight: float = 0.05,
    min_mm: float = 3.0,
    exclude_wires: Iterable[str] | None = None,
    fit_total: bool = False,
    refit_exact: bool | None = None,
) -> dict:
    """Solve the bundle lengths; refit_exact None (default) chooses automatically.

    Auto: exact_set / end_leg bundles stay fixed at their segment length, unless that leaves a
    wire residual over AUTO_REFIT_MM while the wire lengths alone determine every bundle
    (rank == unknowns); then every bundle is re-solved by least squares (segment lengths as
    priors) and `refit` says so. Fixed bundles keep under-determined systems sensible; the
    refit fixes routes with a segment no drawn bundle matches (e.g. a short single-wire leg
    between two 3D joins that the drawn tree merges into one breakout)."""
    args = (
        route_status,
        bundles,
        terminations,
        prior_weight,
        min_mm,
        exclude_wires,
        fit_total,
    )
    if refit_exact is not None:
        res = _solve_bundle_lengths(*args, refit_exact=bool(refit_exact))
        res["refit"] = "all" if refit_exact else "none"
        return res
    res = _solve_bundle_lengths(*args, refit_exact=False)
    res["refit"] = "none"
    worst = res.get("max_residual_mm") or 0.0
    if worst > AUTO_REFIT_MM and res.get("rank") == res.get("unknowns"):
        alt = _solve_bundle_lengths(*args, refit_exact=True)
        if (alt.get("max_residual_mm") or 0.0) < worst:
            alt["refit"] = (
                f"auto: fixed exact bundles left {worst} mm; all bundles re-solved"
            )
            return alt
    return res


def _solve_bundle_lengths(
    route_status: Mapping,
    bundles: Mapping | str,
    terminations: Mapping | str | None = None,
    prior_weight: float = 0.05,
    min_mm: float = 3.0,
    exclude_wires: Iterable[str] | None = None,
    fit_total: bool = False,
    refit_exact: bool = False,
) -> dict:
    """One length per drawn bundle so that each wire's bundles sum to its routed length.

    route_status: a routing_status(route=...) payload ({route: {wires, segments}}) or its route
        object. wires: name, from / to 'REF.pin', cut_length_mm, segments [ids, from -> to],
        errors, total_cut_length_mm; segments: id, length_mm.
    bundles: {bundle: [wires]} (membership: a wire passes every bundle listing it) or
        {bundle: {"wires": [...], "ends": [end1, end2]}} (ends enable the path check).
    terminations: as routing_status takes them; adds per-wire allowances and
        total_cut_length_mm. fit_total=True fits total cut lengths instead of route lengths
        (the connector end bundles then also carry the mean allowance).
    prior_weight: weight of the prior rows (wire rows weigh 1); 0 = no prior.
    min_mm: bundles shorter than this are warned about (not clamped).
    exclude_wires: wires left out of the fit (still reported with their residual).
    refit_exact: also re-solve exact_set / end_leg bundles by least squares (their segment
        length becomes their prior) instead of keeping them fixed.
    Lengths in mm."""
    route = _route_of(route_status)
    members, ends = normalize_bundles(bundles)
    terms = normalize_terminations(terminations)
    excluded = {str(w) for w in (exclude_wires or [])}
    warnings: list[str] = []

    # --- wires ------------------------------------------------------------
    raw_wires = [w for w in route.get("wires") or [] if isinstance(w, Mapping)]
    wires: dict[str, dict] = {}
    unrouted: list[str] = []
    for w in raw_wires:
        name = str(w.get("name") or "")
        if not name:
            continue
        cut = w.get("cut_length_mm")
        errs = [str(e) for e in w.get("errors") or []]
        if cut is None or float(cut) <= 0 or "not_routed" in errs:
            unrouted.append(name)
            continue
        info = {
            "name": name,
            "from": str(w.get("from") or ""),
            "to": str(w.get("to") or ""),
            "cut": float(cut),
            "segments": [int(s) for s in w.get("segments") or []],
            "total": w.get("total_cut_length_mm"),
            "errors": errs,
        }
        wires[name] = info
    if unrouted:
        warnings.append(f"unrouted wires left out: {', '.join(unrouted)}")

    terminations_missing: list[str] = []
    for info in wires.values():
        if not terms:
            info["allow"] = None
            continue
        tf = termination_for(terms, info["from"])
        tt = termination_for(terms, info["to"])
        if tf is None or tt is None:
            terminations_missing.append(info["name"])
            info["allow"] = None
            info["total"] = None
            continue
        a = float(tf.get("allowance_mm") or 0.0)
        b = float(tt.get("allowance_mm") or 0.0)
        info["allow"] = (a, b)
        info["total"] = info["cut"] + a + b
    if terminations_missing:
        warnings.append(
            f"wires with an end lacking a termination: {', '.join(terminations_missing)}"
        )

    def target(info: dict) -> float:
        if fit_total and info.get("total") is not None:
            return float(info["total"])
        return info["cut"]

    if fit_total:
        no_total = [n for n, i in wires.items() if i.get("total") is None]
        if no_total:
            warnings.append(
                f"fit_total: no total cut length, cut length fitted: {', '.join(no_total)}"
            )

    fitted = [n for n in wires if n not in excluded]
    fitted_set = set(fitted)
    unknown_ex = sorted(excluded - set(wires))
    if unknown_ex:
        warnings.append(
            f"exclude_wires not routed in the route: {', '.join(unknown_ex)}"
        )

    # --- bundle membership ------------------------------------------------
    bundle_names = list(members)
    bset: dict[str, frozenset[str]] = {}
    for b in bundle_names:
        listed = members[b]
        not_in_route = [w for w in listed if w not in wires and w not in unrouted]
        if not_in_route:
            warnings.append(
                f"bundle {b} lists wires not in the route: {', '.join(not_in_route)}"
            )
        bset[b] = frozenset(w for w in listed if w in fitted_set)
    empty = [b for b in bundle_names if not bset[b]]
    if empty:
        warnings.append(
            f"bundles with no routed wire (length not set): {', '.join(empty)}"
        )
    path_of: dict[str, list[str]] = {
        n: [b for b in bundle_names if n in bset[b]] for n in wires
    }
    loose = [n for n in fitted if not path_of[n]]
    if loose:
        warnings.append(f"wires in no bundle: {', '.join(loose)}")
    active = [b for b in bundle_names if bset[b]]

    # --- segments: wire sets, end legs, groups --------------------------
    seg_len: dict[int, float] = {}
    for s in route.get("segments") or []:
        if isinstance(s, Mapping) and s.get("id") is not None:
            seg_len[int(s["id"])] = float(s.get("length_mm") or 0.0)
    has_segments = bool(seg_len) and any(i["segments"] for i in wires.values())
    if not has_segments:
        warnings.append(
            "route has no segment data (routing_status lists segments only for routes routed "
            "in this session): lengths from the wire lengths alone"
        )
    missing_ids = sorted(
        {s for i in wires.values() for s in i["segments"] if s not in seg_len}
    )
    if has_segments and missing_ids:
        warnings.append(
            f"wire segment ids without a length (taken as 0): {missing_ids}"
        )

    seg_wires: dict[int, set[str]] = defaultdict(set)
    for n, i in wires.items():
        for s in i["segments"]:
            seg_wires[s].add(n)

    # end legs: a wire's own single-wire segments at each end of its list.
    leg: dict[tuple[str, str], float] = {}  # (wire, "from"|"to") -> mm
    leg_segs: set[int] = set()
    if has_segments:
        for n, i in wires.items():
            ss = i["segments"]
            k = 0
            while k < len(ss) and seg_wires[ss[k]] == {n}:
                k += 1
            if k == len(ss):  # a wire alone all the way: its run is one group, no legs
                k = 0
                ss = []
            j = len(ss)
            while j > k and seg_wires[ss[j - 1]] == {n}:
                j -= 1
            leg[(n, "from")] = sum(seg_len.get(s, 0.0) for s in ss[:k])
            leg[(n, "to")] = sum(seg_len.get(s, 0.0) for s in ss[j:])
            leg_segs.update(ss[:k])
            leg_segs.update(ss[j:])

    groups: dict[frozenset[str], float] = defaultdict(float)
    for s, ws in seg_wires.items():
        if s in leg_segs or not has_segments:
            continue
        key = frozenset(ws & fitted_set)
        if key:
            groups[key] += seg_len.get(s, 0.0)

    # connectors: fitted wires per connector reference, and the mean leg there.
    conn_wires: dict[str, set[str]] = defaultdict(set)
    conn_end: dict[tuple[str, str], str] = {}  # (wire, ref) -> "from"/"to"
    for n in fitted:
        i = wires[n]
        for side in ("from", "to"):
            ref = _ref(i[side])
            if ref:
                conn_wires[ref].add(n)
                conn_end.setdefault((n, ref), side)

    def mean_leg(ref: str, ws: frozenset[str]) -> float:
        vals = []
        for n in ws:
            side = conn_end[(n, ref)]
            v = leg.get((n, side), 0.0)
            allow = wires[n].get("allow")
            if fit_total and allow is not None:
                v += allow[0] if side == "from" else allow[1]
            vals.append(v)
        return sum(vals) / len(vals) if vals else 0.0

    sharing: dict[frozenset[str], list[str]] = defaultdict(list)
    for b in active:
        sharing[bset[b]].append(b)
    for s, bs in sharing.items():
        if len(bs) > 1:
            warnings.append(
                f"bundles {', '.join(bs)} carry the same wires: the route does not fix their "
                "split (least squares with an equal-split prior)"
            )

    end_refs: dict[str, list[str]] = {
        b: sorted(r for r, ws in conn_wires.items() if frozenset(ws) == bset[b])
        for b in active
    }
    estimate: dict[str, float] = {}
    source: dict[str, str] = {}
    legs_out: dict[str, dict[str, float]] = {}
    prior: dict[str, float] = {}
    if has_segments:
        for b in active:
            k = len(sharing[bset[b]])
            legs = {r: mean_leg(r, bset[b]) for r in end_refs[b]}
            if legs:
                legs_out[b] = {r: _r(v) for r, v in legs.items()}
            base = groups.get(bset[b])
            exact = k == 1 and (base is not None or (len(bset[b]) == 1 and legs))
            if exact:
                estimate[b] = (base or 0.0) + sum(legs.values())
                source[b] = "end_leg" if legs else "exact_set"
            else:
                prior[b] = ((base or 0.0) + sum(legs.values())) / k
        # unclaimed groups -> most similar non-exact bundle(s) (Jaccard), as a prior only.
        claimed = {bset[b] for b in active}
        open_b = [b for b in active if b not in estimate]
        for gset, glen in groups.items():
            if gset in claimed:
                continue
            best, score = [], 0.0
            for b in open_b:
                sim = len(gset & bset[b]) / len(gset | bset[b])
                if sim > score + _TOL:
                    best, score = [b], sim
                elif sim > 0 and abs(sim - score) <= _TOL:
                    best.append(b)
            if not best:
                warnings.append(
                    f"route segments carrying {sorted(gset)} ({glen:.1f} mm) match no open "
                    "bundle"
                )
                continue
            for b in best:
                prior[b] = prior.get(b, 0.0) + glen / len(best)

    # --- least squares for the rest ----------------------------------------
    fixed = {} if refit_exact else dict(estimate)
    if refit_exact:
        for b, v in estimate.items():
            prior[b] = v
    unknowns = [b for b in active if b not in fixed]
    lengths: dict[str, float] = dict(fixed)
    fit_wires = [n for n in fitted if path_of[n]]
    undetermined: list[str] = []
    if unknowns:
        col = {b: j for j, b in enumerate(unknowns)}
        rows, rhs = [], []
        for n in fit_wires:
            r = [0.0] * len(unknowns)
            rest = target(wires[n])
            for b in path_of[n]:
                if b in col:
                    r[col[b]] = 1.0
                else:
                    rest -= fixed[b]
            if any(r):
                rows.append(r)
                rhs.append(rest)
        pri = [prior.get(b) for b in unknowns]
        x = least_squares(rows, rhs, pri, prior_weight)
        for b, v in zip(unknowns, x):
            lengths[b] = v
            source[b] = "lsq"
        rk = matrix_rank(rows)
        if rk < len(unknowns):
            for j, b in enumerate(unknowns):
                e = [0.0] * len(unknowns)
                e[j] = 1.0
                if matrix_rank(rows + [e]) > rk:
                    undetermined.append(b)
            if undetermined:
                no_prior = [
                    b for b in undetermined if prior.get(b) is None or prior_weight <= 0
                ]
                msg = (
                    f"under-determined: rank {rk} of {len(unknowns)} least-squares bundles; "
                    f"{', '.join(undetermined)} rest on the prior"
                )
                if no_prior:
                    msg += f" (no prior: {', '.join(no_prior)}, arbitrary split)"
                warnings.append(msg)

    full_rows = [[1.0 if n in bset[b] else 0.0 for b in active] for n in fit_wires]
    rank = matrix_rank(full_rows)

    # --- report -----------------------------------------------------------
    out_bundles = []
    for b in bundle_names:
        L = lengths.get(b)
        entry: dict = {
            "name": b,
            "length_mm": _r(L),
            "source": source.get(b, "no_wire") if bset[b] else "no_wire",
            "wires": sorted(bset[b]),
        }
        if b in legs_out:
            entry["end_legs_mm"] = legs_out[b]
        if b in estimate and source.get(b) == "lsq":
            entry["segment_estimate_mm"] = _r(estimate[b])
        elif b in prior and b not in estimate:
            entry["prior_mm"] = _r(prior[b])
        if b in undetermined:
            entry["undetermined"] = True
        out_bundles.append(entry)
        if L is not None:
            if L < 0:
                warnings.append(f"bundle {b} has a negative length ({L:.1f} mm)")
            elif L < min_mm:
                warnings.append(
                    f"bundle {b} is shorter than {min_mm:g} mm ({L:.1f} mm)"
                )

    all_nodes = {e for pair in ends.values() for e in pair}
    path_checked = 0
    out_wires = []
    max_res = 0.0
    for n, i in wires.items():
        bs = path_of[n]
        s = sum(lengths.get(b, 0.0) for b in bs)
        tgt = target(i)
        res = s - tgt
        we: dict = {
            "name": n,
            "from": i["from"],
            "to": i["to"],
            "routed_mm": _r(i["cut"]),
            "sum_of_bundles_mm": _r(s),
            "residual_mm": _r(res),
            "bundles": bs,
        }
        if fit_total:
            we["target_mm"] = _r(tgt)
        if has_segments and i["segments"]:
            we["segments_mm"] = _r(sum(seg_len.get(x, 0.0) for x in i["segments"]))
        if i.get("allow") is not None:
            we["allowance_from_mm"] = _r(i["allow"][0])
            we["allowance_to_mm"] = _r(i["allow"][1])
        if i.get("total") is not None:
            we["total_cut_length_mm"] = _r(float(i["total"]))
        if n in excluded:
            we["excluded"] = True
        elif bs:
            max_res = max(max_res, abs(res))
        if bs and all(b in ends for b in bs):
            path_checked += 1
            why = _path_problem(bs, ends, (_ref(i["from"]), _ref(i["to"])), all_nodes)
            if why:
                warnings.append(f"wire {n}: {why} ({', '.join(bs)})")
        out_wires.append(we)

    result: dict = {
        "route": route.get("component"),
        "bundles": out_bundles,
        "rank": rank,
        "unknowns": len(active),
        "lsq_unknowns": len(unknowns),
        "wires": out_wires,
        "max_residual_mm": _r(max_res),
        "path_check": (
            f"{path_checked} wires checked"
            if path_checked
            else "not checked (bundles given as membership only, no ends)"
        ),
        "warnings": warnings,
    }
    if rank < len(active):
        result["note"] = (
            f"wire lengths alone fix rank {rank} of {len(active)} bundles; the rest come from "
            "the route segments (exact_set / end_leg) or the prior"
        )
    if terminations_missing:
        result["terminations_missing"] = terminations_missing
    return result


def write_bundle_csv(result: Mapping, csv_path: str | Path, note: str = "") -> int:
    """Write the bundle and wire tables of a solve_bundle_lengths result to one CSV (UTF-8).

    Columns: Kind (bundle | wire), Name, Length_mm, Source, Wires_or_Bundles, Routed_mm,
    SumOfBundles_mm, Residual_mm, TotalCutLength_mm. Returns the number of data rows."""
    path = Path(csv_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8", newline="") as f:
        if note:
            f.write(f"# {note}\n")
        wr = csv.writer(f)
        wr.writerow(
            [
                "Kind",
                "Name",
                "Length_mm",
                "Source",
                "Wires_or_Bundles",
                "Routed_mm",
                "SumOfBundles_mm",
                "Residual_mm",
                "TotalCutLength_mm",
            ]
        )
        for b in result.get("bundles") or []:
            wr.writerow(
                ["bundle", b["name"], b.get("length_mm"), b.get("source"),
                 " ".join(b.get("wires") or []), "", "", "", ""]
            )  # fmt: skip
            n += 1
        for w in result.get("wires") or []:
            wr.writerow(
                ["wire", w["name"], "", "excluded" if w.get("excluded") else "",
                 " ".join(w.get("bundles") or []), w.get("routed_mm"),
                 w.get("sum_of_bundles_mm"), w.get("residual_mm"),
                 w.get("total_cut_length_mm", "")]
            )  # fmt: skip
            n += 1
    return n


def route_bundle_lengths(
    call: Callable[[str, dict], dict],
    route: str,
    bundles: Mapping | str,
    terminations: Mapping | str | None = None,
    prior_weight: float = 0.05,
    min_mm: float = 3.0,
    csv_path: str = "",
    exclude_wires: Iterable[str] | None = None,
    fit_total: bool = False,
    refit_exact: bool | None = None,
    csv_note: str = "",
) -> dict:
    """Read the route with `call("routing_status", {...})` (returns the payload dict) and solve.

    Terminations are passed to routing_status too, so the payload carries its own totals."""
    if not str(route).strip():
        raise ValueError("route is required (a route sub-assembly instance)")
    params: dict = {"route": route, "verbose": False}
    terms = normalize_terminations(terminations)
    if terms:
        params["terminations"] = json.dumps(terms)
    payload = call("routing_status", params)
    result = solve_bundle_lengths(
        payload,
        bundles,
        terms or None,
        prior_weight=prior_weight,
        min_mm=min_mm,
        exclude_wires=exclude_wires,
        fit_total=fit_total,
        refit_exact=refit_exact,
    )
    if csv_path.strip():
        result["csv"] = {
            "path": csv_path,
            "rows": write_bundle_csv(result, csv_path, csv_note),
        }
    return result
