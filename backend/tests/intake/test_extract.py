"""The child process, its limits, and what the parent does with its answer."""

import json
import os
import subprocess
import sys
import time

import pytest

from praxis.intake import extract as module
from praxis.intake.__main__ import main
from praxis.intake.child import Reply
from praxis.intake.contracts import (
    FLAG_TEXT,
    MAX_DOCUMENTS,
    MAX_FILE_BYTES,
    MAX_SECTIONS,
    MAX_TOTAL_CHARS,
    REFUSAL_TEXT,
    FlagCode,
    IntakeRefused,
    RefusalCode,
)
from praxis.intake.extract import extract_document, extract_pasted, run_child
from praxis.intake.sources import section_id, source_set
from tests.intake.builders import pdf, word

SECRET = "hunter2-planted"
WORD = word(lambda document: document.add_paragraph("From Word."))
PDF = pdf(["From a PDF, with enough text."])


def python(code: str) -> tuple[str, ...]:
    return (sys.executable, "-E", "-s", "-c", code)


def refusal(act, *args, **options) -> str:
    with pytest.raises(IntakeRefused) as caught:
        act(*args, **options)
    assert SECRET not in str(caught.value)
    return caught.value.code


# --- Real child processes --------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "data", "kind", "text"),
    [
        ("dir/a.PDF", PDF, "pdf", "From a PDF, with enough text."),
        ("a.docx", WORD, "docx", "From Word."),
        ("a.md", b"# Title", "markdown", "# Title"),
        ("a.txt", b"Plain.", "text", "Plain."),
    ],
)
def test_every_file_type(name, data, kind, text) -> None:
    document = extract_document(name, data)
    assert (document.kind, document.origin) == (kind, "upload")
    assert [s.text for s in document.sections] == [text]
    assert document.name == name.split("/")[-1]
    assert document.size_bytes == len(data)


def test_pasted_text() -> None:
    document = extract_pasted("Pasted café.")
    assert (document.kind, document.origin) == ("text", "paste")
    assert document.sections[0].text == "Pasted café."
    assert refusal(extract_pasted, SECRET + "\ud800") == "not_utf8"


OFFICE_97 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("a.txt", b"", "empty"),
        ("a.doc", b"x", "unsupported_type"),
        ("a", b"x", "unsupported_type"),
        ("a.pdf", WORD, "type_mismatch"),
        ("a.docx", PDF, "type_mismatch"),
        ("a.txt", PDF, "type_mismatch"),
        ("a.md", OFFICE_97, "type_mismatch"),
        ("a.docx", OFFICE_97, "encrypted"),
        ("a.pdf", b"%PDF-" + SECRET.encode(), "damaged"),
    ],
)
def test_refused_files(name, data, code) -> None:
    assert refusal(extract_document, name, data) == code


