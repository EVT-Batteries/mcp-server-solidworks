"""SOLIDWORKS activity and dialogs, read from Windows inside the adapter process.

The execution server runs every SOLIDWORKS call on one STA thread, so a tool that goes through it
(``screenshot``, ``verify_state``) queues behind a long call. This module never talks to the
execution server: it reads the SOLIDWORKS process (``SLDWORKS.exe``) through the Win32 API (ctypes,
stdlib only) and so answers while a route draw or a save runs for minutes:

- ``sw_activity``: per SOLIDWORKS process its main window title, whether its UI thread answers
  (``ui_responding``: ``SendMessageTimeout(WM_NULL)``, 2 s), CPU load over a short window
  (``GetProcessTimes`` sampled twice), its visible top-level dialogs (class ``#32770`` and other
  titled windows of the process: title, static text, button captions), and optionally a grab of
  the main window (``PrintWindow(PW_RENDERFULLCONTENT)``) written as PNG or BMP.
- ``answer_dialog``: clicks one button, named by its exact caption, of the one dialog whose title,
  text or button captions contain a string. Never clicks on no match or on an ambiguous match.

Reading the windows never blocks: titles and control texts come from ``GetWindowTextW``, which
reads the text Windows keeps for a window of another process without sending it a message. Only
``ui_responding``, the grab and the click send messages, each with a timeout.

Limits:
- **A grab may lag**: while SOLIDWORKS's UI thread is blocked (inside a long API call it is,
  because the COM calls run on that thread), the window does not repaint and ``PrintWindow``
  returns the last painted frame, which can be minutes old (it showed another document for
  20 min once). Read ``ui_responding``, the title, CPU and the dialog list first; trust the grab
  only when ``ui_responding`` is true. A minimised window gives no grab.
- SOLIDWORKS draws the message of some of its own prompts itself (no child text control): their
  ``text`` is empty, and only the title and the button captions identify them. Dialogs built
  with non-Win32 toolkits show no readable controls at all.
- CPU: ``cpu_pct`` is the share of the whole machine (as Task Manager shows it); ``cpu_core_pct``
  is the same load in cores (100 = one core fully busy). A single-threaded rebuild reads ~100
  core-% and a small machine-%; a process waiting on a dialog reads ~0.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
import threading
import time
import zlib
from pathlib import Path

SOLIDWORKS_EXE = "sldworks.exe"

WM_NULL = 0x0000
BM_CLICK = 0x00F5
SMTO_BLOCK = 0x0001
SMTO_ABORTIFHUNG = 0x0002
PW_RENDERFULLCONTENT = 0x00000002
GW_OWNER = 4
GWL_STYLE = -16
BS_TYPEMASK = 0x0F
# Button styles (BS_TYPEMASK values) that are clickable push buttons: push, default push,
# owner-draw, split, default split, command link, default command link.
PUSH_KINDS = {0x0, 0x1, 0xB, 0xC, 0xD, 0xE, 0xF}
DEFAULT_KINDS = {0x1, 0xD, 0xF}
RADIO_KINDS = {0x4, 0x9}
GROUPBOX_KIND = 0x7
# Top-level helper windows that are never a dialog, even with a title.
NOISE_CLASSES = {
    "tooltips_class32",
    "#32768",
    "sysshadow",
    "ime",
    "msctfime ui",
    "combolbox",
}
DIALOG_CLASS = "#32770"
# FILETIME (100 ns ticks since 1601-01-01) of the Unix epoch.
FILETIME_UNIX_EPOCH = 116444736000000000
RESPONDING_TIMEOUT_MS = 2000
CLICK_TIMEOUT_MS = 5000
MAX_CPU_WINDOW_S = 60.0


# ---------------------------------------------------------------------------
# Win32 layer (the only part that touches ctypes; tests inject a fake with the same methods)
# ---------------------------------------------------------------------------
class WinApi:
    """Thin ctypes wrapper over the Win32 calls this module needs. Window handles and process ids
    are plain ints. Tests replace it with an object that has the same methods."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("sw_activity needs Windows (Win32 API)")
        from ctypes import wintypes as wt

        self._wt = wt
        u = self._u = ctypes.WinDLL("user32", use_last_error=True)
        k = self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        g = self._g = ctypes.WinDLL("gdi32", use_last_error=True)
        self._enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wt.DWORD),
                ("cntUsage", wt.DWORD),
                ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wt.DWORD),
                ("cntThreads", wt.DWORD),
                ("th32ParentProcessID", wt.DWORD),
                ("pcPriClassBase", wt.LONG),
                ("dwFlags", wt.DWORD),
                ("szExeFile", wt.WCHAR * 260),
            ]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wt.DWORD),
                ("biWidth", wt.LONG),
                ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD),
                ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG),
                ("biYPelsPerMeter", wt.LONG),
                ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD),
            ]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 1)]

        self._PROCESSENTRY32W = PROCESSENTRY32W
        self._BITMAPINFO = BITMAPINFO

        def sig(fn, restype, argtypes) -> None:
            fn.restype = restype
            fn.argtypes = argtypes

        lresult = ctypes.c_ssize_t
        sig(u.EnumWindows, wt.BOOL, [self._enum_proc, wt.LPARAM])
        sig(u.EnumChildWindows, wt.BOOL, [wt.HWND, self._enum_proc, wt.LPARAM])
        sig(u.GetWindowThreadProcessId, wt.DWORD, [wt.HWND, ctypes.POINTER(wt.DWORD)])
        for name in ("IsWindowVisible", "IsWindowEnabled", "IsIconic", "IsWindow"):
            sig(getattr(u, name), wt.BOOL, [wt.HWND])
        sig(u.GetWindowTextLengthW, ctypes.c_int, [wt.HWND])
        sig(u.GetWindowTextW, ctypes.c_int, [wt.HWND, wt.LPWSTR, ctypes.c_int])
        sig(u.GetClassNameW, ctypes.c_int, [wt.HWND, wt.LPWSTR, ctypes.c_int])
        sig(u.GetWindow, wt.HWND, [wt.HWND, wt.UINT])
        sig(u.GetWindowRect, wt.BOOL, [wt.HWND, ctypes.POINTER(wt.RECT)])
        sig(u.GetDlgCtrlID, ctypes.c_int, [wt.HWND])
        sig(u.GetWindowLongW, wt.LONG, [wt.HWND, ctypes.c_int])
        sig(
            u.SendMessageTimeoutW,
            lresult,
            [
                wt.HWND,
                wt.UINT,
                wt.WPARAM,
                wt.LPARAM,
                wt.UINT,
                wt.UINT,
                ctypes.POINTER(ctypes.c_size_t),
            ],
        )
        sig(u.PrintWindow, wt.BOOL, [wt.HWND, wt.HDC, wt.UINT])
        sig(u.GetDC, wt.HDC, [wt.HWND])
        sig(u.ReleaseDC, ctypes.c_int, [wt.HWND, wt.HDC])
        self._set_dpi = getattr(u, "SetThreadDpiAwarenessContext", None)
        if self._set_dpi is not None:
            sig(self._set_dpi, ctypes.c_void_p, [ctypes.c_void_p])
        sig(g.CreateCompatibleDC, wt.HDC, [wt.HDC])
        sig(g.CreateCompatibleBitmap, wt.HBITMAP, [wt.HDC, ctypes.c_int, ctypes.c_int])
        sig(g.SelectObject, wt.HGDIOBJ, [wt.HDC, wt.HGDIOBJ])
        sig(g.DeleteObject, wt.BOOL, [wt.HGDIOBJ])
        sig(g.DeleteDC, wt.BOOL, [wt.HDC])
        sig(
            g.GetDIBits,
            ctypes.c_int,
            [
                wt.HDC,
                wt.HBITMAP,
                wt.UINT,
                wt.UINT,
                ctypes.c_void_p,
                ctypes.POINTER(BITMAPINFO),
                wt.UINT,
            ],
        )
        sig(k.CreateToolhelp32Snapshot, wt.HANDLE, [wt.DWORD, wt.DWORD])
        sig(k.Process32FirstW, wt.BOOL, [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)])
        sig(k.Process32NextW, wt.BOOL, [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)])
        sig(k.CloseHandle, wt.BOOL, [wt.HANDLE])
        sig(k.OpenProcess, wt.HANDLE, [wt.DWORD, wt.BOOL, wt.DWORD])
        ft = ctypes.POINTER(wt.FILETIME)
        sig(k.GetProcessTimes, wt.BOOL, [wt.HANDLE, ft, ft, ft, ft])

    # processes -----------------------------------------------------------
    def processes(self) -> dict[int, str]:
        """{pid: exe file name} of every running process."""
        snap = self._k.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            raise OSError(
                f"CreateToolhelp32Snapshot failed ({ctypes.get_last_error()})"
            )
        out: dict[int, str] = {}
        try:
            entry = self._PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            ok = self._k.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                out[int(entry.th32ProcessID)] = entry.szExeFile
                ok = self._k.Process32NextW(snap, ctypes.byref(entry))
        finally:
            self._k.CloseHandle(snap)
        return out

    def process_times(self, pid: int) -> tuple[int, int, int] | None:
        """(creation, kernel, user) in 100 ns ticks (creation since 1601), None when unreadable."""
        wt = self._wt
        handle = self._k.OpenProcess(
            0x1000, False, pid
        )  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            c, e, kt, ut = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
            if not self._k.GetProcessTimes(
                handle,
                ctypes.byref(c),
                ctypes.byref(e),
                ctypes.byref(kt),
                ctypes.byref(ut),
            ):
                return None

            def ticks(f) -> int:
                return (f.dwHighDateTime << 32) | f.dwLowDateTime

            return ticks(c), ticks(kt), ticks(ut)
        finally:
            self._k.CloseHandle(handle)

    def cpu_count(self) -> int:
        return os.cpu_count() or 1

    # time ----------------------------------------------------------------
    def clock(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    # windows -------------------------------------------------------------
    def _enum(self, parent: int | None) -> list[int]:
        found: list[int] = []

        def collect(hwnd, _lparam) -> bool:
            found.append(int(hwnd or 0))
            return True

        cb = self._enum_proc(collect)
        if parent is None:
            self._u.EnumWindows(cb, 0)
        else:
            self._u.EnumChildWindows(parent, cb, 0)
        return found

    def top_windows(self) -> list[int]:
        """Every top-level window, topmost first (z-order)."""
        return self._enum(None)

    def children(self, hwnd: int) -> list[int]:
        """Every descendant window of `hwnd`."""
        return self._enum(hwnd)

    def window_pid(self, hwnd: int) -> int:
        pid = self._wt.DWORD()
        self._u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def is_visible(self, hwnd: int) -> bool:
        return bool(self._u.IsWindowVisible(hwnd))

    def is_enabled(self, hwnd: int) -> bool:
        return bool(self._u.IsWindowEnabled(hwnd))

    def is_iconic(self, hwnd: int) -> bool:
        return bool(self._u.IsIconic(hwnd))

    def is_window(self, hwnd: int) -> bool:
        return bool(self._u.IsWindow(hwnd))

    def text(self, hwnd: int) -> str:
        n = self._u.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        self._u.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value

    def class_name(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        self._u.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def owner(self, hwnd: int) -> int:
        return int(self._u.GetWindow(hwnd, GW_OWNER) or 0)

    def rect(self, hwnd: int) -> tuple[int, int, int, int]:
        r = self._wt.RECT()
        self._u.GetWindowRect(hwnd, ctypes.byref(r))
        return r.left, r.top, r.right, r.bottom

    def control_id(self, hwnd: int) -> int:
        return int(self._u.GetDlgCtrlID(hwnd))

    def style(self, hwnd: int) -> int:
        return int(self._u.GetWindowLongW(hwnd, GWL_STYLE)) & 0xFFFFFFFF

    # messages ------------------------------------------------------------
    def _send_timeout(self, hwnd: int, msg: int, timeout_ms: int) -> bool:
        result = ctypes.c_size_t()
        ok = self._u.SendMessageTimeoutW(
            hwnd,
            msg,
            0,
            0,
            SMTO_ABORTIFHUNG | SMTO_BLOCK,
            timeout_ms,
            ctypes.byref(result),
        )
        return bool(ok)

    def responding(self, hwnd: int, timeout_ms: int) -> bool:
        """True when the window's thread processes a WM_NULL within `timeout_ms`."""
        return self._send_timeout(hwnd, WM_NULL, timeout_ms)

    def click(self, hwnd: int, timeout_ms: int) -> bool:
        """BM_CLICK on a button; True when its handler returned within `timeout_ms` (False also
        when the click opened another modal dialog, whose loop keeps the message open)."""
        return self._send_timeout(hwnd, BM_CLICK, timeout_ms)

    # capture -------------------------------------------------------------
    def capture(self, hwnd: int) -> tuple[int, int, bytes]:
        """(width, height, BGRA top-down pixels) of `hwnd` via PrintWindow(PW_RENDERFULLCONTENT).
        Raises OSError on failure."""
        old_ctx = None
        if self._set_dpi is not None:  # physical pixels, not DPI-virtualised ones
            old_ctx = self._set_dpi(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        try:
            left, top, right, bottom = self.rect(hwnd)
            w, h = right - left, bottom - top
            if w <= 0 or h <= 0:
                raise OSError(f"empty window rectangle {w}x{h}")
            screen = self._u.GetDC(None)
            if not screen:
                raise OSError("GetDC failed")
            mem = self._g.CreateCompatibleDC(screen)
            bmp = self._g.CreateCompatibleBitmap(screen, w, h)
            old = self._g.SelectObject(mem, bmp)
            selected = True
            try:
                if not self._u.PrintWindow(hwnd, mem, PW_RENDERFULLCONTENT):
                    raise OSError(f"PrintWindow failed ({ctypes.get_last_error()})")
                self._g.SelectObject(mem, old)  # GetDIBits wants the bitmap deselected
                selected = False
                info = self._BITMAPINFO()
                hdr = info.bmiHeader
                hdr.biSize = ctypes.sizeof(hdr)
                hdr.biWidth, hdr.biHeight = w, -h  # negative height: top-down rows
                hdr.biPlanes, hdr.biBitCount, hdr.biCompression = 1, 32, 0  # BI_RGB
                buf = ctypes.create_string_buffer(w * h * 4)
                lines = self._g.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(info), 0)
                if lines != h:
                    raise OSError(f"GetDIBits returned {lines} of {h} rows")
                return w, h, buf.raw
            finally:
                if selected:
                    self._g.SelectObject(mem, old)
                self._g.DeleteObject(bmp)
                self._g.DeleteDC(mem)
                self._u.ReleaseDC(None, screen)
        finally:
            if old_ctx is not None:
                self._set_dpi(old_ctx)


_default_api: WinApi | None = None


def default_api() -> WinApi:
    global _default_api
    if _default_api is None:
        _default_api = WinApi()
    return _default_api


# ---------------------------------------------------------------------------
# Pure logic (works on any object with WinApi's methods)
# ---------------------------------------------------------------------------
def normalize_caption(caption: str) -> str:
    """A control caption without its mnemonic markers ('&Yes' -> 'Yes', 'A && B' -> 'A & B')
    and without surrounding whitespace."""
    return caption.replace("&&", "\0").replace("&", "").replace("\0", "&").strip()


def cpu_percent(
    before: tuple[int, int, int] | None,
    after: tuple[int, int, int] | None,
    wall_s: float,
    cpu_count: int,
) -> tuple[float | None, float | None]:
    """(machine %, core %) from two (creation, kernel, user) samples taken `wall_s` apart.
    Core % is 100 per fully busy core; machine % divides it by the logical processor count."""
    if before is None or after is None or wall_s <= 0 or before[0] != after[0]:
        return None, None  # unreadable, no window, or the pid was reused in between
    busy_s = ((after[1] + after[2]) - (before[1] + before[2])) / 1e7
    core = max(0.0, busy_s / wall_s * 100.0)
    return round(core / max(1, cpu_count), 1), round(core, 1)


def find_processes(api, pid: int | None = None) -> tuple[list[int], dict[int, str]]:
    """(pids, {pid: exe}) of the SOLIDWORKS processes, or of `pid` alone when given and alive."""
    procs = api.processes()
    if pid:
        return ([pid] if pid in procs else []), procs
    return sorted(p for p, exe in procs.items() if exe.lower() == SOLIDWORKS_EXE), procs


def _windows_by_pid(api, pids: list[int]) -> dict[int, list[int]]:
    """Visible top-level windows of each pid, topmost first."""
    out: dict[int, list[int]] = {p: [] for p in pids}
    for hwnd in api.top_windows():
        if not hwnd:
            continue
        p = api.window_pid(hwnd)
        if p in out and api.is_visible(hwnd):
            out[p].append(hwnd)
    return out


def main_window(api, windows: list[int]) -> int | None:
    """The process's main window among its visible top-level `windows`: the largest titled,
    unowned window that is not a dialog (None while SOLIDWORKS starts or runs hidden)."""
    best, best_area = None, -1
    for hwnd in windows:
        if api.owner(hwnd) or not api.text(hwnd).strip():
            continue
        if api.class_name(hwnd).lower() in NOISE_CLASSES | {DIALOG_CLASS}:
            continue
        left, top, right, bottom = api.rect(hwnd)
        area = max(0, right - left) * max(0, bottom - top)
        if area > best_area:
            best, best_area = hwnd, area
    return best


def read_dialog(api, hwnd: int) -> dict:
    """Title, class, owner, static texts, push buttons and check/radio options of a dialog.
    Button captions are normalized (no '&'); each button keeps its hwnd for answer_dialog."""
    texts: list[str] = []
    buttons: list[dict] = []
    options: list[dict] = []
    for child in api.children(hwnd):
        if not api.is_visible(child):
            continue
        cls = api.class_name(child)
        raw = api.text(child)
        if cls.lower() == "button":
            kind = api.style(child) & BS_TYPEMASK
            caption = normalize_caption(raw)
            if kind == GROUPBOX_KIND:
                if caption:
                    texts.append(caption)
            elif kind in PUSH_KINDS:
                if caption:
                    buttons.append(
                        {
                            "caption": caption,
                            "hwnd": child,
                            "id": api.control_id(child),
                            "enabled": api.is_enabled(child),
                            "default": kind in DEFAULT_KINDS,
                        }
                    )
            elif caption:
                kind_name = "radio" if kind in RADIO_KINDS else "checkbox"
                options.append({"caption": caption, "kind": kind_name})
        elif raw.strip():
            texts.append(raw.strip())
    return {
        "hwnd": hwnd,
        "class": api.class_name(hwnd),
        "title": api.text(hwnd),
        "owner": api.owner(hwnd),
        "text": texts,
        "buttons": buttons,
        "options": options,
    }


def list_dialogs(api, windows: list[int], main: int | None) -> list[dict]:
    """The dialogs among a process's visible top-level `windows`: every #32770 window and every
    other titled window except the main window and helper windows (tooltips, menus)."""
    out = []
    for hwnd in windows:
        if hwnd == main:
            continue
        cls = api.class_name(hwnd)
        if cls.lower() in NOISE_CLASSES:
            continue
        if cls == DIALOG_CLASS or api.text(hwnd).strip():
            out.append(read_dialog(api, hwnd))
    return out


def dialog_summary(dialog: dict) -> dict:
    """A dialog without window handles (for results shown to a caller)."""
    return {
        "title": dialog["title"],
        "class": dialog["class"],
        "text": dialog["text"],
        "buttons": [b["caption"] for b in dialog["buttons"]],
        "options": [o["caption"] for o in dialog["options"]],
        **({"pid": dialog["pid"]} if "pid" in dialog else {}),
    }


def match_dialog(dialogs: list[dict], contains: str, button: str) -> dict:
    """Find the one dialog to answer and its button.

    contains: case-insensitive substring searched in each dialog's title, static text and its
        button captions joined with '|' (SOLIDWORKS draws some messages itself, so the captions
        are sometimes all there is, e.g. 'Keep changes in assembly|Discard').
    button: the caption to click, compared exactly (after removing '&' mnemonics and outer
        whitespace; case-sensitive).
    Returns {'status': 'match', 'dialog', 'button'} or {'status': <reason>, 'detail'} with
    reason no_dialog / no_button / ambiguous_dialog / ambiguous_button / button_disabled."""
    needle = contains.strip().casefold()
    want = normalize_caption(button)
    if not needle:
        raise ValueError("contains must not be empty")
    if not want:
        raise ValueError("button must not be empty")
    matched = []
    for d in dialogs:
        captions = "|".join(b["caption"] for b in d["buttons"])
        haystack = "\n".join([d["title"], *d["text"], captions]).casefold()
        if needle in haystack:
            matched.append(d)
    if not matched:
        return {
            "status": "no_dialog",
            "detail": f"no open dialog contains '{contains}'",
        }
    with_button = [
        (d, [b for b in d["buttons"] if b["caption"] == want]) for d in matched
    ]
    with_button = [(d, bs) for d, bs in with_button if bs]
    if not with_button:
        found = "; ".join(
            f"'{d['title']}': [{', '.join(b['caption'] for b in d['buttons'])}]"
            for d in matched
        )
        return {"status": "no_button", "detail": f"no button '{want}' in {found}"}
    if len(with_button) > 1:
        titles = ", ".join(f"'{d['title']}'" for d, _ in with_button)
        return {
            "status": "ambiguous_dialog",
            "detail": f"{len(with_button)} dialogs match with a button '{want}': {titles}",
        }
    dialog, hits = with_button[0]
    if len(hits) > 1:
        return {
            "status": "ambiguous_button",
            "detail": f"dialog '{dialog['title']}' has {len(hits)} buttons '{want}'",
        }
    if not hits[0]["enabled"]:
        return {
            "status": "button_disabled",
            "detail": f"button '{want}' of '{dialog['title']}' is disabled",
        }
    return {"status": "match", "dialog": dialog, "button": hits[0]}


# ---------------------------------------------------------------------------
# Image writers (stdlib only)
# ---------------------------------------------------------------------------
def _bgra_to(bgra: bytes, order: tuple[int, int, int]) -> bytearray:
    """Drop alpha from BGRA pixels; `order` picks the source channels (0=B, 1=G, 2=R)."""
    out = bytearray(len(bgra) // 4 * 3)
    for i, src in enumerate(order):
        out[i::3] = bgra[src::4]
    return out


def write_bmp(path: Path, width: int, height: int, bgra: bytes) -> None:
    """24-bit bottom-up BMP of top-down BGRA pixels."""
    bgr = _bgra_to(bgra, (0, 1, 2))
    row = width * 3
    stride = (row + 3) & ~3
    pad = b"\0" * (stride - row)
    body = b"".join(
        bgr[y * row : (y + 1) * row] + pad for y in range(height - 1, -1, -1)
    )
    header = struct.pack("<2sIHHI", b"BM", 54 + len(body), 0, 0, 54)
    info = struct.pack(
        "<IiiHHIIiiII", 40, width, height, 1, 24, 0, len(body), 2835, 2835, 0, 0
    )
    path.write_bytes(header + info + body)


def write_png(path: Path, width: int, height: int, bgra: bytes) -> None:
    """8-bit RGB PNG of top-down BGRA pixels (filter 0, zlib)."""
    rgb = _bgra_to(bgra, (2, 1, 0))
    row = width * 3
    raw = b"".join(b"\0" + rgb[y * row : (y + 1) * row] for y in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


def write_image(path: Path, width: int, height: int, bgra: bytes) -> str:
    """Write PNG or BMP by the suffix of `path`; returns the format written."""
    if len(bgra) != width * height * 4:
        raise ValueError(
            f"pixel buffer is {len(bgra)} bytes, expected {width * height * 4}"
        )
    suffix = path.suffix.lower()
    if suffix == ".png":
        write_png(path, width, height, bgra)
        return "png"
    if suffix == ".bmp":
        write_bmp(path, width, height, bgra)
        return "bmp"
    raise ValueError(f"grab_path must end in .png or .bmp, not '{path.suffix}'")


def _uniform(bgra: bytes, samples: int = 4096) -> bool:
    """True when sampled pixels all equal the first (a blank or black grab)."""
    n = len(bgra) // 4
    if n == 0:
        return True
    step = max(1, n // samples)
    first = bgra[:3]
    return all(bgra[i * 4 : i * 4 + 3] == first for i in range(0, n, step))


def grab_window(api, hwnd: int, path: Path, timeout_s: float = 10.0) -> dict:
    """PrintWindow grab of `hwnd` into `path` (.png / .bmp). Runs in a helper thread so a window
    that does not answer cannot hold the caller longer than `timeout_s`. The frame may be stale
    while the window's UI thread is blocked (see the module docstring)."""
    out: dict = {"path": str(path)}
    if path.suffix.lower() not in (".png", ".bmp"):
        raise ValueError(f"grab_path must end in .png or .bmp, not '{path.suffix}'")
    if api.is_iconic(hwnd):
        out["error"] = "window is minimised: nothing to grab"
        return out
    box: dict = {}

    def run() -> None:
        try:
            box["image"] = api.capture(hwnd)
        except Exception as exc:  # noqa: BLE001 - reported in the result
            box["error"] = str(exc) or repr(exc)

    worker = threading.Thread(target=run, daemon=True, name="sw-activity-grab")
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        out["error"] = f"grab did not finish within {timeout_s:g} s"
        return out
    if "error" in box:
        out["error"] = box["error"]
        return out
    width, height, bgra = box["image"]
    path.parent.mkdir(parents=True, exist_ok=True)
    out["format"] = write_image(path, width, height, bgra)
    out["width"], out["height"] = width, height
    out["uniform"] = _uniform(bgra)
    return out


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------
def sw_activity(
    cpu_window_s: float = 1.0,
    dialogs: bool = True,
    grab_path: str = "",
    pid: int | None = None,
    api=None,
) -> dict:
    """What SOLIDWORKS is doing, read from Windows (never through the execution server).

    cpu_window_s: CPU sampling window in seconds (0 = no CPU reading, max 60).
    dialogs: list each process's open dialogs (title, text, buttons, options).
    grab_path: '' = no grab; a .png / .bmp path = PrintWindow grab of the main window of `pid`
        (or of the most recently started SOLIDWORKS). May show a stale frame while the UI thread
        is blocked: check `ui_responding`.
    pid: one process to read (e.g. the attached pid from ensure_ready); None = every
        SLDWORKS.exe.
    Returns {'processes': [{pid, exe, title, main_window, ui_responding, uptime_s, cpu_pct,
    cpu_core_pct, cpu_window_s, dialogs}], 'grab': {...} (only with grab_path), 'warnings'}."""
    if not 0 <= cpu_window_s <= MAX_CPU_WINDOW_S:
        raise ValueError(f"cpu_window_s must be 0..{MAX_CPU_WINDOW_S:g}")
    api = api or default_api()
    pids, procs = find_processes(api, pid)
    result: dict = {"processes": [], "warnings": []}
    if not pids:
        result["warnings"].append(
            f"process {pid} is not running"
            if pid
            else "no SOLIDWORKS process (SLDWORKS.exe)"
        )
        return result
    before = {p: api.process_times(p) for p in pids}
    t0 = api.clock()
    if cpu_window_s > 0:
        api.sleep(cpu_window_s)
    after = {p: api.process_times(p) for p in pids}
    wall_s = api.clock() - t0 if cpu_window_s > 0 else 0.0
    now = api.wall()
    ncpu = api.cpu_count()
    windows = _windows_by_pid(api, pids)
    for p in pids:
        main = main_window(api, windows[p])
        pct, core = cpu_percent(before[p], after[p], wall_s, ncpu)
        times = after[p] or before[p]
        uptime = round(now - (times[0] - FILETIME_UNIX_EPOCH) / 1e7) if times else None
        entry: dict = {
            "pid": p,
            "exe": procs.get(p, ""),
            "title": api.text(main) if main else None,
            "main_window": main,
            "ui_responding": api.responding(main, RESPONDING_TIMEOUT_MS)
            if main
            else None,
            "uptime_s": uptime,
            "cpu_pct": pct,
            "cpu_core_pct": core,
            "cpu_window_s": round(wall_s, 2) if wall_s else None,
        }
        if dialogs:
            entry["dialogs"] = [
                dialog_summary(d) for d in list_dialogs(api, windows[p], main)
            ]
        result["processes"].append(entry)
        if procs.get(p, "").lower() != SOLIDWORKS_EXE:
            result["warnings"].append(
                f"process {p} is '{procs.get(p)}', not {SOLIDWORKS_EXE}"
            )
    if len(pids) > 1:
        result["warnings"].append(
            f"{len(pids)} SOLIDWORKS processes run; tools drive one of them (ensure_ready "
            "reports attached_pid)"
        )
    if grab_path:
        target = _grab_target(result["processes"], before, after)
        if target is None:
            result["grab"] = {"path": grab_path, "error": "no main window to grab"}
        else:
            result["grab"] = grab_window(api, target["main_window"], Path(grab_path))
            result["grab"]["pid"] = target["pid"]
            if target["ui_responding"] is False:
                result["grab"]["note"] = (
                    "UI thread not responding: the grab may show an old frame"
                )
    return result


def _grab_target(processes: list[dict], before: dict, after: dict) -> dict | None:
    """The process to grab: the most recently started one that has a main window."""
    with_window = [e for e in processes if e["main_window"]]
    if not with_window:
        return None

    def created(entry: dict) -> int:
        times = after.get(entry["pid"]) or before.get(entry["pid"])
        return times[0] if times else 0

    return max(with_window, key=created)


def answer_dialog(
    contains: str,
    button: str,
    pid: int | None = None,
    api=None,
    settle_s: float = 0.5,
) -> dict:
    """Click one button of one open SOLIDWORKS dialog.

    contains: case-insensitive text the dialog's title, static text or button captions
        (joined with '|') must contain; must not be empty.
    button: exact caption of the button to click ('&' mnemonics ignored, case-sensitive).
    pid: the SOLIDWORKS process; None = every SLDWORKS.exe.
    Clicks only when exactly one dialog matches and it has exactly one enabled button with that
    caption, after checking the button window still belongs to the process and still carries
    that caption. The click is BM_CLICK, sent with a 5 s timeout (click_returned=false when the
    handler opened another modal dialog or the window hung). Returns {'clicked': bool, 'reason'
    (when not clicked), 'button', 'dialog', 'pid', 'click_returned', 'dialog_closed',
    'dialogs' (open dialogs after the click, or the candidates when nothing was clicked)}."""
    api = api or default_api()
    pids, _ = find_processes(api, pid)
    windows = _windows_by_pid(api, pids)
    found: list[dict] = []
    for p in pids:
        main = main_window(api, windows[p])
        for d in list_dialogs(api, windows[p], main):
            d["pid"] = p
            found.append(d)
    m = match_dialog(found, contains, button)
    if m["status"] != "match":
        return {
            "clicked": False,
            "reason": m["status"],
            "detail": m["detail"],
            "dialogs": [dialog_summary(d) for d in found],
        }
    dialog, btn = m["dialog"], m["button"]
    hwnd = btn["hwnd"]
    if (
        not api.is_window(hwnd)
        or api.window_pid(hwnd) != dialog["pid"]
        or normalize_caption(api.text(hwnd)) != btn["caption"]
    ):
        return {
            "clicked": False,
            "reason": "dialog_changed",
            "detail": "the button changed or closed before the click",
            "dialogs": [dialog_summary(d) for d in found],
        }
    returned = api.click(hwnd, CLICK_TIMEOUT_MS)
    if settle_s > 0:
        api.sleep(settle_s)
    closed = not api.is_window(dialog["hwnd"]) or not api.is_visible(dialog["hwnd"])
    after_windows = _windows_by_pid(api, [dialog["pid"]])[dialog["pid"]]
    after_main = main_window(api, after_windows)
    remaining = [
        dialog_summary(d) for d in list_dialogs(api, after_windows, after_main)
    ]
    return {
        "clicked": True,
        "button": btn["caption"],
        "dialog": dialog["title"],
        "pid": dialog["pid"],
        "click_returned": returned,
        "dialog_closed": closed,
        "dialogs": remaining,
    }


def format_activity(result: dict) -> str:
    """Compact text of an sw_activity result: one line per process, one per dialog."""
    lines: list[str] = []
    for e in result["processes"]:
        cpu = (
            f"cpu {e['cpu_pct']} % ({e['cpu_core_pct']} core-%) over {e['cpu_window_s']} s"
            if e["cpu_pct"] is not None
            else "cpu n/a"
        )
        lines.append(
            f"pid {e['pid']} | title '{e['title'] or ''}' | ui_responding={e['ui_responding']}"
            f" | {cpu} | uptime {e['uptime_s']} s | dialogs {len(e.get('dialogs') or [])}"
        )
        for d in e.get("dialogs") or []:
            parts = [f"  dialog '{d['title']}' [{d['class']}]"]
            if d["text"]:
                parts.append("text: " + " / ".join(d["text"]))
            if d["buttons"]:
                parts.append("buttons: " + " ".join(f"[{b}]" for b in d["buttons"]))
            if d["options"]:
                parts.append("options: " + ", ".join(d["options"]))
            lines.append(" | ".join(parts))
    grab = result.get("grab")
    if grab:
        if "error" in grab:
            lines.append(f"grab: FAILED {grab['error']}")
        else:
            note = " | uniform (blank?)" if grab.get("uniform") else ""
            note += f" | {grab['note']}" if grab.get("note") else ""
            lines.append(f"grab: {grab['path']} {grab['width']}x{grab['height']}{note}")
    lines.extend(f"WARNING {w}" for w in result["warnings"])
    return "\n".join(lines) if lines else "no SOLIDWORKS process"


def open_dialogs_note(
    pid: int | None = None, api=None, max_dialogs: int = 6, max_text: int = 300
) -> str:
    """' | open_dialogs=...': the open SOLIDWORKS dialogs (title, text, buttons) and whether
    each process's UI thread answers, for an error text (a TIMEOUT). No CPU sampling, no grab."""
    result = sw_activity(cpu_window_s=0, dialogs=True, pid=pid, api=api)
    procs = result["processes"]
    if not procs:
        return " | open_dialogs=none (no SOLIDWORKS process)"
    several = len(procs) > 1
    items: list[str] = []
    for e in procs:
        for d in e.get("dialogs") or []:
            part = (f"pid {e['pid']} " if several else "") + f"'{d['title']}'"
            if d["text"]:
                text = " / ".join(d["text"])
                part += " text: " + (
                    text if len(text) <= max_text else text[:max_text] + "..."
                )
            if d["buttons"]:
                part += " buttons: " + " ".join(f"[{b}]" for b in d["buttons"])
            items.append(part)
    ui = ", ".join(
        (f"pid {e['pid']} " if several else "") + f"ui_responding={e['ui_responding']}"
        for e in procs
    )
    if not items:
        return f" | open_dialogs=none ({ui})"
    more = f"; ... {len(items) - max_dialogs} more" if len(items) > max_dialogs else ""
    return (
        f" | open_dialogs={len(items)} ({ui}): "
        + "; ".join(items[:max_dialogs])
        + more
        + " (answer with answer_dialog, or ask the user)"
    )
