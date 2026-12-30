"""Text of a Word file (.docx): safety checks first, then python-docx.

python-docx leaves out text it does not model, such as tracked insertions,
content controls and text boxes. So the text we took is compared with all the
text in the document body, and a difference is reported.
"""

import re
import zipfile
from collections.abc import Iterator
from importlib.metadata import version
from io import BytesIO
from typing import Any

import docx
from docx.document import Document
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from lxml import etree

from praxis.intake.contracts import (
    BlockLocator,
    Extraction,
    Flag,
    FlagCode,
    IntakeRefused,
    Section,
)
from praxis.intake.normalize import Unit, clean, heading_label, pack

EXTRACTOR = (
    f"python-docx {version('python-docx')}, lxml {version('lxml')}, "
    "praxis docx 1"
)
MAX_ENTRIES = 1_000
MAX_UNPACKED_BYTES = 50_000_000

_DOCTYPES = [
    "<!DOCTYPE".encode(name) for name in ("ascii", "utf-16-le", "utf-16-be")
]
_ENCODING = re.compile(rb"""<\?xml[^>]*encoding\s*=\s*["']([^"']*)""")
_SAFE_ENCODINGS = {b"utf-8", b"utf-16", b"us-ascii"}


def extract_docx(data: bytes) -> Extraction:
    try:
        _check_archive(data)
        return _Reader(docx.Document(BytesIO(data))).extraction()
    except (IntakeRefused, MemoryError):
        raise
    except Exception:  # a parser may raise anything on a broken file
        raise IntakeRefused("damaged") from None


# --- Before parsing --------------------------------------------------------------


def _check_archive(data: bytes) -> None:
    with zipfile.ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        if len(entries) > MAX_ENTRIES or len(set(names)) != len(names):
            raise IntakeRefused("unsafe_archive")
        if "[Content_Types].xml" not in names:
            raise IntakeRefused("type_mismatch")
        room = MAX_UNPACKED_BYTES
        for entry in entries:
            if entry.flag_bits & 1:
                raise IntakeRefused("encrypted")
            # Counted while unpacking: the size an archive declares may lie.
            with archive.open(entry) as file:
                content = file.read(room + 1)
            room -= len(content)
            if room < 0:
                raise IntakeRefused("unsafe_archive")
            _check_entry(entry.filename, content)


def _check_entry(name: str, content: bytes) -> None:
    if name.lower().endswith("vbaproject.bin"):
        raise IntakeRefused("macros")
    if name == "[Content_Types].xml":
        if b"macroEnabled" in content:
            raise IntakeRefused("macros")
        if b"wordprocessingml.document.main" not in content:
            raise IntakeRefused("type_mismatch")
    # Without a DOCTYPE there are no entities to expand or fetch. An unusual
    # encoding could hide one from this search.
    declared = _ENCODING.match(content[:200].lstrip(b"\xef\xbb\xbf"))
    if any(mark in content for mark in _DOCTYPES) or (
        declared and declared[1].lower() not in _SAFE_ENCODINGS
    ):
        raise IntakeRefused("unsafe_archive")


# --- Queries ---------------------------------------------------------------------

_NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
}
# Word stores a drawing twice, the second time as a fallback for old versions.
_ONCE = "not(ancestor::mc:Fallback)"


def _query(expression: str) -> etree.XPath:
    return etree.XPath(expression, namespaces=_NS)


_ALL_TEXT = _query(f".//w:t[{_ONCE}] | .//m:t[{_ONCE}]")
_TAKEN_TEXT = _query("w:r/w:t | w:hyperlink/w:r/w:t")  # as python-docx does
_NUMBERING = _query("w:pPr/w:numPr")
_FORMATS = _query(
    "w:abstractNum[@w:abstractNumId = "
    "../w:num[@w:numId = $num]/w:abstractNumId/@w:val]"
    "/w:lvl[@w:ilvl = $level]/w:numFmt/@w:val"
)
_COUNTED: dict[FlagCode, etree.XPath] = {
    # A drawing that only holds a text box is covered by the text check.
    "images": _query(
        ".//*[self::w:drawing or self::w:pict or self::w:object]"
        f"[{_ONCE}][not(.//w:txbxContent)]"
    ),
    "tracked_changes": _query(
        ".//*[self::w:ins or self::w:del or self::w:moveFrom or self::w:moveTo]"
    ),
    "comments": _query(".//w:commentReference"),
    "footnotes": _query(".//w:footnoteReference | .//w:endnoteReference"),
    "hidden_text": _query(
        ".//w:r[w:rPr/w:vanish[not(@w:val = '0' or @w:val = 'false')]]"
    ),
}


def _visible(elements: list[Any]) -> int:
    return sum(len("".join((item.text or "").split())) for item in elements)


