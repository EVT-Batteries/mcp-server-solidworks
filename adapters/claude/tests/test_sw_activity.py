"""sw_activity: dialog parsing, button matching, CPU math and the image writers, against a fake
Win32 layer (nothing is clicked or grabbed on the test machine)."""

import os
import struct
import sys
import zlib
from pathlib import Path

import pytest

_ADAPTER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ADAPTER_DIR)
import sw_activity as swa

SW_PID = 4242
OTHER_PID = 77
EPOCH_TICKS = swa.FILETIME_UNIX_EPOCH


class Win:
    def __init__(
        self,
        pid,
        cls,
        text="",
        owner=0,
        visible=True,
        enabled=True,
        style=0,
        ctrl_id=0,
        rect=(0, 0, 0, 0),
        children=(),
        iconic=False,
    ):
        self.pid, self.cls, self.text, self.owner = pid, cls, text, owner
        self.visible, self.enabled, self.style, self.ctrl_id = (
            visible,
            enabled,
            style,
            ctrl_id,
        )
        self.rect, self.children, self.iconic = rect, list(children), iconic
        self.alive = True


class FakeApi:
    """Same methods as swa.WinApi, over a dict of fake windows."""

    def __init__(
        self,
        windows: dict[int, Win],
        top: list[int],
        procs: dict[int, str],
        times: list[dict[int, tuple[int, int, int]]] | None = None,
        cpus: int = 8,
    ):
        self.windows, self.top, self.procs = windows, top, procs
        self.times = times or [{}]
        self.cpus = cpus
        self.now = 0.0
        self.clicked: list[int] = []
        self.on_click = None
        self.responding_ok = True
        self.image = None

    def processes(self):
        return dict(self.procs)

    def process_times(self, pid):
        sample = self.times[0] if len(self.times) == 1 else self.times.pop(0)
        return sample.get(pid)

    def cpu_count(self):
        return self.cpus

    def clock(self):
        return self.now

    def wall(self):
        return 1_000_000.0

    def sleep(self, seconds):
        self.now += seconds

    def top_windows(self):
        return list(self.top)

    def children(self, hwnd):
        out = []
        for c in self.windows[hwnd].children:
            out.append(c)
            out.extend(self.children(c))
        return out

    def window_pid(self, hwnd):
        return self.windows[hwnd].pid

    def is_visible(self, hwnd):
        w = self.windows.get(hwnd)
        return bool(w and w.alive and w.visible)

    def is_enabled(self, hwnd):
        return self.windows[hwnd].enabled

    def is_iconic(self, hwnd):
        return self.windows[hwnd].iconic

    def is_window(self, hwnd):
        w = self.windows.get(hwnd)
        return bool(w and w.alive)

    def text(self, hwnd):
        return self.windows[hwnd].text

    def class_name(self, hwnd):
        return self.windows[hwnd].cls

    def owner(self, hwnd):
        return self.windows[hwnd].owner

    def rect(self, hwnd):
        return self.windows[hwnd].rect

    def control_id(self, hwnd):
        return self.windows[hwnd].ctrl_id

    def style(self, hwnd):
        return self.windows[hwnd].style

    def responding(self, hwnd, timeout_ms):
        return self.responding_ok

    def click(self, hwnd, timeout_ms):
        self.clicked.append(hwnd)
        if self.on_click:
            self.on_click(hwnd)
        return True

    def capture(self, hwnd):
        if self.image is None:
            raise OSError("no image")
        return self.image


def button(pid, caption, ctrl_id, style=0x0, enabled=True):
    return Win(pid, "Button", caption, style=style, ctrl_id=ctrl_id, enabled=enabled)


