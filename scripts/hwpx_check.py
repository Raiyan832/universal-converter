"""Optional interoperability trial using an independent writer outside the app.

Install scripts/hwpx-check.txt with --require-hashes --no-deps --only-binary=:all:
into the ignored build/hwpx-probe folder. The normal suite has no such dependency.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "build" / "hwpx-probe"))


def main():
    from docx import Document
    from hwpx import HwpxDocument

    from converter.discovery import discover
    from tests.factory import convert_fixture

    doc = HwpxDocument.new()
    title = "결과 보고서 — Analyst report"
    doc.add_paragraph(title)
    table = doc.add_table(2, 2)
    for n, text in enumerate(["Label", "Value", "Apple", "42"]):
        table.set_cell_text(n // 2, n % 2, text)
    doc.shapes.add_equation("x=17")
    doc.notes.add_footnote("Visible note")
    doc.add_paragraph("Closing chapter.", section=doc.add_section())
    tools = discover(False)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / "independent.hwpx"
        doc.save_to_path(source)
        out = convert_fixture(source, "document:txt", tools, root / "text", isolated=True)
        text = Path(out.path).read_text("utf-8").strip()
        expected = title + "\n\nLabel\tValue\nApple\t42\n\nx=17\n\n[Visible note]\n\nClosing chapter."
        if text != expected:
            raise ValueError("Changed HWPX body, order or note")
        editable = convert_fixture(source, "document:docx", tools, root / "word", isolated=True)
        word = Document(editable.path)
        if word.tables[0].cell(1, 1).text != "42" or title not in [p.text for p in word.paragraphs]:
            raise ValueError("HWPX table or Korean title did not survive DOCX reflow")
        print(
            "Independent HWPX generation passed. Checked ordered text, note, equation and editable DOCX."
        )


if __name__ == "__main__":
    main()
