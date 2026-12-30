"""What intake accepts, what it returns and why it refuses.

Every piece of source text gets an address that a person can check against the
original. Whatever could not be read is reported, never dropped silently.
"""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from praxis.workflow.config import PositiveInt
from praxis.workflow.fields import ContractModel, NonEmptyStr

# Placeholders until real documents have been tried.
MAX_FILE_BYTES = 5_000_000
MAX_DOCUMENTS = 5
MAX_TOTAL_CHARS = 120_000  # all documents together
MAX_SECTIONS = 1_000  # per document
MAX_SECTION_CHARS = 4_000
MAX_PDF_PAGES = 100

DocumentKind = Literal["pdf", "docx", "markdown", "text"]

RefusalCode = Literal[
    "empty",
    "file_too_large",
    "unsupported_type",
    "switched_off",
    "type_mismatch",
    "not_utf8",
    "encrypted",
    "macros",
    "damaged",
    "unsafe_archive",
    "too_many_pages",
    "too_much_text",
    "too_many_documents",
    "duplicate_document",
    "no_extractable_text",
    "extraction_timeout",
    "extraction_failed",
]

REFUSAL_TEXT: dict[RefusalCode, str] = {
    "empty": "there is no text in it",
    "file_too_large": f"larger than {MAX_FILE_BYTES:,} bytes",
    "unsupported_type": "only .pdf, .docx, .md and .txt are supported",
    "switched_off": "PDF and Word files are switched off here; paste the "
    "text, or use a .md or .txt file",
    "type_mismatch": "the content does not match the file type",
    "not_utf8": "the text is not UTF-8",
    "encrypted": "encrypted or password protected",
    "macros": "contains macros",
    "damaged": "could not be read; it may be damaged",
    "unsafe_archive": "unpacks to too much data or has forbidden contents",
    "too_many_pages": f"more than {MAX_PDF_PAGES} pages",
    "too_much_text": f"more than {MAX_TOTAL_CHARS:,} characters in total, or "
    f"more than {MAX_SECTIONS:,} sections in one document",
    "too_many_documents": f"more than {MAX_DOCUMENTS} documents",
    "duplicate_document": "the same document was added twice",
    "no_extractable_text": "no readable text; it may be a scan",
    "extraction_timeout": "reading it took too long",
    "extraction_failed": "the reader stopped unexpectedly",
}

FlagCode = Literal[
    "page_without_text",
    "form_fields",
    "annotations",
    "images",
    "tracked_changes",
    "comments",
    "footnotes",
    "headers_footers",
    "hidden_text",
    "automatic_numbering",
    "text_not_extracted",
    "embedded_html",
    "hidden_characters",
]

FLAG_TEXT: dict[FlagCode, str] = {
    "page_without_text": "page with little or no readable text",
    "form_fields": "form fields; their values are not included",
    "annotations": "annotations; their text is not included",
    "images": "images, charts or drawings; their content is not included",
    "tracked_changes": "tracked changes; insertions are not included",
    "comments": "comments; their text is not included",
    "footnotes": "footnotes or endnotes; their text is not included",
    "headers_footers": "headers or footers; their text is not included",
    "hidden_text": "text formatted as hidden; it IS included",
    "automatic_numbering": "automatically numbered paragraphs; the numbers "
    "are not included, so a reference such as 'see 3.2' may lead nowhere",
    "text_not_extracted": "characters in text boxes, content controls, "
    "insertions or similar; not included",
    "embedded_html": "HTML tags or comments; included as plain text",
    "hidden_characters": "invisible characters; removed",
}


class IntakeRefused(Exception):
    """The input was not accepted. Holds a code, never any document text."""

    def __init__(self, code: RefusalCode) -> None:
        self.code = code
        super().__init__(f"{code}: {REFUSAL_TEXT[code]}")


class PageLocator(ContractModel):
    """``page`` counts from the start of the file. It may differ from the
    number printed on the page.
    """

    kind: Literal["page"] = "page"
    page: PositiveInt
    part: PositiveInt  # a long page is split into parts


class BlockLocator(ContractModel):
    """Blocks are the paragraphs and tables of a Word file, in order."""

    kind: Literal["block"] = "block"
    first: PositiveInt
    last: PositiveInt
    table: PositiveInt | None = None
    rows: tuple[PositiveInt, PositiveInt] | None = None


class LineLocator(ContractModel):
    kind: Literal["line"] = "line"
    first: PositiveInt
    last: PositiveInt


Locator = Annotated[
    PageLocator | BlockLocator | LineLocator, Field(discriminator="kind")
]


class Section(ContractModel):
    ordinal: PositiveInt
    heading_path: tuple[NonEmptyStr, ...] = ()  # labels, shortened if long
    locator: Locator
    # Not NonEmptyStr: that would strip the indentation of a first line.
    text: Annotated[
        str, StringConstraints(min_length=1, max_length=MAX_SECTION_CHARS)
    ]


class Flag(ContractModel):
    """A warning: something the owner should know was skipped or changed."""

    code: FlagCode
    count: PositiveInt
    locator: Locator | None = None


class Extraction(ContractModel):
    """What an extractor returns."""

    extractor: NonEmptyStr  # name and version: other versions may differ
    sections: tuple[Section, ...]
    flags: tuple[Flag, ...] = ()


class ExtractedDocument(Extraction):
    name: NonEmptyStr  # for display only
    kind: DocumentKind
    origin: Literal["upload", "paste"]
    size_bytes: PositiveInt
    sha256: str  # of the original bytes

    @property
    def char_count(self) -> int:
        return char_count(self)


def char_count(extraction: Extraction) -> int:
    return sum(len(section.text) for section in extraction.sections)
