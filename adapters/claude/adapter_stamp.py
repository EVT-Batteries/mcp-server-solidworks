"""Stale adapter detection: which files the running adapter loaded have changed on disk since.

The MCP host loads server.py once. After the tool contract (tool-schemas.json) or the adapter's
code changed, the running adapter still serves the old tools: it silently drops parameters it
does not know, and an old default looks like a bug. A Stamp records the files' SHA-256 when the
adapter starts; `changed()` names the ones whose content differs now (a stat check first, so an
unchanged file is not read again).
"""

import hashlib
import os
from pathlib import Path

ADAPTER_DIR = Path(__file__).resolve().parent
CONTRACT_PATH = (
    ADAPTER_DIR.parent.parent
    / "execution"
    / "solidworks"
    / "contracts"
    / "tool-schemas.json"
)


def default_paths() -> list[Path]:
    """The tool contract and the adapter's own modules (tests excluded)."""
    return [CONTRACT_PATH, *sorted(ADAPTER_DIR.glob("*.py"))]


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Stamp:
    """Content digests of `paths` at construction; files missing then are not tracked."""

    def __init__(self, paths: list[Path]):
        self._files: dict[Path, tuple[int, int, str]] = {}
        for p in paths:
            try:
                st = p.stat()
                self._files[p] = (st.st_mtime_ns, st.st_size, _digest(p))
            except OSError:
                continue

    def changed(self) -> list[str]:
        """Names of the tracked files whose content differs from the start ('<name> (deleted)'
        for a file that is gone). A file touched but unchanged (git checkout) does not count."""
        out = []
        for p, (mtime, size, digest) in self._files.items():
            try:
                st = p.stat()
            except OSError:
                out.append(f"{p.name} (deleted)")
                continue
            if (st.st_mtime_ns, st.st_size) == (mtime, size):
                continue
            try:
                now = _digest(p)
            except OSError:
                out.append(f"{p.name} (unreadable)")
                continue
            if now != digest:
                out.append(p.name)
            else:  # same content, new time: remember the time, skip the read next time
                self._files[p] = (st.st_mtime_ns, st.st_size, digest)
        return out

    def note(self) -> str:
        """' | adapter_stale=true: ...' with a restart hint, or '' while nothing changed. Never
        raises (it is appended to other errors)."""
        try:
            files = self.changed()
        except Exception:  # noqa: BLE001 - a diagnostic must never replace the real result
            return ""
        if not files:
            return ""
        shown = ", ".join(files[:8]) + (
            f" and {len(files) - 8} more" if len(files) > 8 else ""
        )
        return (
            f" | adapter_stale=true: {shown} changed on disk since this adapter started "
            f"(pid {os.getpid()}); it still runs the old tools and drops parameters it does not "
            "know without a word. Restart (reconnect) the solidpilot MCP server in this client "
            "to load them."
        )