# --- Reading ---------------------------------------------------------------------


class _Reader:
    def __init__(self, document: Document) -> None:
        self._document = document
        self._parts = {
            str(part.partname): getattr(part, "element", None)
            for part in document.part.package.iter_parts()
        }
        self._sections: list[Section] = []
        self._taken = self._hidden = self._numbered = 0

    def extraction(self) -> Extraction:
        path: list[tuple[int, str]] = []
        waiting: list[Unit] = []
        tables = 0

        def flush() -> None:
            for unit in pack(waiting):
                self._add(path, unit, BlockLocator(first=unit.first, last=unit.last))
            waiting.clear()

        for block, item in enumerate(self._document.iter_inner_content(), 1):
            if isinstance(item, Table):
                flush()
                tables += 1
                for unit in pack(self._rows(item)):
                    place = BlockLocator(
                        first=block,
                        last=block,
                        table=tables,
                        rows=(unit.first, unit.last),
                    )
                    self._add(path, unit, place)
                continue
            text = self._text(item)
            level = _heading_level(item)
            if level is not None and text.strip():
                flush()
                path = [entry for entry in path if entry[0] < level]
                path.append((level, heading_label(text)))
            if text.strip():
                waiting.append(Unit(text, block, block))
        flush()
        if not self._sections:
            raise IntakeRefused("no_extractable_text")
        return Extraction(
            extractor=EXTRACTOR,
            sections=tuple(self._sections),
            flags=tuple(self._flags()),
        )

    def _add(
        self, path: list[tuple[int, str]], unit: Unit, place: BlockLocator
    ) -> None:
        self._sections.append(
            Section(
                ordinal=len(self._sections) + 1,
                heading_path=tuple(label for _, label in path),
                locator=place,
                text=unit.text,
            )
        )

    def _text(self, paragraph: Paragraph) -> str:
        self._taken += _visible(_TAKEN_TEXT(paragraph._p))
        self._numbered += self._is_numbered(paragraph)
        text, hidden = clean(paragraph.text)
        self._hidden += hidden
        return text

    def _rows(self, table: Table) -> Iterator[Unit]:
        """One line per row. A merged cell appears once, where it starts."""
        for number, row in enumerate(table._tbl.tr_lst, start=1):
            cells = [
                ""
                if cell.vMerge == "continue"
                else self._cell(_Cell(cell, table))
                for cell in row.tc_lst
            ]
            if any(cells):
                yield Unit(" | ".join(cells), number, number)

    def _cell(self, cell: _Cell) -> str:
        parts = []
        for item in cell.iter_inner_content():
            if isinstance(item, Table):
                parts += [unit.text for unit in self._rows(item)]
            else:
                parts.append(self._text(item))
        return " ".join(" ".join(parts).split())

    def _is_numbered(self, paragraph: Paragraph) -> bool:
        """Whether Word shows a calculated number, rather than a bullet."""
        numbering = self._parts.get("/word/numbering.xml")
        holders = [paragraph._p, *(s.element for s in _styles(paragraph))]
        found = next((n[0] for h in holders if (n := _NUMBERING(h))), None)
        if numbering is None or found is None or found.numId is None:
            return False
        level = found.ilvl.val if found.ilvl is not None else 0
        # Variables are compared as text, like the attributes they meet.
        formats = _FORMATS(
            numbering, num=str(found.numId.val), level=str(level)
        )
        return bool(formats) and formats[0] not in ("bullet", "none")

    def _flags(self) -> Iterator[Flag]:
        body = self._document.element.body
        counts: dict[FlagCode, int] = {
            code: len(query(body)) for code, query in _COUNTED.items()
        }
        counts["headers_footers"] = sum(
            _visible(_ALL_TEXT(element)) > 0
            for name, element in self._parts.items()
            if element is not None
            and re.fullmatch(r"/word/(header|footer)\d*\.xml", name)
        )
        counts["automatic_numbering"] = self._numbered
        counts["text_not_extracted"] = _visible(_ALL_TEXT(body)) - self._taken
        counts["hidden_characters"] = self._hidden
        for code, count in counts.items():
            if count > 0:
                yield Flag(code=code, count=count)


def _styles(paragraph: Paragraph) -> Iterator[Any]:
    """The paragraph's style and those it is based on, nearest first."""
    style, seen = paragraph.style, set()
    while style is not None and style.style_id not in seen:
        seen.add(style.style_id)
        yield style
        style = style.base_style


def _heading_level(paragraph: Paragraph) -> int | None:
    for style in _styles(paragraph):
        if style.name == "Title":
            return 0
        if match := re.fullmatch(r"Heading ([1-9])", style.name or ""):
            return int(match[1])
    return None
