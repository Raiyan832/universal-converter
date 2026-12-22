"""Legacy spreadsheet fixtures assembled independently and opened in Calc."""

from __future__ import annotations

import json
from pathlib import Path

import openpyxl
import pytest

from converter.detect import detect
from converter.domain import Problem

from .factory import CSV, command, write

DIF = 'TABLE\n0,1\n"Data"\nVECTORS\n0,3\n""\nTUPLES\n0,2\n""\nDATA\n0,0\n""\n'
HEADER = '-1,0\nBOT\n1,0\n"city"\n1,0\n"count"\n1,0\n"active"\n'
ROW = '-1,0\nBOT\n1,0\n"München"\n0,-1.25E+2\nV\n0,1\nTRUE\n'
END = "-1,0\nEOD\n"


def result_rows(result):
    return json.loads(Path(result.path).read_text("utf-8"))


@pytest.mark.parametrize("swapped", [True, False])
def test_dif_from_windows(tmp_path, run_job, swapped):
    header = DIF.replace("0,3", "0,2").replace("TUPLES\n0,2", "TUPLES\n0,3") if swapped else DIF
    src = write(tmp_path / "data.txt", header + HEADER + ROW + END, "cp1252")
    info = detect(src, {})
    assert (info.kind, info.fmt, info.details["encoding"]) == ("table", "dif", "cp1252")
    out = run_job(src, "table:json")
    data = result_rows(out)
    assert data == [dict(city="München", count=-125, active=True)]
    assert data[0]["active"] is True
    assert swapped == any("reverses" in msg for msg in out.warnings)


def test_dif_calc_boolean_and_empty(tmp_path, run_job):
    row = ROW.replace("0,1\nTRUE", "0,FALSE\nV").replace("München", "")
    src = write(tmp_path / "data", DIF + HEADER + row + END)
    (result,) = result_rows(run_job(src, "table:json"))
    assert result["city"] == "" and result["active"] is False
    assert result["count"] == -125


def test_strict_legacy_charset(tmp_path, run_job):
    src = write(tmp_path / "city.csv", CSV)
    with pytest.raises(Problem, match="1252") as err:
        run_job(src, "table:dif")
    assert err.value.code == "encoding"
    result = run_job(src, "table:dif", encoding="utf-8")
    assert b"VECTORS\r\n0,3" in Path(result.path).read_bytes()
    assert result_rows(run_job(result.path, "table:json"))[1]["city"] == "東京"


@pytest.mark.parametrize("fmt", ["dif", "slk"])
def test_types_and_escapes(tmp_path, run_job, fmt):
    row = {
        "name": 'a "quoted" value;;\nnext line\t',
        "n": -0.125,
        "truth": True,
        "false": False,
        "id": "00123",
        "empty": None,
    }
    src = write(tmp_path / "records.json", json.dumps([row]))
    out = run_job(src, "table:" + fmt, **({"slk_logical": True} if fmt == "slk" else {}))
    assert out.verification["rows"] == 1 and out.verification["columns"] == 6
    assert len(out.verification["values_sha256"]) == 64
    (again,) = result_rows(run_job(out.path, "table:json"))
    if fmt == "dif":
        row["empty"] = ""
    assert row == again
    assert again["truth"] is True and again["false"] is False
    assert not list(tmp_path.rglob("cells-*"))


def test_slk_out_of_order_sparse_and_format_position(tmp_path, run_job):
    src = write(
        tmp_path / "other.csv",
        'ID;PWXL;N;E\nP;PGeneral\nB;Y3;X3;D0 0 2 2\nC;X1;Y1;K"Label"\n'
        'C;Y3;K"New\x1b :line;;A"\nC;X2;Y1;K"Score"\nF;P1;Y2\nC;K4.5\n'
        'C;X3;Y1;K"Complete"\nC;Y2;KTRUE\nC;KFALSE;Y3\nC;X1;Y2;K"Test\x1b#;ok"\nE\n',
    )
    assert detect(src, {}).fmt == "slk"
    records = result_rows(run_job(src, "table:json"))
    assert records == [
        {"Label": "Test;ok", "Score": 4.5, "Complete": True},
        {"Label": "New\nline;A", "Score": None, "Complete": False},
    ]


