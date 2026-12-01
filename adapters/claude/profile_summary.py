"""Summarise SolidPilot profile files (profiler.py, SOLIDPILOT_PROFILE=1): per tool, per
execution-server call, per phase, per tally and per adapter step, the count, total, p50 and max.

    python profile_summary.py [FILE_OR_DIR ...] [--top N] [--tool NAME] [--json]

Without a path: the newest profile_*.jsonl of SOLIDPILOT_PROFILE_DIR (default
<TEMP>/solidpilot_profile); a directory = every profile_*.jsonl in it. Standard library only.

Reading the tables:
  tool calls       one row per MCP tool: wall time, of which the execution server worked (exec),
                   waited for its SolidWorks worker (queue), and the rest (adapter: HTTP, JSON,
                   adapter-side computing such as an offline grid probe).
  server calls     one row per execution-server tool (a composite such as route_follow makes many).
  phases           one row per phase path of a server call; total includes the phases under it,
                   self is what it spent itself. '(unattributed)' = time outside every phase.
  tallies          per-item costs of a loop, summed by the server (count, total, max of one item).
  adapter steps    a composite tool's own steps (the same numbers as its timings_s).
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
from collections import defaultdict
from pathlib import Path


def default_dir() -> Path:
    return Path(
        os.getenv("SOLIDPILOT_PROFILE_DIR")
        or Path(tempfile.gettempdir()) / "solidpilot_profile"
    )


def find_files(paths: list[str]) -> list[Path]:
    """The profile files named by `paths` (files, or directories of profile_*.jsonl); none given
    = the newest file of the default directory."""
    if not paths:
        files = sorted(
            default_dir().glob("profile_*.jsonl"), key=lambda p: p.stat().st_mtime
        )
        return files[-1:]
    out: list[Path] = []
    for raw in paths:
        p = Path(raw)
        out.extend(sorted(p.glob("profile_*.jsonl")) if p.is_dir() else [p])
    return out


def read_records(files: list[Path]) -> tuple[list[dict], int]:
    """(records, lines that were not a JSON object: a line cut by a crash is skipped)."""
    records: list[dict] = []
    bad = 0
    for f in files:
        with f.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    bad += 1
                    continue
                if isinstance(rec, dict):
                    records.append(rec)
                else:
                    bad += 1
    return records, bad


class Stat:
    """Durations (ms) of one row."""

    def __init__(self) -> None:
        self.values: list[float] = []
        self.self_ms = 0.0
        self.items = 0
        self.errors = 0
        self.extra: dict[str, float] = defaultdict(float)

    def add(self, ms: float) -> None:
        self.values.append(float(ms))

    def row(self) -> dict:
        v = self.values
        return {
            "n": len(v),
            "total_s": round(sum(v) / 1000.0, 2),
            "p50_s": round(statistics.median(v) / 1000.0, 3) if v else 0.0,
            "max_s": round(max(v) / 1000.0, 3) if v else 0.0,
        }


def span_paths(spans: list[dict]) -> list[tuple[str, float, float, int]]:
    """[(phase path, total ms, self ms, items)] of a server call's spans (depth-first order, as
    the server lists them: a span's children follow it with a larger depth)."""
    out: list[list] = []
    stack: list[int] = []  # indexes into out, one per open depth
    for s in spans:
        if not isinstance(s, dict):
            continue
        depth = int(s.get("d") or 0)
        ms = float(s.get("ms") or 0.0)
        del stack[depth:]
        names = [out[i][0].rsplit("/", 1)[-1] for i in stack] + [str(s.get("n"))]
        if stack:
            out[stack[-1]][2] -= ms
        out.append(["/".join(names), ms, ms, int(s.get("c") or 0)])
        stack.append(len(out) - 1)
    return [(p, t, max(0.0, own), c) for p, t, own, c in out]