def scene(dialog_specs=()):
    """SOLIDWORKS main window 1 + a tooltip + dialogs 100, 200, ... built from
    (title, [static texts], [(caption, style)]) specs; one window of another process on top."""
    windows: dict[int, Win] = {
        1: Win(SW_PID, "Afx:SW", "Harness-1 -in- Top", rect=(0, 0, 1920, 1080)),
        2: Win(SW_PID, "tooltips_class32", "tip", owner=1),
        3: Win(SW_PID, "Afx:Splash", "", rect=(0, 0, 100, 100)),  # untitled helper
        9: Win(OTHER_PID, "#32770", "Other app", rect=(0, 0, 50, 50)),
    }
    top = [9]
    for n, (title, texts, buttons) in enumerate(dialog_specs, start=1):
        dlg = 100 * n
        kids = []
        for i, t in enumerate(texts):
            windows[dlg + 1 + i] = Win(SW_PID, "Static", t)
            kids.append(dlg + 1 + i)
        for j, (caption, style) in enumerate(buttons):
            h = dlg + 50 + j
            windows[h] = button(SW_PID, caption, ctrl_id=j + 1, style=style)
            kids.append(h)
        windows[dlg] = Win(
            SW_PID, "#32770", title, owner=1, children=kids, rect=(0, 0, 400, 200)
        )
        top.append(dlg)
    top += [2, 3, 1]
    procs = {SW_PID: "SLDWORKS.exe", OTHER_PID: "other.exe", 5: "explorer.exe"}
    return FakeApi(windows, top, procs)


SAVE_PROMPT = (
    "SOLIDWORKS",
    ["Save changes to Route-1?"],
    [("&Yes", 1), ("&No", 0), ("Cancel", 0)],
)
KEEP_PROMPT = (
    "SOLIDWORKS",
    [],
    [("Keep changes in assembly", 0), ("Discard changes in assembly", 0)],
)


# --- parsing -------------------------------------------------------------------------------------
def test_normalize_caption():
    assert swa.normalize_caption(" &Yes ") == "Yes"
    assert swa.normalize_caption("Save && &Close") == "Save & Close"
    assert swa.normalize_caption("Don't Save") == "Don't Save"


def test_main_window_and_dialogs_of_the_process_only():
    api = scene([SAVE_PROMPT])
    result = swa.sw_activity(cpu_window_s=0, api=api)
    (proc,) = result["processes"]
    assert proc["pid"] == SW_PID and proc["main_window"] == 1
    assert proc["title"] == "Harness-1 -in- Top" and proc["ui_responding"] is True
    (dlg,) = proc[
        "dialogs"
    ]  # not the tooltip, the untitled helper or the other app's dialog
    assert dlg == {
        "title": "SOLIDWORKS",
        "class": "#32770",
        "text": ["Save changes to Route-1?"],
        "buttons": ["Yes", "No", "Cancel"],
        "options": [],
    }
    assert result["warnings"] == []


def test_read_dialog_kinds_hidden_and_default():
    api = scene()
    api.windows.update(
        {
            11: Win(SW_PID, "Static", "Rebuild the model?"),
            12: button(SW_PID, "OK", 1, style=0x1),
            13: button(SW_PID, "Don't ask again", 2, style=0x3),  # auto checkbox
            14: button(SW_PID, "Option A", 3, style=0x9),  # auto radio
            15: button(SW_PID, "Group", 4, style=0x7),  # group box -> text
            16: Win(SW_PID, "Button", "Hidden", visible=False),
            17: button(SW_PID, "Help", 5, enabled=False),
            18: Win(SW_PID, "Static", "   "),
            10: Win(
                SW_PID,
                "#32770",
                "Question",
                owner=1,
                children=[11, 12, 13, 14, 15, 16, 17, 18],
            ),
        }
    )
    d = swa.read_dialog(api, 10)
    assert d["text"] == ["Rebuild the model?", "Group"]
    assert [(b["caption"], b["default"], b["enabled"]) for b in d["buttons"]] == [
        ("OK", True, True),
        ("Help", False, False),
    ]
    assert d["options"] == [
        {"caption": "Don't ask again", "kind": "checkbox"},
        {"caption": "Option A", "kind": "radio"},
    ]


def test_titled_owned_window_that_is_not_32770_counts_as_dialog():
    api = scene()
    api.windows[20] = Win(SW_PID, "Qt5QWindow", "Rebuild progress", owner=1)
    api.top.insert(0, 20)
    (proc,) = swa.sw_activity(cpu_window_s=0, api=api)["processes"]
    assert [d["title"] for d in proc["dialogs"]] == ["Rebuild progress"]


