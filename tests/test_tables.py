"""Type, value, formula, schema, encoding and safety checks for tabular output."""

from __future__ import annotations

import csv
import json
import tomllib
from pathlib import Path

import openpyxl
import pytest
import yaml

from converter import client
from converter.domain import Problem, Request

from .factory import CSV, write


def read_csv(path):
    with Path(path).open("r", newline="", encoding="utf-8-sig") as f:
        return list(csv.reader(f))


@pytest.mark.parametrize(
    "extension", ["tsv", "json", "jsonl", "toml", "xml", "yaml", "xlsx", "ods", "parquet", "arrow", "slk"]
)
def test_table_roundtrip(tmp_path, run_job, extension):
    file = write(tmp_path / "in.csv", CSV)
    out = run_job(file, "table:" + extension)
    back = run_job(out.path, "table:csv")
    assert read_csv(back.path) == read_csv(file)


def test_sheet_selection_and_formula_fidelity(tmp_path, run_job):
    from openpyxl.styles import Font

    file = tmp_path / "workbook.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Math"
    ws.append(["Value", "Formula"])
    ws.append([8, "=A2*3"])
    ws["A1"].font = Font(bold=True, color="2460DD")
    ws["A2"].number_format = "0.00"
    ws.freeze_panes = "B2"
    ws2 = wb.create_sheet("データ")
    ws2.append(["City", "Temperature"])
    ws2.append(["Tokyo", 17.5])
    wb.save(file)
    out = run_job(file, "workbook:xlsx")
    converted = openpyxl.load_workbook(out.path)
    assert converted.sheetnames == ["Math", "データ"]
    assert converted["Math"]["B2"].value == "=A2*3"
    assert converted["Math"]["A1"].font.bold and converted["Math"].freeze_panes == "B2"
    assert converted["Math"]["A2"].number_format == "0.00"
    assert out.verification["formulas"] == 1
    converted.close()
    json_out = run_job(file, "table:json", sheet=2)
    assert json.loads(Path(json_out.path).read_text()) == [{"City": "Tokyo", "Temperature": 17.5}]
    with pytest.raises(Problem) as p:
        run_job(file, "table:csv", sheet=3)
    assert p.value.code == "settings"


def test_formula_protection_and_numbers(tmp_path, run_job):
    values = [
        {"name": "=2+2", "value": -2, "serial": "00019", "active": True, "account": 12345678901234567},
        {
            "name": "  @SUM(A1)",
            "value": -4,
            "serial": "00020",
            "active": False,
            "account": 12345678901234568,
        },
    ]
    file = write(tmp_path / "serial.json", json.dumps(values))
    csv_out = run_job(file, "table:csv")
    assert read_csv(csv_out.path)[1][0:3] == ["'=2+2", "-2", "00019"]
    assert read_csv(csv_out.path)[2][0] == "'  @SUM(A1)"
    assert any("Escaped 2" in warning for warning in csv_out.warnings)
    xlsx = run_job(file, "table:xlsx")
    book = openpyxl.load_workbook(xlsx.path)
    assert book.active["A2"].value == "=2+2" and book.active["A2"].data_type == "s"
    assert book.active["D2"].value is True and book.active["B2"].value == -2
    assert book.active["E2"].value == "12345678901234567"
    book.close()


def test_active_formulas_disabled(tmp_path, run_job):
    path = tmp_path / "linked.xlsx"
    book = openpyxl.Workbook()
    book.active["A1"] = '=HYPERLINK("https://example.invalid","open")'
    book.save(path)
    with pytest.raises(Problem) as e:
        run_job(path, "workbook:xlsx")
    assert e.value.code == "unsafe"


@pytest.mark.parametrize("ext", ["xml", "yaml", "toml"])
def test_nested_types(tmp_path, run_job, ext):
    data = {
        "status": True,
        "cities": ["Seoul", "서울"],
        "sub": {"ratio": 1.5, "count": 83, "note": "Café"},
    }
    file = write(tmp_path / "data.json", json.dumps(data))
    out = run_job(file, "data:" + ext)
    if ext == "toml":
        assert tomllib.loads(Path(out.path).read_text("utf-8")) == data
    if ext == "yaml":
        assert yaml.safe_load(Path(out.path).read_text("utf-8")) == data
    result = run_job(out.path, "data:json")
    assert json.loads(Path(result.path).read_text("utf-8")) == data


@pytest.mark.parametrize(
    "name,text,route,code",
    [
        ("x.csv", "bad,bad\n1,2\n", "table:json", "invalid"),
        ("x.csv", "a,b\n1\n", "table:tsv", "invalid"),
        ("x.json", '{"a":1,"a":2}', "data:yaml", "invalid"),
        ("x.yaml", "name: a\nname: b\n", "data:json", "invalid"),
        ("x.yaml", "repeat: &id [1,2]\nother: *id\n", "data:json", "unsafe"),
        ("x.json", '{"a":null}', "data:toml", "feature"),
        ("x.jsonl", '{"a":1}\n{"b":2}\n', "table:csv", "invalid"),
    ],
)
def test_invalid_data_has_reason(tmp_path, run_job, name, text, route, code):
    with pytest.raises(Problem) as err:
        run_job(write(tmp_path / name, text), route)
    assert err.value.code == code


def test_xml_resource_declarations_never_read(tmp_path, engines):
    path = write(
        tmp_path / "resource.xml",
        '<?xml version="1.0"?><!DOCTYPE note [<!ENTITY sample "example">]><note>&sample;</note>',
    )
    with pytest.raises(Problem) as e:
        client.convert(Request([client.inspect(path, engines)], "data:json", str(tmp_path)), engines)
    assert e.value.code in {"invalid", "unsafe"}
    assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize("compression", ["zstd", "snappy", "gzip", "none"])
def test_columnar_values_schema_and_large_batches(tmp_path, run_job, compression):
    import pyarrow as pa
    import pyarrow.parquet as pq

    path = tmp_path / "items.jsonl"
    with path.open("w", encoding="utf-8") as f:
        for i in range(18001):
            f.write(json.dumps({"index": i, "child": {"score": i / 3}, "valid": i % 7 != 0}) + "\n")
    compressed = run_job(path, "table:parquet", compression=compression)
    with pq.ParquetFile(compressed.path, page_checksum_verification=True) as pf:
        assert pf.metadata.num_rows == 18001
        assert pf.metadata.num_row_groups >= 3
        data = pf.read()
    assert data["index"][0].as_py() == 0 and data["index"][-1].as_py() == 18000
    assert data["valid"][7].as_py() is False and data["child"][-1].as_py() == {"score": 6000.0}
    converted = run_job(compressed.path, "table:arrow")
    with pa.memory_map(converted.path, "r") as source:
        table = pa.ipc.open_file(source).read_all()
        assert table.equals(data)