def summarise(records: list[dict], tool_filter: str = "") -> dict:
    tools: dict[str, Stat] = defaultdict(Stat)
    servers: dict[str, Stat] = defaultdict(Stat)
    phases: dict[tuple[str, str], Stat] = defaultdict(Stat)
    tallies: dict[tuple[str, str], Stat] = defaultdict(Stat)
    steps: dict[tuple[str, str], Stat] = defaultdict(Stat)
    wall_ms = 0.0

    def server_call(call: dict) -> None:
        name = str(call.get("tool"))
        exec_ms = call.get("exec_ms")
        st = servers[name]
        st.add(exec_ms if exec_ms is not None else call.get("http_ms") or 0.0)
        st.extra["queue_ms"] += call.get("queue_ms") or 0.0
        st.extra["http_ms"] += call.get("http_ms") or 0.0
        if exec_ms is None:
            st.extra["no_server_profile"] += 1
        if call.get("status") not in ("COMPLETED", "DUPLICATE"):
            st.errors += 1
        top_ms = 0.0
        for path, total, own, items in span_paths(call.get("spans") or []):
            ph = phases[(name, path)]
            ph.add(total)
            ph.self_ms += own
            ph.items += items
            if "/" not in path:
                top_ms += total
        if exec_ms is not None and call.get("spans") is not None:
            rest = phases[(name, "(unattributed)")]
            rest.add(max(0.0, exec_ms - top_ms))
            rest.self_ms += max(0.0, exec_ms - top_ms)
        for tally, t in (call.get("tallies") or {}).items():
            ts = tallies[(name, tally)]
            ts.add(t.get("ms") or 0.0)
            ts.items += int(t.get("c") or 0)
            ts.extra["max_ms"] = max(ts.extra["max_ms"], t.get("max_ms") or 0.0)

    for rec in records:
        kind = rec.get("kind")
        if kind == "exec":
            if tool_filter and rec.get("tool") != tool_filter:
                continue
            wall_ms += rec.get("http_ms") or 0.0
            server_call(rec)
            continue
        if kind != "tool":
            continue
        name = str(rec.get("tool"))
        if tool_filter and name != tool_filter:
            continue
        dur = rec.get("dur_ms") or 0.0
        if name not in ("job_status", "start_job"):  # waiting on a job is not work
            wall_ms += dur
        st = tools[name]
        st.add(dur)
        st.extra["exec_ms"] += rec.get("exec_ms") or 0.0
        st.extra["queue_ms"] += rec.get("queue_ms") or 0.0
        st.extra["adapter_ms"] += max(0.0, dur - (rec.get("http_ms") or 0.0))
        if rec.get("status") != "ok":
            st.errors += 1
        for call in rec.get("calls") or []:
            server_call(call)
        for s in rec.get("steps") or []:
            steps[(name, str(s.get("n")))].add(s.get("ms") or 0.0)

    def table(stats: dict, key_names: tuple[str, ...], more) -> list[dict]:
        rows = []
        for key, st in stats.items():
            row = dict(zip(key_names, key if isinstance(key, tuple) else (key,)))
            row.update(st.row())
            row.update(more(st))
            rows.append(row)
        return sorted(rows, key=lambda r: -r["total_s"])

    return {
        "wall_s": round(wall_ms / 1000.0, 1),
        "tools": table(
            tools,
            ("tool",),
            lambda st: {
                "exec_s": round(st.extra["exec_ms"] / 1000.0, 2),
                "queue_s": round(st.extra["queue_ms"] / 1000.0, 2),
                "adapter_s": round(st.extra["adapter_ms"] / 1000.0, 2),
                "errors": st.errors,
            },
        ),
        "server_calls": table(
            servers,
            ("tool",),
            lambda st: {
                "queue_s": round(st.extra["queue_ms"] / 1000.0, 2),
                "http_s": round(st.extra["http_ms"] / 1000.0, 2),
                "no_spans": int(st.extra["no_server_profile"]),
                "errors": st.errors,
            },
        ),
        "phases": table(
            phases,
            ("tool", "phase"),
            lambda st: {"self_s": round(st.self_ms / 1000.0, 2), "items": st.items},
        ),
        "tallies": table(
            tallies,
            ("tool", "tally"),
            lambda st: {
                "items": st.items,
                "mean_ms": round(sum(st.values) / st.items, 1) if st.items else 0.0,
                "max_ms": round(st.extra["max_ms"], 1),
            },
        ),
        "steps": table(steps, ("tool", "step"), lambda st: {}),
    }


