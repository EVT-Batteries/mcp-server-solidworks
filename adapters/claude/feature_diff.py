"""Feature-tree diff of two part versions (compare_parts(detail='features')).

Input: two analyze_model(features) recipes {feature_count, features:[{name, type, suppressed?,
dimensions?:[{name, value_si}], ...}], equations:[...]}. Features are matched by name (a renamed
feature shows as removed + added), dimensions by full name without the document segment
("D1@Sketch1", "D1@Boss-Extrude1" for "D1@Boss-Extrude1@Plug.Part") over the whole tree.
"""

import json

DIM_TOL = 1e-9  # value_si is rounded to 6 decimals by the server: any real change shows
_OWN_KEYS = ("name", "dimensions", "suppressed", "in_folder", "type")


def _features(recipe: dict) -> list[dict]:
    return [
        f
        for f in (recipe or {}).get("features") or []
        if isinstance(f, dict) and f.get("name")
    ]


_DOC_SUFFIXES = (".part", ".assembly")


def _dim_key(name: str) -> str:
    """The dimension's name without its document segment: 'D1@Boss-Extrude1@Plug.Part' ->
    'D1@Boss-Extrude1'. Two versions compared are two files with different names, so the full
    name of every feature dimension differs between them."""
    head, sep, last = name.rpartition("@")
    if sep and head.count("@") >= 1 and last.lower().endswith(_DOC_SUFFIXES):
        return head
    return name


def _dims(recipe: dict) -> dict:
    """Dimension name without its document segment -> (value_si, feature name)."""
    out = {}
    for f in _features(recipe):
        for d in f.get("dimensions") or []:
            if isinstance(d, dict) and d.get("name"):
                out.setdefault(_dim_key(d["name"]), (d.get("value_si"), f["name"]))
    return out


def _lcs_names(a: list[str], b: list[str]) -> set[str]:
    """Names on a longest common subsequence of a and b (the ones that kept their order)."""
    n, m = len(a), len(b)
    if n * m > 4_000_000:
        return set(a) & set(b)
    t = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            t[i][j] = (
                t[i + 1][j + 1] + 1 if a[i] == b[j] else max(t[i + 1][j], t[i][j + 1])
            )
    keep, i, j = set(), 0, 0
    while i < n and j < m:
        if a[i] == b[j]:
            keep.add(a[i])
            i += 1
            j += 1
        elif t[i + 1][j] >= t[i][j + 1]:
            i += 1
        else:
            j += 1
    return keep


def _equation_key(e) -> str:
    if isinstance(e, dict):
        return str(e.get("equation") or "")
    return str(e)


def diff_features(recipe_a: dict, recipe_b: dict) -> dict:
    """Differences B vs A (A = reference)."""
    fa, fb = _features(recipe_a), _features(recipe_b)
    by_a = {f["name"]: f for f in fa}
    by_b = {f["name"]: f for f in fb}
    added = [
        {"name": f["name"], "type": f.get("type")} for f in fb if f["name"] not in by_a
    ]
    removed = [
        {"name": f["name"], "type": f.get("type")} for f in fa if f["name"] not in by_b
    ]

    suppression, type_changed, definition = [], [], []
    for f in fa:
        g = by_b.get(f["name"])
        if g is None:
            continue
        sa, sb = bool(f.get("suppressed")), bool(g.get("suppressed"))
        if sa != sb:
            suppression.append({"name": f["name"], "a": sa, "b": sb})
        if f.get("type") != g.get("type"):
            type_changed.append(
                {"name": f["name"], "a": f.get("type"), "b": g.get("type")}
            )
        keys = sorted(
            k
            for k in (set(f) | set(g)) - set(_OWN_KEYS)
            if json.dumps(f.get(k), sort_keys=True)
            != json.dumps(g.get(k), sort_keys=True)
        )
        if keys:
            definition.append(
                {
                    "name": f["name"],
                    "keys": keys,
                    "a": {k: f.get(k) for k in keys},
                    "b": {k: g.get(k) for k in keys},
                }
            )

    common_a = [f["name"] for f in fa if f["name"] in by_b]
    common_b = [f["name"] for f in fb if f["name"] in by_a]
    in_order = _lcs_names(common_a, common_b)
    reordered = [n for n in common_b if n not in in_order]

    da, db = _dims(recipe_a), _dims(recipe_b)
    gone = {r["name"] for r in removed}
    new = {r["name"] for r in added}
    dim_changed, dim_added, dim_removed = [], [], []
    for name, (va, feat) in da.items():
        if name not in db:
            if feat not in gone:
                dim_removed.append({"name": name, "feature": feat, "a": va})
            continue
        vb = db[name][0]
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
            if abs(vb - va) > DIM_TOL:
                dim_changed.append(
                    {
                        "name": name,
                        "feature": db[name][1],
                        "a": va,
                        "b": vb,
                        "delta": round(vb - va, 9),
                    }
                )
        elif va != vb:
            dim_changed.append({"name": name, "feature": db[name][1], "a": va, "b": vb})
    for name, (vb, feat) in db.items():
        if name not in da and feat not in new:
            dim_added.append({"name": name, "feature": feat, "b": vb})

    ea = {_equation_key(e): e for e in (recipe_a or {}).get("equations") or []}
    eb = {_equation_key(e): e for e in (recipe_b or {}).get("equations") or []}
    eq_added = [k for k in eb if k not in ea]
    eq_removed = [k for k in ea if k not in eb]

    return {
        "feature_count": {"a": len(fa), "b": len(fb)},
        "added": added,
        "removed": removed,
        "suppression_changed": suppression,
        "type_changed": type_changed,
        "definition_changed": definition,
        "reordered": reordered,
        "dimensions_changed": dim_changed,
        "dimensions_added": dim_added,
        "dimensions_removed": dim_removed,
        "equations_added": eq_added,
        "equations_removed": eq_removed,
    }


def format_feature_diff(d: dict, cap: int = 30) -> str:
    """Text block for compare_parts: one count line, then one line per non-empty list."""
    keys = (
        "added",
        "removed",
        "suppression_changed",
        "type_changed",
        "definition_changed",
        "reordered",
        "dimensions_changed",
        "dimensions_added",
        "dimensions_removed",
        "equations_added",
        "equations_removed",
    )
    fc = d["feature_count"]
    head = f"features: A={fc['a']} B={fc['b']} " + " ".join(
        f"{k}={len(d[k])}" for k in keys
    )
    if not any(d[k] for k in keys):
        return (
            head
            + " | feature trees IDENTICAL (names, types, suppression, dimensions, equations)"
        )
    lines = [head]
    for k in keys:
        items = d[k]
        if not items:
            continue
        shown = items[:cap]
        more = f" (+{len(items) - cap} more)" if len(items) > cap else ""
        lines.append(f"  {k}: {json.dumps(shown, separators=(',', ':'))}{more}")
    return "\n".join(lines)
