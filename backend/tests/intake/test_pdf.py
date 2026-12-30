from io import BytesIO

import pypdf
import pytest

from praxis.intake import pdf as module
from praxis.intake.contracts import MAX_PDF_PAGES, IntakeRefused
from praxis.intake.pdf import extract_pdf
from tests.intake.builders import IMAGE, pdf

LINE = "Refunds need a receipt from the shop."


def flags(extraction) -> list[tuple]:
    return [
        (f.code, f.count, f.locator and f.locator.page) for f in extraction.flags
    ]


def refusal(data: bytes) -> str:
    with pytest.raises(IntakeRefused) as caught:
        extract_pdf(data)
    return caught.value.code


def test_text_and_pages() -> None:
    extraction = extract_pdf(pdf([LINE, "Second line."], ["Page two " + LINE]))
    assert [(s.locator.page, s.locator.part) for s in extraction.sections] == [
        (1, 1),
        (2, 1),
    ]
    assert extraction.sections[0].text == f"{LINE}\nSecond line."
    assert extraction.flags == ()
    assert extraction.extractor.startswith("pypdf 7.4.2")


def test_long_page_is_split_into_parts() -> None:
    lines = [f"{n:03} {LINE} {LINE}" for n in range(100)]
    sections = extract_pdf(pdf(lines, [LINE])).sections
    first = [s for s in sections if s.locator.page == 1]
    assert len(first) > 1
    assert [s.locator.part for s in first] == list(range(1, len(first) + 1))
    assert "\n".join(s.text for s in first) == "\n".join(lines)
    assert sections[-1].locator.page == 2


def test_page_without_text_is_reported() -> None:
    extraction = extract_pdf(pdf([LINE], [], ["Page 3"]))
    assert flags(extraction) == [
        ("page_without_text", 1, 2),
        ("page_without_text", 1, 3),
    ]


def test_images_annotations_and_form_fields_are_reported() -> None:
    notes = "/Annots [<< /Subtype /Text >> << /Subtype /Link >>]"
    data = pdf([LINE], extra=f"{IMAGE} {notes}", root="/AcroForm << /Fields [3 0 R] >>")
    assert flags(extract_pdf(data)) == [
        ("images", 1, 1),
        ("annotations", 1, 1),
        ("form_fields", 1, None),
    ]


def test_scan_without_any_text_is_refused() -> None:
    assert refusal(pdf([], [], extra=IMAGE)) == "no_extractable_text"


def test_page_limit() -> None:
    assert extract_pdf(pdf(*[[LINE]] * MAX_PDF_PAGES)).sections
    assert refusal(pdf(*[[LINE]] * (MAX_PDF_PAGES + 1))) == "too_many_pages"


def test_encrypted_even_with_an_empty_password() -> None:
    writer = pypdf.PdfWriter(clone_from=BytesIO(pdf([LINE])))
    writer.encrypt("", "owner", algorithm="RC4-128")
    out = BytesIO()
    writer.write(out)
    assert refusal(out.getvalue()) == "encrypted"


@pytest.mark.parametrize("data", [b"%PDF-1.7\nhunter2", b"%PDF-"])
def test_damaged(data) -> None:
    assert refusal(data) == "damaged"


def test_library_limits_are_reported_as_unsafe(monkeypatch) -> None:
    def explode(_):
        raise module.LimitReachedError("hunter2")

    monkeypatch.setattr(module, "_extract", explode)
    assert refusal(b"") == "unsafe_archive"
