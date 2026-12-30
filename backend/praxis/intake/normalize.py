"""Cleaning text and cutting it into sections. Never changes a word."""

import re
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from typing import NamedTuple

from praxis.intake.contracts import MAX_SECTION_CHARS

# Small neighbours are put together up to this size, so that a section stays
# short enough to find a sentence in it.
PACK_CHARS = 1_500
_MAX_HEADING_CHARS = 200

# Characters that can hide or reorder text: zero-width space, word joiner, byte
# order mark, direction overrides and "tag" characters.
_HIDDEN = re.compile(
    "[\u200b\u2060\ufeff\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f]"
)
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(text: str) -> tuple[str, int]:
    """Return tidy text and how many hidden characters were removed.

    Line breaks become ``\\n`` and their number does not change, so line
    numbers stay those of the original.
    """
    # Lone surrogates are valid in Python but cannot be stored or sent.
    text = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # A form feed separates words; a NUL does not.
    text = _CONTROL.sub(lambda m: " " if m[0].isspace() else "", text)
    text, hidden = _HIDDEN.subn("", text)
    return unicodedata.normalize("NFC", text), hidden


def heading_label(text: str) -> str:
    """One short line. The full heading is also in the section's text."""
    label = " ".join(text.split())
    if len(label) <= _MAX_HEADING_CHARS:
        return label
    return label[: _MAX_HEADING_CHARS - 1] + "…"


class Unit(NamedTuple):
    """Text with its place: first and last line, block or table row."""

    text: str
    first: int
    last: int


def paragraphs(lines: Sequence[str], first_line: int = 1) -> Iterator[Unit]:
    """Runs of lines that are not blank. A very long run is cut at a line."""
    group: list[str] = []
    for number, line in enumerate([*lines, ""], start=first_line):
        size = sum(len(item) + 1 for item in group) + len(line)
        if group and (not line.strip() or size > MAX_SECTION_CHARS):
            yield Unit("\n".join(group), number - len(group), number - 1)
            group = []
        if line.strip():
            group.append(line)


def pack(units: Iterable[Unit]) -> Iterator[Unit]:
    """Join neighbours into sections and cut whatever is too long for one."""
    current: Unit | None = None
    for unit in (part for whole in units for part in _cut(whole)):
        if current:
            # Restores the blank lines that were left out between them.
            gap = "\n" * (unit.first - current.last)
            joined = current.text + gap + unit.text
            if gap and len(joined) <= PACK_CHARS:
                current = Unit(joined, current.first, unit.last)
                continue
            yield current
        current = unit
    if current:
        yield current


def _cut(unit: Unit) -> Iterator[Unit]:
    text = unit.text
    while len(text) > MAX_SECTION_CHARS:
        # At the last white space, or inside a word if there is none.
        head = text[: MAX_SECTION_CHARS + 1]
        end = max(head.rfind(" "), head.rfind("\n"), head.rfind("\t"))
        if not head[: max(end, 0)].strip():
            end = MAX_SECTION_CHARS
        yield unit._replace(text=text[:end])
        text = text[end:].lstrip()
    if text.strip():
        yield unit._replace(text=text)
