import re

import pytest
from docx.oxml import parse_xml

from praxis.intake import word as module
from praxis.intake.contracts import IntakeRefused
from praxis.intake.word import extract_docx
from tests.intake.builders import W, repack, word, word_xml

DRAWING = "<w:r><w:drawing/></w:r>"


def flags(data: bytes) -> dict[str, int]:
    return {flag.code: flag.count for flag in extract_docx(data).flags}


def refusal(data: bytes) -> str:
    with pytest.raises(IntakeRefused) as caught:
        extract_docx(data)
    return caught.value.code


def in_paragraph(xml: str) -> bytes:
    return word_xml(f"<w:p {W}>{xml}</w:p>")


# --- Text, headings and tables ------------------------------------------------------


def test_headings_paragraphs_and_tables_in_order() -> None:
    def fill(document) -> None:
        document.add_heading("Refund policy", 0)
        document.add_paragraph("General rule.")
        document.add_heading("Limits", 1)
        document.add_paragraph("Below the table.")
        table = document.add_table(3, 3)
        for r, row in enumerate(table.rows):
            for c, cell in enumerate(row.cells):
                cell.text = f"r{r}c{c}"
        table.cell(0, 0).merge(table.cell(0, 1)).text = "wide"
        table.cell(1, 0).merge(table.cell(2, 0)).text = "tall"
        document.add_heading("Fraud", 2)
        document.add_paragraph("Escalate.")
        document.add_heading("Contact", 1)

    extraction = extract_docx(word(fill))
    assert extraction.flags == ()
    seen = [
        (s.heading_path, s.text, s.locator.first, s.locator.last, s.locator.rows)
        for s in extraction.sections
    ]
    title = "Refund policy"
    assert seen == [
        ((title,), "Refund policy\nGeneral rule.", 1, 2, None),
        ((title, "Limits"), "Limits\nBelow the table.", 3, 4, None),
        (
            (title, "Limits"),
            "wide | r0c2\ntall | r1c1 | r1c2\n | r2c1 | r2c2",
            5,
            5,
            (1, 3),
        ),
        ((title, "Limits", "Fraud"), "Fraud\nEscalate.", 6, 7, None),
        ((title, "Contact"), "Contact", 8, 8, None),
    ]
    assert extraction.sections[2].locator.table == 1


def test_nested_table_and_custom_heading_style() -> None:
    def fill(document) -> None:
        style = document.styles.add_style("Policy Heading", 1)
        style.base_style = document.styles["Heading 2"]
        document.add_paragraph("Scope", style="Policy Heading")
        cell = document.add_table(1, 1).cell(0, 0)
        cell.text = "outer"
        cell.add_table(1, 2).cell(0, 1).text = "inner"

    extraction = extract_docx(word(fill))
    assert extraction.flags == ()
    assert [s.heading_path for s in extraction.sections] == [("Scope",)] * 2
    assert extraction.sections[1].text == "outer | inner"


def test_long_table_is_split_by_rows() -> None:
    def fill(document) -> None:
        table = document.add_table(60, 1)
        for number, row in enumerate(table.rows, start=1):
            row.cells[0].text = f"row {number} " + "x" * 90

    sections = extract_docx(word(fill)).sections
    assert len(sections) > 1
    rows = [s.locator.rows for s in sections]
    assert rows[0][0] == 1 and rows[-1][1] == 60
    assert all(a[1] + 1 == b[0] for a, b in zip(rows, rows[1:]))


# --- Nothing is lost silently --------------------------------------------------------

TEXT = "<w:r><w:t>skipped</w:t></w:r>"  # 7 characters
BOX = (
    "<w:r><mc:AlternateContent xmlns:mc='http://schemas.openxmlformats.org/"
    "markup-compatibility/2006'><mc:Choice Requires='wps'><w:drawing>"
    f"<w:txbxContent><w:p>{TEXT}</w:p></w:txbxContent></w:drawing></mc:Choice>"
    f"<mc:Fallback><w:pict><w:txbxContent><w:p>{TEXT}</w:p></w:txbxContent>"
    "</w:pict></mc:Fallback></mc:AlternateContent></w:r>"
)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (
            in_paragraph(f"<w:ins w:id='1' w:author='a'>{TEXT}</w:ins>"),
            {"tracked_changes": 1, "text_not_extracted": 7},
        ),
        (
            in_paragraph(
                "<w:del w:id='1' w:author='a'><w:r><w:delText>gone"
                "</w:delText></w:r></w:del>"
            ),
            {"tracked_changes": 1},
        ),
        (
            word_xml(
                f"<w:sdt {W}><w:sdtContent><w:p>{TEXT}</w:p></w:sdtContent>"
                "</w:sdt>"
            ),
            {"text_not_extracted": 7},
        ),
        (in_paragraph(BOX), {"text_not_extracted": 7}),
        (in_paragraph(DRAWING), {"images": 1}),
        (
            in_paragraph("<w:r><w:commentReference w:id='0'/></w:r>"),
            {"comments": 1},
        ),
        (
            in_paragraph("<w:r><w:footnoteReference w:id='2'/></w:r>"),
            {"footnotes": 1},
        ),
        (
            in_paragraph(
                "<w:r><w:rPr><w:vanish/></w:rPr><w:t>secret</w:t></w:r>"
                "<w:r><w:rPr><w:vanish w:val='0'/></w:rPr><w:t>shown</w:t></w:r>"
            ),
            {"hidden_text": 1},
        ),
        (
            in_paragraph("<w:r><w:t>a\u200bb</w:t></w:r>"),
            {"hidden_characters": 1},
        ),
    ],
    ids=[
        "tracked insertion",
        "tracked deletion",
        "content control",
        "text box",
        "image",
        "comment",
        "footnote",
        "hidden text",
        "hidden characters",
    ],
)
def test_warnings(data, expected) -> None:
    assert flags(data) == expected