def test_no_process_and_unknown_pid():
    api = scene()
    api.procs = {5: "explorer.exe"}
    assert swa.sw_activity(cpu_window_s=0, api=api)["warnings"] == [
        "no SOLIDWORKS process (SLDWORKS.exe)"
    ]
    assert swa.sw_activity(cpu_window_s=0, pid=999, api=api)["warnings"] == [
        "process 999 is not running"
    ]


def test_pid_filter_and_non_solidworks_warning():
    api = scene()
    result = swa.sw_activity(cpu_window_s=0, pid=OTHER_PID, dialogs=True, api=api)
    (proc,) = result["processes"]
    assert proc["pid"] == OTHER_PID and proc["main_window"] is None
    assert [d["title"] for d in proc["dialogs"]] == ["Other app"]
    assert "not sldworks.exe" in result["warnings"][0]


# --- CPU -----------------------------------------------------------------------------------------
def test_cpu_percent_math():
    created = EPOCH_TICKS + 10**7
    before = (created, 10_000_000, 20_000_000)  # 3.0 s busy
    after = (created, 15_000_000, 35_000_000)  # 5.0 s busy -> 2.0 s busy in 2.0 s wall
    assert swa.cpu_percent(before, after, 2.0, 8) == (12.5, 100.0)
    assert swa.cpu_percent(before, after, 0.5, 4) == (100.0, 400.0)
    assert swa.cpu_percent(before, None, 2.0, 8) == (None, None)
    assert swa.cpu_percent(before, after, 0.0, 8) == (None, None)
    reused = (created + 1, 0, 0)  # another process got the pid in between
    assert swa.cpu_percent(before, reused, 2.0, 8) == (None, None)


def test_sw_activity_samples_cpu_over_the_window():
    api = scene()
    created = EPOCH_TICKS + 999_000 * 10**7  # 1000 s before api.wall()
    api.times = [{SW_PID: (created, 0, 0)}, {SW_PID: (created, 5_000_000, 5_000_000)}]
    (proc,) = swa.sw_activity(cpu_window_s=1.0, api=api)["processes"]
    assert proc["cpu_core_pct"] == 100.0 and proc["cpu_pct"] == 12.5
    assert proc["cpu_window_s"] == 1.0 and proc["uptime_s"] == 1000


def test_cpu_window_bounds():
    with pytest.raises(ValueError):
        swa.sw_activity(cpu_window_s=-1, api=scene())
    with pytest.raises(ValueError):
        swa.sw_activity(cpu_window_s=61, api=scene())


# --- matching ------------------------------------------------------------------------------------
def _dialogs(api):
    windows = swa._windows_by_pid(api, [SW_PID])[SW_PID]
    return swa.list_dialogs(api, windows, swa.main_window(api, windows))


def test_match_exact_button():
    m = swa.match_dialog(
        _dialogs(scene([SAVE_PROMPT, KEEP_PROMPT])), "save changes", "No"
    )
    assert m["status"] == "match" and m["button"]["caption"] == "No"
    assert m["dialog"]["text"] == ["Save changes to Route-1?"]


def test_match_on_button_captions_when_the_text_is_not_readable():
    m = swa.match_dialog(
        _dialogs(scene([SAVE_PROMPT, KEEP_PROMPT])),
        "Keep changes",
        "Discard changes in assembly",
    )
    assert m["status"] == "match" and m["dialog"]["text"] == []


def test_match_none():
    dialogs = _dialogs(scene([SAVE_PROMPT]))
    assert swa.match_dialog(dialogs, "rebuild errors", "OK")["status"] == "no_dialog"
    m = swa.match_dialog(dialogs, "save changes", "no")  # case-sensitive caption
    assert m["status"] == "no_button" and "[Yes, No, Cancel]" in m["detail"]
    assert swa.match_dialog(dialogs, "save changes", "N")["status"] == "no_button"
    assert swa.match_dialog([], "x", "OK")["status"] == "no_dialog"


