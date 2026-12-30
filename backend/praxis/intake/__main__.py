"""Show what intake makes of some files. Saves and sends nothing.

Usage, from backend/: python -m praxis.intake FILE...   (- reads pasted text)
"""

import sys
from collections.abc import Sequence

from praxis.intake.contracts import (
    FLAG_TEXT,
    MAX_FILE_BYTES,
    BlockLocator,
    ExtractedDocument,
    IntakeRefused,
    LineLocator,
    Locator,
    PageLocator,
)
from praxis.intake.extract import extract_document, extract_pasted
from praxis.intake.sources import source_set


def main(arguments: Sequence[str] | None = None) -> int:
    """Returns 0, 1 if anything was refused, or 2 without arguments."""
    names = sys.argv[1:] if arguments is None else arguments
    if not names:
        print(__doc__, file=sys.stderr)
        return 2
    documents, complete = [], True
    for name in names:
        try:
            documents.append(_read(name))
        except IntakeRefused as error:
            print(f"refused  {name}: {error}", file=sys.stderr)
            complete = False
        except OSError as error:
            print(f"unreadable  {name}: {error.strerror}", file=sys.stderr)
            complete = False
    if not complete:
        return 1  # an incomplete set would get misleading section IDs
    try:
        sources = source_set(documents)
    except IntakeRefused as error:
        print(f"refused  all together: {error}", file=sys.stderr)
        return 1

    for section, item in sources.sections():
        path = " > ".join(item.heading_path)
        print(f"\n[{section}] {_place(item.locator)}{path and '  ' + path}")
        print(item.text)
    for position, document in enumerate(sources.documents, start=1):
        print(
            f"\nD{position}  {document.name}: {len(document.sections)} "
            f"sections, {document.char_count:,} characters"
        )
        for flag in document.flags:
            place = f" ({_place(flag.locator)})" if flag.locator else ""
            print(f"  ! {flag.code}{place}: {flag.count} {FLAG_TEXT[flag.code]}")
    print(f"\nfingerprint {sources.fingerprint}")
    return 0


def _read(name: str) -> ExtractedDocument:
    if name == "-":
        data = sys.stdin.buffer.read(MAX_FILE_BYTES + 1)
        try:
            return extract_pasted(data.decode())
        except UnicodeDecodeError:
            raise IntakeRefused("not_utf8") from None
    with open(name, "rb") as file:
        return extract_document(name, file.read(MAX_FILE_BYTES + 1))


def _place(locator: Locator) -> str:
    match locator:
        case PageLocator(page=page, part=part):
            return f"page {page}" + (f", part {part}" if part > 1 else "")
        case BlockLocator(table=int(table), rows=(first, last)):
            return f"table {table}, {_range('row', first, last)}"
        case BlockLocator(first=first, last=last):
            return _range("block", first, last)
        case LineLocator(first=first, last=last):
            return _range("line", first, last)


def _range(noun: str, first: int, last: int) -> str:
    return f"{noun} {first}" if first == last else f"{noun}s {first}-{last}"


if __name__ == "__main__":
    sys.exit(main())
