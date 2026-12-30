"""Cleaning, sections of text and Markdown, and their line numbers."""

import pytest

from praxis.intake.contracts import MAX_SECTION_CHARS, IntakeRefused
from praxis.intake.normalize import PACK_CHARS, Unit, clean, pack
from praxis.intake.plain import extract_markdown, extract_text

SOP = """\
Preamble.

# Refunds ##
Pay within 30 days.

  - indented item

## Over $100
A manager decides.
```sh
# not a heading
```
### Fraud
Escalate.
# Contact
Ask support.
"""


def flags(extraction) -> dict[str, int]:
    return {flag.code: flag.count for flag in extraction.flags}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a\r\nb\rc\n", ("a\nb\nc\n", 0)),
        ("cafe\u0301", ("caf\u00e9", 0)),
        ("a\x00b\x0cc\x1b[31m", ("ab c[31m", 0)),
        ("pay\u202e001\u202c \u200bnow\U000e0041", ("pay001 now", 4)),
        ("tab\tstays, so does \u00ad and \u200d", None),
        ("lone \ud800 surrogate", ("lone \ufffd surrogate", 0)),
        ("pair \ud83d\ude00", ("pair \U0001f600", 0)),
    ],
)
def test_clean(raw, expected) -> None:
    result = clean(raw)
    assert result == (expected or (raw, 0))
    assert clean(result[0]) == (result[0], 0)


def test_markdown_headings_and_paths() -> None:
    sections = extract_markdown(SOP.encode()).sections
    assert [s.heading_path for s in sections] == [
        (),
        ("Refunds",),
        ("Refunds", "Over $100"),
        ("Refunds", "Over $100", "Fraud"),
        ("Contact",),
    ]
    assert "# not a heading" in sections[2].text
    assert [s.ordinal for s in sections] == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("extract", [extract_text, extract_markdown])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_locators_name_the_lines_of_the_original(extract, newline) -> None:
    text = SOP + "\n".join(f"Rule {n}. " + "x" * 90 for n in range(60))
    lines = text.split("\n")
    data = b"\xef\xbb\xbf" + text.replace("\n", newline).encode()
    sections = extract(data).sections
    for section in sections:
        place = section.locator
        assert section.text == "\n".join(lines[place.first - 1 : place.last])
    named = {
        n for s in sections for n in range(s.locator.first, s.locator.last + 1)
    }
    # Every line with text belongs to a section.
    assert {n for n, line in enumerate(lines, 1) if line.strip()} <= named


@pytest.mark.parametrize(
    ("line", "path"),
    [
        ("# C#", ("C#",)),
        ("  ## a # b ##  ", ("a # b",)),
        ("# ##", ()),
        ("#", ()),
        ("#hashtag", ()),
        ("####### seven", ()),
    ],
)
def test_heading_forms(line, path) -> None:
    (section,) = extract_markdown(f"{line}\ntext".encode()).sections
    assert section.heading_path == path


def test_short_paragraphs_share_a_section_up_to_a_size() -> None:
    text = "\n\n".join("x" * 700 for _ in range(3))
    sections = extract_text(text.encode()).sections
    assert [(s.locator.first, s.locator.last) for s in sections] == [
        (1, 3),
        (5, 5),
    ]
    assert len(sections[0].text) <= PACK_CHARS


@pytest.mark.parametrize("space", [" ", ""], ids=["words", "one long word"])
def test_very_long_line_is_cut_without_losing_anything(space) -> None:
    line = space.join(f"word{n}" for n in range(2_000))
    units = list(pack([Unit(line, 7, 7)]))
    assert len(units) > 1
    assert all(len(u.text) <= MAX_SECTION_CHARS for u in units)
    assert all((u.first, u.last) == (7, 7) for u in units)
    assert space.join(u.text for u in units) == line


def test_markdown_warnings() -> None:
    text = "![plan](x.png) <img src=a> <!-- note -->\n<https://a.example> 1 < 2"
    extraction = extract_markdown(text.encode())
    assert flags(extraction) == {"images": 2, "embedded_html": 2}
    assert "<!-- note -->" in extraction.sections[0].text


def test_hidden_characters_are_removed_and_reported() -> None:
    extraction = extract_text("Pay\u202e now\u200b".encode())
    assert extraction.sections[0].text == "Pay now"
    assert flags(extraction) == {"hidden_characters": 2}


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b" \n\t\n", "empty"),
        ("\u200b".encode(), "empty"),
        (b"caf\xe9", "not_utf8"),
        ("text".encode("utf-16"), "not_utf8"),
    ],
)
@pytest.mark.parametrize("extract", [extract_text, extract_markdown])
def test_refused(extract, data, code) -> None:
    with pytest.raises(IntakeRefused) as caught:
        extract(data)
    assert caught.value.code == code