def format_table(title: str, rows: list[dict], columns: list[str], top: int) -> str:
    if not rows:
        return ""
    shown = rows[:top] if top > 0 else rows
    widths = {c: max(len(c), *(len(str(r.get(c, ""))) for r in shown)) for c in columns}
    text_cols = {c for c in columns if any(isinstance(r.get(c), str) for r in shown)}

    def cell(c: str, v: object) -> str:
        return str(v).ljust(widths[c]) if c in text_cols else str(v).rjust(widths[c])

    lines = [
        title,
        "  ".join(cell(c, c) for c in columns),
        "  ".join("-" * widths[c] for c in columns),
    ]
    lines += ["  ".join(cell(c, r.get(c, "")) for c in columns) for r in shown]
    if len(rows) > len(shown):
        lines.append(f"... {len(rows) - len(shown)} more rows (--top 0 shows all)")
    return "\n".join(lines) + "\n"


def render(summary: dict, top: int) -> str:
    parts = [
        f"work time {summary['wall_s']} s (tool calls, without job_status / start_job waits)\n"
    ]
    parts.append(
        format_table(
            "TOOL CALLS (adapter)",
            summary["tools"],
            [
                "tool",
                "n",
                "total_s",
                "p50_s",
                "max_s",
                "exec_s",
                "queue_s",
                "adapter_s",
                "errors",
            ],
            top,
        )
    )
    parts.append(
        format_table(
            "SERVER CALLS (execution server; total = exec time)",
            summary["server_calls"],
            [
                "tool",
                "n",
                "total_s",
                "p50_s",
                "max_s",
                "queue_s",
                "http_s",
                "no_spans",
                "errors",
            ],
            top,
        )
    )
    parts.append(
        format_table(
            "PHASES (server spans; total includes sub-phases)",
            summary["phases"],
            ["tool", "phase", "n", "total_s", "self_s", "p50_s", "max_s", "items"],
            top,
        )
    )
    parts.append(
        format_table(
            "TALLIES (summed per-item costs; n = calls that reported it)",
            summary["tallies"],
            ["tool", "tally", "n", "items", "total_s", "mean_ms", "max_ms"],
            top,
        )
    )
    parts.append(
        format_table(
            "ADAPTER STEPS",
            summary["steps"],
            ["tool", "step", "n", "total_s", "p50_s", "max_s"],
            top,
        )
    )
    return "\n".join(p for p in parts if p)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Summarise SolidPilot profile JSONL files."
    )
    ap.add_argument(
        "paths",
        nargs="*",
        help="profile files or directories (default: the newest file)",
    )
    ap.add_argument(
        "--top", type=int, default=40, help="rows per table (0 = all, default 40)"
    )
    ap.add_argument("--tool", default="", help="only this MCP tool's calls")
    ap.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    files = find_files(args.paths)
    if not files:
        print(
            f"no profile file (looked in {default_dir()}); run with SOLIDPILOT_PROFILE=1 first",
            file=sys.stderr,
        )
        return 1
    records, bad = read_records(files)
    summary = summarise(records, args.tool)
    summary["files"] = [f.name for f in files]
    summary["records"] = len(records)
    if bad:
        summary["skipped_lines"] = bad
    if args.json:
        print(json.dumps(summary, indent=1))
    else:
        print(
            f"{len(records)} records from {', '.join(f.name for f in files)}"
            + (f" ({bad} unreadable lines skipped)" if bad else "")
        )
        print(render(summary, args.top))
    return 0


if __name__ == "__main__":
    sys.exit(main())
