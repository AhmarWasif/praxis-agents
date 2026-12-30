"""Is a quote really in the document, and do numbers agree?

Finding a quote proves only that the document contains those words. It does not
prove that a statement follows from them.
"""

import re

MIN_QUOTE_CHARS = 8  # shorter ones, such as "a day", prove nothing

_NUMBER = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)*")


def find_quote(text: str, quote: str) -> str | None:
    """The document's own words that match ``quote``, or ``None``.

    Only whitespace may differ. The match must start and end between words, and
    must not cut a number short: "$500" is not a quote from "$500,000".
    """
    words = quote.split()
    if sum(map(len, words)) < MIN_QUOTE_CHARS:
        return None
    pattern = r"\s+".join(map(re.escape, words))
    first, last = words[0][0], words[-1][-1]
    if first.isalnum():
        pattern = r"(?<!\w)" + pattern
    if first.isdigit():
        pattern = r"(?<!\d[.,])" + pattern
    if last.isalnum():
        pattern += r"(?!\w)"
    if last.isdigit():
        pattern += r"(?![.,]\d)"
    match = re.search(pattern, text)
    return match.group() if match else None


def numbers(text: str) -> set[str]:
    """Numbers written in digits. IDs such as R4 or D1-S001 do not count."""
    text = re.sub(r"\b[DNQR]\d+(?:-S\d+)?\b", " ", text)
    return {found.replace(",", "") for found in _NUMBER.findall(text)}