def test_match_ambiguous():
    dialogs = _dialogs(scene([SAVE_PROMPT, SAVE_PROMPT]))
    assert swa.match_dialog(dialogs, "save", "No")["status"] == "ambiguous_dialog"
    twice = _dialogs(scene([("Q", ["Go?"], [("OK", 0), ("&OK", 0)])]))
    assert swa.match_dialog(twice, "go", "OK")["status"] == "ambiguous_button"


def test_match_disabled_and_empty_arguments():
    api = scene([SAVE_PROMPT])
    api.windows[151].enabled = False  # "&No"
    assert swa.match_dialog(_dialogs(api), "save", "No")["status"] == "button_disabled"
    with pytest.raises(ValueError):
        swa.match_dialog(_dialogs(api), "  ", "No")
    with pytest.raises(ValueError):
        swa.match_dialog(_dialogs(api), "save", "&")


# --- answer_dialog -------------------------------------------------------------------------------
def test_answer_dialog_clicks_only_the_named_button():
    api = scene([SAVE_PROMPT, KEEP_PROMPT])

    def close(hwnd):
        api.windows[100].alive = False

    api.on_click = close
    out = swa.answer_dialog("Save changes", "&No", api=api)
    assert api.clicked == [151]
    assert out["clicked"] and out["button"] == "No" and out["pid"] == SW_PID
    assert out["dialog_closed"] is True and out["click_returned"] is True
    assert [d["buttons"] for d in out["dialogs"]] == [
        ["Keep changes in assembly", "Discard changes in assembly"]
    ]


def test_answer_dialog_never_clicks_without_a_unique_match():
    api = scene([SAVE_PROMPT, SAVE_PROMPT])
    out = swa.answer_dialog("save", "No", api=api)
    assert out["clicked"] is False and out["reason"] == "ambiguous_dialog"
    assert len(out["dialogs"]) == 2
    out = swa.answer_dialog("save", "Don't Save", api=scene([SAVE_PROMPT]))
    assert out["clicked"] is False and out["reason"] == "no_button"
    assert api.clicked == []


def test_answer_dialog_rechecks_the_button_before_clicking():
    api = scene([SAVE_PROMPT])
    api.windows[151].pid = OTHER_PID  # the handle now belongs to another process
    out = swa.answer_dialog("save", "No", api=api)
    assert out["clicked"] is False and out["reason"] == "dialog_changed"
    assert api.clicked == []


# --- grab and image writers ----------------------------------------------------------------------
def _pixels(w, h):
    return bytes(
        b for y in range(h) for x in range(w) for b in (x * 10, y * 20, 200, 255)
    )


def test_bmp_round_trip(tmp_path: Path):
    w, h = 3, 2
    path = tmp_path / "g.bmp"
    assert swa.write_image(path, w, h, _pixels(w, h)) == "bmp"
    data = path.read_bytes()
    magic, size, _, _, offset = struct.unpack_from("<2sIHHI", data, 0)
    hsize, bw, bh, planes, bpp, comp, img = struct.unpack_from("<IiiHHII", data, 14)
    assert (magic, size, offset) == (b"BM", len(data), 54)
    assert (hsize, bw, bh, planes, bpp, comp) == (40, 3, 2, 1, 24, 0)
    stride = 12  # 9 bytes padded to 4
    assert img == stride * h and len(data) == 54 + img
    top_row = data[
        54 + stride : 54 + stride + 9
    ]  # bottom-up: the last stored row is y=0
    assert top_row == bytes([0, 0, 200, 10, 0, 200, 20, 0, 200])
    assert data[54 : 54 + 3] == bytes(
        [0, 20, 200]
    )  # first stored = bottom row (y=1), x=0


