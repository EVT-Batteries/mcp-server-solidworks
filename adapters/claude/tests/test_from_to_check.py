"""routing_status(from_to=...): a from-to .xlsx compared with the route's -fromToList.xml
(standard-library .xlsx reader, wire-by-wire diff, file dates). No execution server needed."""
import os
import sys
import time
import zipfile

_ADAPTER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ADAPTER_DIR)
import server  # noqa: E402

HEADERS = ["Wire", "Spec", "From Ref", "Partno", "Pin", "To Ref", "Partno", "Pin", "Color"]


def _col(i: int) -> str:
    s = ""
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def write_xlsx(path, rows):
    """Minimal .xlsx: row 1 empty, headers on row 2 (as SOLIDWORKS wants), inline strings and
    numbers, plus a second sheet that must be ignored."""
    def cell(ref, v):
        if isinstance(v, (int, float)):
            return f'<c r="{ref}"><v>{v}</v></c>'
        return f'<c r="{ref}" t="inlineStr"><is><t>{v}</t></is></c>'

    body = []
    for r, row in enumerate([HEADERS] + rows, start=2):
        cells = "".join(cell(f"{_col(c)}{r}", v) for c, v in enumerate(row, start=1) if v != "")
        body.append(f'<row r="{r}">{cells}</row>')
    sheet = ('<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             f'<sheetData>{"".join(body)}</sheetData></worksheet>')
    other = ('<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Wire</t></is></c></row>'
             '<row r="2"><c r="A2" t="inlineStr"><is><t>W99</t></is></c></row></sheetData></worksheet>')
    wb = ('<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
          '<sheet name="From-To" sheetId="1" r:id="rId1"/><sheet name="Notes" sheetId="2" r:id="rId2"/>'
          '</sheets></workbook>')
    rels = ('<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="worksheet" Target="worksheets/sheet2.xml"/></Relationships>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", wb)
        z.writestr("xl/_rels/workbook.xml.rels", rels)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
        z.writestr("xl/worksheets/sheet2.xml", other)


def write_route_list(path, wires):
    data = []
    for w in wires:
        name, spec, fr, fp, fpin, tr, tp, tpin, col = w
        data.append(
            "    <fromToData>\n"
            f"        <wireName value='{name}'/>\n        <colour value='{col}'/>\n"
            f"        <partNumber value='{spec}'/>\n        <fromCompRef value='{fr}'/>\n"
            f"        <fromPinRef value='{fpin}'/>\n        <fromCompPart value='{fp}'/>\n"
            f"        <toCompRef value='{tr}'/>\n        <toPinRef value='{tpin}'/>\n"
            f"        <toCompPart value='{tp}'/>\n    </fromToData>\n")
    path.write_text("<?xml version='1.0' encoding='UTF-8' ?>\n"
                    "<fromToList xmlns='http://www.solidworks.com/fromToList'>\n"
                    "    <version value='3'/>\n" + "".join(data) + "</fromToList>\n", encoding="utf-8")


ROWS = [["W1", "WIRE-A", "P1", "PLUG-1", 1, "X1", "LUG-1", 1, "Orange"],
        ["W2", "WIRE-A", "P1", "PLUG-1", 2, "X2", "LUG-1", 1, "Orange"]]


def _setup(tmp_path, xlsx_rows, route_rows, list_older=True):
    route_file = tmp_path / "Harness_1-Top.SLDASM"
    route_file.write_bytes(b"")
    xml = tmp_path / "Harness_1-Top-fromToList.xml"
    write_route_list(xml, route_rows)
    xlsx = tmp_path / "Top_SW_FromTo.xlsx"
    write_xlsx(xlsx, xlsx_rows)
    now = time.time()
    os.utime(xml, (now - 100, now - 100) if list_older else (now + 100, now + 100))
    os.utime(xlsx, (now, now))
    pl = {"route_assemblies": [{"component": "Harness_1-Top-1", "file": str(route_file)}]}
    return pl, str(xlsx)


def test_xlsx_reader_reads_first_sheet_only(tmp_path):
    p = tmp_path / "a.xlsx"
    write_xlsx(p, ROWS)
    wires = server._from_to_file_wires(str(p))
    assert sorted(wires) == ["W1", "W2"]
    assert wires["W2"]["from_pin"] == "2" and wires["W1"]["to_part"] == "LUG-1"


def test_in_sync_but_newer_file(tmp_path):
    pl, xlsx = _setup(tmp_path, ROWS, [r[:] for r in ROWS], list_older=True)
    r = server._from_to_check(pl, "Harness_1-Top-1", xlsx)
    assert r["in_sync"] is True and r["newer_than_import"] is True
    assert "newer than the import" in r["action"]


def test_in_sync_and_not_newer(tmp_path):
    pl, xlsx = _setup(tmp_path, ROWS, [r[:] for r in ROWS], list_older=False)
    r = server._from_to_check(pl, "Harness_1-Top-1", xlsx)
    assert r["in_sync"] is True and r["newer_than_import"] is False and r["action"] == "none"


def test_changed_added_removed(tmp_path):
    route_rows = [["W1", "WIRE-A", "P1", "PLUG-1", 1, "X1", "LUG-OLD", 1, "orange"],
                  ["W3", "WIRE-A", "P1", "PLUG-1", 3, "X3", "LUG-1", 1, "Orange"]]
    pl, xlsx = _setup(tmp_path, ROWS, route_rows)
    r = server._from_to_check(pl, "Harness_1-Top-1", xlsx)
    assert r["in_sync"] is False
    assert r["added"] == ["W2"] and r["removed"] == ["W3"]
    assert r["changed"] == [{"wire": "W1", "route_vs_file": {"to_part": ["LUG-OLD", "LUG-1"]}}]  # colour case ignored
    assert r["action"].startswith("re-import")


def test_unknown_route(tmp_path):
    pl, xlsx = _setup(tmp_path, ROWS, ROWS)
    assert "error" in server._from_to_check(pl, "Harness_9-Other-1", xlsx)
