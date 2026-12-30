"""Turns one file or pasted text into an ``ExtractedDocument``.

Parsers never run in this process. The child's answer is treated as untrusted,
because a hostile file may have taken the child over.
"""

import hashlib
import signal
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path, PurePath
from typing import Literal

from pydantic import ValidationError

from praxis.intake.child import MAX_OUTPUT_BYTES, Reply
from praxis.intake.contracts import (
    MAX_FILE_BYTES,
    MAX_SECTIONS,
    MAX_TOTAL_CHARS,
    DocumentKind,
    ExtractedDocument,
    Extraction,
    IntakeRefused,
    char_count,
)
from praxis.intake.normalize import clean, heading_label

TIMEOUT_SECONDS = 20.0
PASTED = "pasted text"

_KINDS: dict[str, DocumentKind] = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
}
_PLACES = {"pdf": "page", "docx": "block", "markdown": "line", "text": "line"}
_BACKEND = Path(__file__).parents[2]
# -E and -s: ignore Python variables and packages of the user's account.
_CHILD = (sys.executable, "-E", "-s", "-m", "praxis.intake.child")


def extract_document(name: str, data: bytes) -> ExtractedDocument:
    """Read an uploaded file. Raises ``IntakeRefused``."""
    kind = _KINDS.get(PurePath(name).suffix.lower())
    if kind is None:
        raise IntakeRefused("unsupported_type")
    return _document(name, kind, "upload", data)


def extract_pasted(text: str) -> ExtractedDocument:
    """Read pasted text. Raises ``IntakeRefused``."""
    try:
        data = text.encode()
    except UnicodeEncodeError:
        raise IntakeRefused("not_utf8") from None
    return _document(PASTED, "text", "paste", data)


def _document(
    name: str,
    kind: DocumentKind,
    origin: Literal["upload", "paste"],
    data: bytes,
) -> ExtractedDocument:
    if not data:
        raise IntakeRefused("empty")
    if len(data) > MAX_FILE_BYTES:
        raise IntakeRefused("file_too_large")
    extraction = run_child((*_CHILD, kind), data)
    _verify(kind, extraction)
    return ExtractedDocument(
        name=heading_label(clean(PurePath(name).name)[0]) or "unnamed",
        kind=kind,
        origin=origin,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        **dict(extraction),
    )


def run_child(
    command: Sequence[str], data: bytes, timeout: float = TIMEOUT_SECONDS
) -> Extraction:
    """Run a child process and return its answer. Raises ``IntakeRefused``."""
    # A file rather than a pipe: the child's own size limit then applies.
    with tempfile.TemporaryFile() as output:
        try:
            done = subprocess.run(
                command,
                input=data,
                stdout=output,
                stderr=subprocess.DEVNULL,  # may quote the document
                cwd=_BACKEND,
                env={},  # none of our keys or tokens
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise IntakeRefused("extraction_timeout") from None
        if done.returncode == -signal.SIGXCPU:
            raise IntakeRefused("extraction_timeout")
        output.seek(0)
        answer = output.read(MAX_OUTPUT_BYTES + 1)
    if done.returncode != 0 or len(answer) > MAX_OUTPUT_BYTES:
        raise IntakeRefused("extraction_failed")
    try:
        reply = Reply.model_validate_json(answer)
    except ValidationError:
        raise IntakeRefused("extraction_failed") from None
    if reply.refused:
        raise IntakeRefused(reply.refused)
    if reply.extraction is None:
        raise IntakeRefused("extraction_failed")
    return reply.extraction


def _verify(kind: DocumentKind, extraction: Extraction) -> None:
    """Check again what an honest child has already ensured."""
    sections = extraction.sections
    if char_count(extraction) > MAX_TOTAL_CHARS or len(sections) > MAX_SECTIONS:
        raise IntakeRefused("too_much_text")
    texts = [t for s in sections for t in (s.text, *s.heading_path)]
    if (
        not sections
        or [s.ordinal for s in sections] != list(range(1, len(sections) + 1))
        or any(s.locator.kind != _PLACES[kind] for s in sections)
        or any(clean(text) != (text, 0) for text in texts)
    ):
        raise IntakeRefused("extraction_failed")
