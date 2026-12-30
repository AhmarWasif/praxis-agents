"""Runs one extractor in a process of its own. Started by ``extract.py``.

Reads the file from standard input and writes JSON to standard output.

This contains crashes, hangs and accidents. It is NOT a security sandbox: the
process runs as the same user and can read that user's files, native code can
get around the audit hook, and memory is not limited.
"""

import os
import resource
import sys
from typing import Any

from praxis.intake.contracts import (
    MAX_SECTIONS,
    MAX_TOTAL_CHARS,
    Extraction,
    IntakeRefused,
    RefusalCode,
    char_count,
)
from praxis.workflow.fields import ContractModel

MAX_CPU_SECONDS = 15
MAX_OUTPUT_BYTES = 8_000_000

NOBODY = 65534  # the user without any rights

_FORBIDDEN = (
    "socket.",
    "subprocess.",
    "os.exec",
    "os.fork",
    "os.posix_spawn",
    "os.system",
)
_OFFICE_97 = b"\xd0\xcf\x11\xe0"  # also wraps an encrypted .docx


class Reply(ContractModel):
    """Exactly one of the two is set."""

    refused: RefusalCode | None = None
    extraction: Extraction | None = None


def lock_down() -> None:
    """Limits this process cannot raise again. Memory is not among them:
    macOS refuses to set such a limit.
    """
    # Linux kills without a reason at the second value, so it is a second later.
    resource.setrlimit(
        resource.RLIMIT_CPU, (MAX_CPU_SECONDS, MAX_CPU_SECONDS + 1)
    )
    for kind, value in (
        (resource.RLIMIT_FSIZE, MAX_OUTPUT_BYTES),
        (resource.RLIMIT_CORE, 0),  # a core dump would hold the document
    ):
        resource.setrlimit(kind, (value, value))
    if os.geteuid() == 0:
        # A host may run everything as root, who can raise any limit and read
        # the secrets of the program that started this one.
        os.setgroups([])
        os.setgid(NOBODY)
        os.setuid(NOBODY)
    sys.addaudithook(_refuse)


def _refuse(event: str, _: tuple[Any, ...]) -> None:
    """A tripwire for Python code. Nothing here should ever set it off."""
    if event.startswith(_FORBIDDEN):
        raise PermissionError(event)


def extract(kind: str, data: bytes) -> Extraction:
    """Raises ``IntakeRefused``."""
    if data.startswith(_OFFICE_97):
        raise IntakeRefused("encrypted" if kind == "docx" else "type_mismatch")
    is_pdf, is_zip = data.startswith(b"%PDF-"), data.startswith(b"PK\x03\x04")
    if (kind == "pdf", kind == "docx") != (is_pdf, is_zip):
        raise IntakeRefused("type_mismatch")

    # Imported here, so that a text file never loads a PDF or XML parser.
    match kind:
        case "pdf":
            from praxis.intake.pdf import extract_pdf as extractor
        case "docx":
            from praxis.intake.word import extract_docx as extractor
        case "markdown":
            from praxis.intake.plain import extract_markdown as extractor
        case "text":
            from praxis.intake.plain import extract_text as extractor
        case _:
            raise ValueError("unknown kind")
    extraction = extractor(data)
    if (
        char_count(extraction) > MAX_TOTAL_CHARS
        or len(extraction.sections) > MAX_SECTIONS
    ):
        raise IntakeRefused("too_much_text")
    return extraction


def main() -> None:
    lock_down()
    try:
        reply = Reply(extraction=extract(sys.argv[1], sys.stdin.buffer.read()))
    except IntakeRefused as error:
        reply = Reply(refused=error.code)
    sys.stdout.buffer.write(reply.model_dump_json().encode())


if __name__ == "__main__":
    main()