def test_png_round_trip(tmp_path: Path):
    w, h = 3, 2
    path = tmp_path / "g.png"
    assert swa.write_image(path, w, h, _pixels(w, h)) == "png"
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, chunks = 8, {}
    while pos < len(data):
        (n,) = struct.unpack_from(">I", data, pos)
        tag, body = data[pos + 4 : pos + 8], data[pos + 8 : pos + 8 + n]
        (crc,) = struct.unpack_from(">I", data, pos + 8 + n)
        assert crc == zlib.crc32(tag + body) & 0xFFFFFFFF
        chunks[tag] = body
        pos += 12 + n
    assert struct.unpack(">IIBBBBB", chunks[b"IHDR"]) == (3, 2, 8, 2, 0, 0, 0)
    raw = zlib.decompress(chunks[b"IDAT"])
    assert (
        raw[0] == 0
        and raw[1:4] == bytes([200, 0, 0])
        and raw[4:7] == bytes([200, 0, 10])
    )
    assert raw[10] == 0 and raw[11:14] == bytes([200, 20, 0])
    assert set(chunks) == {b"IHDR", b"IDAT", b"IEND"}


def test_write_image_rejects_bad_input(tmp_path: Path):
    with pytest.raises(ValueError):
        swa.write_image(tmp_path / "g.jpg", 1, 1, b"\0\0\0\0")
    with pytest.raises(ValueError):
        swa.write_image(tmp_path / "g.png", 2, 1, b"\0\0\0\0")


def test_grab_through_sw_activity(tmp_path: Path):
    api = scene()
    api.image = (3, 2, _pixels(3, 2))
    api.responding_ok = False
    path = tmp_path / "sub" / "grab.png"
    result = swa.sw_activity(cpu_window_s=0, grab_path=str(path), api=api)
    grab = result["grab"]
    assert (
        path.is_file()
        and grab["format"] == "png"
        and (grab["width"], grab["height"]) == (3, 2)
    )
    assert (
        grab["pid"] == SW_PID
        and grab["uniform"] is False
        and "old frame" in grab["note"]
    )
    assert "grab:" in swa.format_activity(result)


def test_grab_errors(tmp_path: Path):
    api = scene()
    out = swa.sw_activity(cpu_window_s=0, grab_path=str(tmp_path / "g.png"), api=api)
    assert out["grab"]["error"] == "no image" and not (tmp_path / "g.png").exists()
    api.windows[1].iconic = True
    out = swa.sw_activity(cpu_window_s=0, grab_path=str(tmp_path / "g.png"), api=api)
    assert "minimised" in out["grab"]["error"]
    with pytest.raises(ValueError):
        swa.grab_window(api, 1, tmp_path / "g.gif")


def test_uniform_detection():
    assert swa._uniform(b"\0\0\0\xff" * 100) is True
    assert swa._uniform(b"\0\0\0\xff" * 99 + b"\1\0\0\xff") is False
    assert swa._uniform(b"\0\0\0\x00" + b"\0\0\0\xff" * 99) is True  # alpha ignored
    assert swa._uniform(_pixels(4, 4)) is False


def test_format_activity_lists_dialogs_and_warnings():
    api = scene([SAVE_PROMPT])
    text = swa.format_activity(swa.sw_activity(cpu_window_s=0, api=api))
    assert (
        "pid 4242 | title 'Harness-1 -in- Top' | ui_responding=True | cpu n/a" in text
    )
    assert (
        "dialog 'SOLIDWORKS' [#32770] | text: Save changes to Route-1? | buttons: [Yes] [No]"
        " [Cancel]" in text
    )


# --- real Win32 layer (read-only smoke test) -----------------------------------------------------
@pytest.mark.skipif(sys.platform != "win32", reason="Win32 only")
def test_real_api_reads_without_side_effects():
    api = swa.WinApi()
    procs = api.processes()
    assert os.getpid() in procs
    times = api.process_times(os.getpid())
    assert times is not None and times[0] > EPOCH_TICKS
    tops = api.top_windows()
    assert isinstance(tops, list)
    for hwnd in tops[:20]:
        api.class_name(hwnd), api.text(hwnd), api.window_pid(hwnd), api.owner(hwnd)
    result = swa.sw_activity(cpu_window_s=0, dialogs=False, pid=os.getpid(), api=api)
    assert result["processes"][0]["pid"] == os.getpid()