def test_skipped_text_is_really_absent_and_hidden_text_present() -> None:
    def text(data):
        return " ".join(s.text for s in extract_docx(data).sections)

    assert "skipped" not in text(in_paragraph(BOX))
    hidden = "<w:r><w:rPr><w:vanish/></w:rPr><w:t>secret</w:t></w:r>"
    assert "secret" in text(in_paragraph(hidden))


def test_numbers_that_word_calculates_are_reported() -> None:
    def fill(document) -> None:
        document.add_paragraph("one", style="List Number")
        document.add_paragraph("two", style="List Number")
        document.add_paragraph("dot", style="List Bullet")

    assert flags(word(fill)) == {"automatic_numbering": 2}


def test_header_text_is_reported_but_an_empty_header_is_not() -> None:
    def fill(document) -> None:
        document.add_paragraph("Body.")
        document.sections[0].header.paragraphs[0].text = "Confidential"
        document.sections[0].footer.is_linked_to_previous = False

    assert flags(word(fill)) == {"headers_footers": 1}


# --- Unsafe and broken files -----------------------------------------------------------

PLAIN = word(lambda document: document.add_paragraph("hunter2"))


def with_entry(name: str, content: bytes) -> bytes:
    return repack(PLAIN, lambda entries: entries.update({name: content}))


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (with_entry("word/vbaProject.bin", b"x"), "macros"),
        (
            repack(
                PLAIN,
                lambda e: e.update(
                    {
                        "[Content_Types].xml": e["[Content_Types].xml"]
                        + b"<!-- macroEnabled -->"
                    }
                ),
            ),
            "macros",
        ),
        (with_entry("x.xml", b"<!DOCTYPE a>"), "unsafe_archive"),
        (with_entry("x.bin", "<!DOCTYPE a>".encode("utf-16")), "unsafe_archive"),
        (
            with_entry("x.xml", b"<?xml version='1.0' encoding='utf-7'?><a/>"),
            "unsafe_archive",
        ),
        (repack(PLAIN, lambda e: e.pop("[Content_Types].xml")), "type_mismatch"),
        (
            with_entry("[Content_Types].xml", b"<Types>a spreadsheet</Types>"),
            "type_mismatch",
        ),
        (with_entry("word/document.xml", b"<broken"), "damaged"),
        (PLAIN[: len(PLAIN) // 2], "damaged"),
        (word(lambda document: None), "no_extractable_text"),
    ],
    ids=[
        "macro file",
        "macro type",
        "doctype",
        "doctype in utf-16",
        "odd encoding",
        "not an office file",
        "not a word file",
        "broken xml",
        "truncated",
        "no text",
    ],
)
def test_refused(data, code) -> None:
    assert refusal(data) == code


def test_entry_limit(monkeypatch) -> None:
    count = len(re.findall(b"PK\x01\x02", PLAIN))
    monkeypatch.setattr(module, "MAX_ENTRIES", count)
    assert extract_docx(PLAIN).sections
    monkeypatch.setattr(module, "MAX_ENTRIES", count - 1)
    assert refusal(PLAIN) == "unsafe_archive"


def test_archive_that_unpacks_to_too_much() -> None:
    bomb = with_entry("word/media/big.bin", bytes(module.MAX_UNPACKED_BYTES))
    assert len(bomb) < 200_000
    assert refusal(bomb) == "unsafe_archive"


def test_false_declared_size_does_not_help() -> None:
    size = 20_000_000
    data = with_entry("big.bin", bytes(size))
    lie = data.replace(size.to_bytes(4, "little"), (10).to_bytes(4, "little"))
    assert lie != data
    assert refusal(lie) in ("damaged", "unsafe_archive")


def test_entities_are_never_expanded() -> None:
    """The second barrier, behind the DOCTYPE check."""
    element = parse_xml('<!DOCTYPE a [<!ENTITY e "hunter2">]><a>&e;</a>')
    assert "hunter2" not in "".join(element.itertext())