def test_size_limits_are_exact(monkeypatch) -> None:
    line = "x" * 999 + "\n"
    full = (line * (MAX_TOTAL_CHARS // 999 + 1))[: MAX_TOTAL_CHARS + 60]
    assert extract_document("a.txt", full[:MAX_TOTAL_CHARS].encode())
    too_much = "y" * (MAX_TOTAL_CHARS + 1)
    assert refusal(extract_pasted, too_much) == "too_much_text"
    many = "\n".join(["# h"] * (MAX_SECTIONS + 1))
    assert refusal(extract_document, "a.md", many.encode()) == "too_much_text"
    assert extract_document("a.md", many[:-4].encode())

    def never(*_):
        raise AssertionError("must be refused before a process is started")

    monkeypatch.setattr(module, "run_child", never)
    huge = b"x" * (MAX_FILE_BYTES + 1)
    assert refusal(extract_document, "a.txt", huge) == "file_too_large"


@pytest.mark.parametrize(
    "line",
    ["# a" + " " * 110_000 + "b", "# " * 55_000 + "x", "![" * 55_000, "<a " * 39_000],
    ids=["spaces", "marks", "images", "tags"],
)
def test_hostile_line_is_read_quickly(line) -> None:
    started = time.monotonic()
    assert extract_document("a.md", line.encode()).sections
    assert time.monotonic() - started < 8


def test_child_gets_none_of_our_variables(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    code = (
        "import os, json; print(json.dumps({'extraction': {'extractor': 'x', "
        "'sections': [{'ordinal': 1, 'text': json.dumps(dict(os.environ)), "
        "'locator': {'kind': 'line', 'first': 1, 'last': 1}}]}}))"
    )
    seen = json.loads(run_child(python(code), b"").sections[0].text)
    # macOS adds the last two by itself.
    assert set(seen) <= {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("import time; time.sleep(60)", "extraction_timeout"),
        # Not os.abort(): macOS would show a crash pop-up on every test run.
        ("import os; os.kill(os.getpid(), 9)", "extraction_failed"),
        (f"raise SystemExit('{SECRET}')", "extraction_failed"),
        (f"print('{SECRET}')", "extraction_failed"),
        ("print('{}')", "extraction_failed"),
        ("print('{\"refused\": \"because\"}')", "extraction_failed"),
        ("print('x' * 8_000_001)", "extraction_failed"),
    ],
    ids=["hang", "crash", "error", "no json", "nothing", "odd code", "flood"],
)
def test_misbehaving_child(code, expected) -> None:
    assert refusal(run_child, python(code), b"", timeout=2) == expected


LOCKED = "from praxis.intake import child; child.lock_down(); "


@pytest.mark.parametrize(
    ("code", "outcome"),
    [
        ("import socket; socket.getaddrinfo('localhost', 1)", "PermissionError"),
        ("import socket; socket.socket()", "PermissionError"),
        ("import subprocess; subprocess.run(['true'])", "PermissionError"),
        ("import os; os.system('true')", "PermissionError"),
        ("import os; os.fork()", "PermissionError"),
        ("import sys; sys.stdout.write('x' * 8_000_001)", "File too large"),
        ("import resource as r; r.setrlimit(r.RLIMIT_CPU, (99, 99))", "ValueError"),
    ],
    ids=["lookup", "socket", "process", "shell", "fork", "output", "raise limit"],
)
def test_lock_down(tmp_path, code, outcome) -> None:
    with open(tmp_path / "out", "wb") as out:
        done = subprocess.run(
            python(LOCKED + code),
            cwd=module._BACKEND,
            stdout=out,
            stderr=subprocess.PIPE,
            timeout=20,
        )
    assert done.returncode != 0
    assert outcome in done.stderr.decode()


@pytest.mark.skipif(
    sys.platform != "linux" or os.geteuid() != 0,
    reason="only a program that runs as root has something to give up",
)
def test_the_child_of_root_gives_up_its_rights(monkeypatch) -> None:
    monkeypatch.setenv("PRAXIS_TEST_SECRET", "hunter2")
    code = LOCKED + (
        "import os; print(os.getresuid(), os.getresgid(), os.getgroups())\n"
        "for act in (lambda: os.setuid(0), "
        "lambda: open(f'/proc/{os.getppid()}/environ').read()):\n"
        "    try: act(); print('allowed')\n"
        "    except PermissionError: print('refused')"
    )
    done = subprocess.run(
        python(code), cwd=module._BACKEND, capture_output=True, text=True
    )
    nobody = "(65534, 65534, 65534)"
    assert done.stdout.splitlines() == [
        f"{nobody} {nobody} []",
        *("refused", "refused"),
    ], done.stderr


def test_processor_time_is_limited() -> None:
    code = (
        "from praxis.intake import child; child.MAX_CPU_SECONDS = 1; "
        "child.lock_down()\nwhile True: pass"
    )
    assert refusal(run_child, python(code), b"") == "extraction_timeout"


# --- An answer from a child that was taken over --------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"sections": ()},
        {"ordinal": 2},
        {"text": "red \x1b[31m"},
        {"heading_path": ("a\u202eb",)},
        {"locator": {"kind": "page", "page": 1, "part": 1}},
    ],
    ids=["empty", "wrong number", "unclean", "unclean path", "wrong place"],
)
def test_dishonest_answer_is_refused(monkeypatch, change) -> None:
    section = {
        "ordinal": 1,
        "text": SECRET,
        "locator": {"kind": "line", "first": 1, "last": 1},
    }
    sections = change.get("sections", [{**section, **change}])
    answer = Reply.model_validate(
        {"extraction": {"extractor": "x", "sections": sections}}
    )
    monkeypatch.setattr(module, "run_child", lambda *_: answer.extraction)
    assert refusal(extract_pasted, "x") == "extraction_failed"