def test_read_cached_values_never_expressions(tmp_path, run_job):
    src = write(
        tmp_path / "cache.slk", 'ID;PExample\nC;Y1;X1;K"Computed"\nC;Y2;K7;E2+3\nC;Y3;K"=2+3"\nE\n'
    )
    result = run_job(src, "table:xlsx")
    assert any("cached" in text for text in result.warnings)
    book = openpyxl.load_workbook(result.path)
    try:
        assert book.active["A2"].value == 7
        assert book.active["A3"].value == "=2+3"
        assert book.active["A3"].data_type == "s"
    finally:
        book.close()
    saved = run_job(src, "table:slk")
    assert ";E2+3" not in Path(saved.path).read_text("utf-8")


@pytest.mark.parametrize(
    "content",
    [
        DIF + HEADER + ROW,
        DIF + HEADER + END,
        DIF + HEADER + ROW + END + "extra",
        DIF + HEADER + ROW.replace("0,1\nTRUE", "0,0\nTRUE") + END,
        DIF + HEADER + ROW.replace("-1.25E+2", "1e9999") + END,
        DIF + HEADER + ROW.replace('"München"', '"München') + END,
        DIF + HEADER + ROW.replace("-1.25E+2", "1e-9999") + END,
        "ID;PExample\nO;E\nC;K2\nE\n",
        'ID;PExample\nC;K"Column"\nC;Y2;E2+3\nE\n',
        'ID;PExample\nC;K"Column"\nC;Y2;K1\nC;Y2;K2\nE\n',
        'ID;PExample\nC;K"Column"\nC;Y2;K1',
        'ID;PExample\nC;K"Column"\nC;Y2;K1\nE\nC;K3',
        'ID;PExample\nC;K"Column"\nC;Y800000;X10000;K1\nE\n',
        'ID;PExample\nC;K"Column"\nC;Y0;K2\nE\n',
        'ID;PExample\nC;K"Column"\nC;Y2;K"unterminated\nE\n',
        'ID;PExample\nC;K"Column"\nC;Y2;K"a\x1bNXz"\nE\n',
    ],
)
def test_legacy_rejects_ambiguous_or_damaged_input(tmp_path, run_job, content):
    src = write(tmp_path / "legacy", content)
    with pytest.raises(Problem):
        run_job(src, "table:json")
    assert not list(tmp_path.rglob("cells-*"))


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("fmt", ["slk", "dif"])
def test_open_generated_sheet_in_calc(tmp_path, run_job, engines, fmt):
    if not engines["soffice"]:
        pytest.skip("LibreOffice unavailable")
    # Only this generated values-only file is given to the separate reader.
    row = {
        "city": "東京" if fmt == "slk" else "Montréal",
        "code": "00123",
        "amount": 34.25,
        "line": 'quoted "x";\nmore',
        "literal": "=2+3",
        "truth": True,
        "false": False,
    }
    src = write(tmp_path / "in.json", json.dumps([row]))
    export = run_job(src, "table:" + fmt)
    tool = Path(engines["soffice"])
    console = tool.with_suffix(".com")
    extensions = tmp_path / "no-extensions"
    extensions.mkdir()
    command(
        console if console.is_file() else tool,
        "-env:UserInstallation=" + (tmp_path / "private-profile").as_uri(),
        "-env:BUNDLED_EXTENSIONS=" + extensions.as_uri(),
        "--headless",
        "--nologo",
        "--norestore",
        "--nodefault",
        "--nofirststartwizard",
        "--convert-to",
        "xlsx",
        "--outdir",
        tmp_path,
        export.path,
    )
    book = openpyxl.load_workbook(tmp_path / "result.xlsx")
    try:
        assert list(book.active.values) == [tuple(row), tuple(row.values())]
        assert book.active["E2"].data_type == "s"
    finally:
        book.close()


def test_id_column_header_does_not_imply_sylk(tmp_path, run_job):
    src = write(tmp_path / "id.csv", "ID;Person\nC;Alice\nD;Blake\n")
    assert detect(src, {}).fmt == "csv"
    assert result_rows(run_job(src, "table:json", delimiter=";")) == [
        {"ID": "C", "Person": "Alice"},
        {"ID": "D", "Person": "Blake"},
    ]
