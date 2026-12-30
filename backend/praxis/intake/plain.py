"""Plain text, pasted text and Markdown. Every section names its lines."""

import re
from collections.abc import Iterator

from praxis.intake.contracts import (
    Extraction,
    Flag,
    IntakeRefused,
    LineLocator,
    Section,
)
from praxis.intake.normalize import clean, heading_label, pack, paragraphs

EXTRACTOR = "praxis text 1"

# Kept simple on purpose: a clever pattern can take minutes on a hostile line.
_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*))?")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_IMAGE = re.compile(r"!\[[^\]]{0,500}\][(\[]|<img\b", re.I)
_HTML = re.compile(r"</?[a-z][a-z0-9-]*(?:\s[^<>]*)?/?>|<!--", re.I)


def extract_text(data: bytes) -> Extraction:
    lines, flags = _read(data)
    return _extraction([((), 1, lines)], flags)


def extract_markdown(data: bytes) -> Extraction:
    """One group per ``#`` heading. A ``#`` inside a code fence is no heading.

    Underlined headings are kept as text but do not start a group.
    """
    lines, flags = _read(data)
    groups: list[tuple[tuple[str, ...], int, list[str]]] = [((), 1, [])]
    path: list[tuple[int, str]] = []
    fence = ""
    images = html = 0
    for number, line in enumerate(lines, start=1):
        if match := _FENCE.fullmatch(line):
            marks, rest = match.groups()
            if not fence:
                fence = marks
            elif marks.startswith(fence) and not rest.strip():
                fence = ""
        elif not fence:
            images += len(_IMAGE.findall(line))
            html += len(_HTML.findall(line))
            if heading := _HEADING.fullmatch(line):
                level = len(heading[1])
                path = [item for item in path if item[0] < level]
                if label := heading_label(_title(heading[2] or "")):
                    path.append((level, label))
                groups.append((tuple(text for _, text in path), number, []))
        groups[-1][2].append(line)
    if images:
        flags.append(Flag(code="images", count=images))
    if html:
        flags.append(Flag(code="embedded_html", count=html))
    return _extraction(groups, flags)


def _title(text: str) -> str:
    """Without the optional closing marks, as in ``# Title ##``."""
    text = text.strip()
    rest = text.rstrip("#")
    return rest if not rest or rest[-1] in " \t" else text


def _read(data: bytes) -> tuple[list[str], list[Flag]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise IntakeRefused("not_utf8") from None
    text, hidden = clean(text)
    if not text.strip():
        raise IntakeRefused("empty")
    flags = [Flag(code="hidden_characters", count=hidden)] if hidden else []
    return text.split("\n"), flags


def _extraction(
    groups: list[tuple[tuple[str, ...], int, list[str]]], flags: list[Flag]
) -> Extraction:
    def sections() -> Iterator[Section]:
        ordinal = 0
        for path, first_line, lines in groups:
            for unit in pack(paragraphs(lines, first_line)):
                ordinal += 1
                yield Section(
                    ordinal=ordinal,
                    heading_path=path,
                    locator=LineLocator(first=unit.first, last=unit.last),
                    text=unit.text,
                )

    return Extraction(
        extractor=EXTRACTOR, sections=tuple(sections()), flags=tuple(flags)
    )