# --- Sets of documents --------------------------------------------------------------------


@pytest.fixture(scope="module")
def documents():
    return [
        extract_document("a.txt", b"First."),
        extract_document("b.md", b"# Second\n\n# Third"),
    ]


def test_section_ids(documents) -> None:
    ids = [name for name, _ in source_set(documents).sections()]
    assert ids == ["D1-S001", "D2-S001", "D2-S002"]
    assert section_id(1, 1_000) == "D1-S1000"


def test_fingerprint_depends_on_content_only(documents) -> None:
    first, second = documents
    original = source_set(documents).fingerprint
    again = extract_document("renamed.txt", b"First.")
    assert source_set([again, second]).fingerprint == original

    (section,) = first.sections
    others = [
        [second, first],
        [first],
        [extract_document("a.txt", b"First!"), second],
        [first.model_copy(update={"extractor": "praxis text 2"}), second],
        [
            first.model_copy(
                update={"sections": (section.model_copy(update={"text": "x"}),)}
            ),
            second,
        ],
    ]
    prints = {source_set(item).fingerprint for item in others}
    assert len(prints) == len(others) and original not in prints


def test_sets_that_are_refused(documents) -> None:
    first, second = documents
    copies = [
        first.model_copy(update={"sha256": str(n)})
        for n in range(MAX_DOCUMENTS + 1)
    ]
    assert source_set(copies[:-1])
    assert refusal(source_set, copies) == "too_many_documents"
    assert refusal(source_set, []) == "empty"
    assert refusal(source_set, [first, second, first]) == "duplicate_document"
    big = extract_pasted("x" * (MAX_TOTAL_CHARS - 5))
    assert refusal(source_set, [big, first]) == "too_much_text"


def test_every_code_is_explained() -> None:
    assert set(REFUSAL_TEXT) == set(RefusalCode.__args__)
    assert set(FLAG_TEXT) == set(FlagCode.__args__)


# --- The command ----------------------------------------------------------------------------


def test_command_shows_sections_and_warnings(tmp_path, capsys) -> None:
    (tmp_path / "a.md").write_text("# Refunds\nPay. <!-- x -->")
    (tmp_path / "b.pdf").write_bytes(PDF)
    assert main([str(tmp_path / "a.md"), str(tmp_path / "b.pdf")]) == 0
    out = capsys.readouterr().out
    for expected in (
        "[D1-S001] lines 1-2  Refunds",
        "! embedded_html",
        "[D2-S001] page 1",
        "fingerprint ",
    ):
        assert expected in out


def test_command_shows_nothing_if_one_file_is_refused(tmp_path, capsys) -> None:
    (tmp_path / "a.txt").write_text(SECRET)
    (tmp_path / "b.pdf").write_text(SECRET)
    names = [str(tmp_path / n) for n in ("a.txt", "b.pdf", "missing.txt")]
    assert main(names) == 1
    captured = capsys.readouterr()
    assert "type_mismatch" in captured.err and "missing.txt" in captured.err
    assert SECRET not in captured.out + captured.err
    assert main([]) == 2
