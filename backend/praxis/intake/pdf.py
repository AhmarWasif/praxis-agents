"""Text of a PDF, page by page.

Reading order comes from the file. Columns and tables can come out in the wrong
order, and nothing here can detect that.
"""

from io import BytesIO
from typing import Any

import pypdf
from pypdf.errors import LimitReachedError

from praxis.intake.contracts import (
    MAX_PDF_PAGES,
    Extraction,
    Flag,
    IntakeRefused,
    PageLocator,
    Section,
)
from praxis.intake.normalize import clean, pack, paragraphs

EXTRACTOR = f"pypdf {pypdf.__version__}, praxis pdf 1"

# Fewer visible characters than this, and the page is probably a picture.
_FEW_CHARS = 20


def extract_pdf(data: bytes) -> Extraction:
    try:
        return _extract(data)
    except (IntakeRefused, MemoryError):
        raise
    except LimitReachedError:
        raise IntakeRefused("unsafe_archive") from None
    except Exception:  # a parser may raise anything on a broken file
        raise IntakeRefused("damaged") from None


def _extract(data: bytes) -> Extraction:
    reader = pypdf.PdfReader(BytesIO(data))
    if reader.is_encrypted:
        raise IntakeRefused("encrypted")
    if len(reader.pages) > MAX_PDF_PAGES:
        raise IntakeRefused("too_many_pages")

    sections: list[Section] = []
    flags: list[Flag] = []
    for number, page in enumerate(reader.pages, start=1):
        text, hidden = clean(page.extract_text())
        counts = {
            "page_without_text": len("".join(text.split())) < _FEW_CHARS,
            "images": _images(page),
            "annotations": _annotations(page),
            "hidden_characters": hidden,
        }
        place = PageLocator(page=number, part=1)
        flags += [
            Flag(code=code, count=int(count), locator=place)
            for code, count in counts.items()
            if count
        ]
        for part, unit in enumerate(pack(paragraphs(text.split("\n"))), 1):
            sections.append(
                Section(
                    ordinal=len(sections) + 1,
                    locator=PageLocator(page=number, part=part),
                    text=unit.text,
                )
            )
    if not sections:
        raise IntakeRefused("no_extractable_text")

    form = _value(reader.trailer["/Root"], "/AcroForm") or {}
    if fields := _value(form, "/Fields"):
        flags.append(Flag(code="form_fields", count=len(fields)))
    return Extraction(
        extractor=EXTRACTOR, sections=tuple(sections), flags=tuple(flags)
    )


def _value(holder: Any, key: str) -> Any:
    """The value itself, also if the file stores only a reference to it."""
    value = holder.get(key)
    return value.get_object() if value is not None else None


def _images(page: Any) -> int:
    """Images placed directly on the page. Nested ones are not counted."""
    items = _value(_value(page, "/Resources") or {}, "/XObject") or {}
    return sum(_value(items, name).get("/Subtype") == "/Image" for name in items)


def _annotations(page: Any) -> int:
    kinds = [
        item.get_object().get("/Subtype") for item in _value(page, "/Annots") or ()
    ]
    # Links need no text, and form fields are reported separately.
    return sum(kind not in ("/Link", "/Widget", "/Popup") for kind in kinds)
