"""The exact set of documents that a design is based on."""

import hashlib
import json
from collections.abc import Iterator, Sequence

from praxis.intake.contracts import (
    MAX_DOCUMENTS,
    MAX_TOTAL_CHARS,
    ExtractedDocument,
    IntakeRefused,
    Section,
)
from praxis.workflow.fields import ContractModel


def section_id(position: int, ordinal: int) -> str:
    """For example ``D1-S004``. Given by us, never by a document or model."""
    return f"D{position}-S{ordinal:03}"


class SourceSet(ContractModel):
    """Documents in a fixed order. Made only by ``source_set``."""

    documents: tuple[ExtractedDocument, ...]

    def sections(self) -> Iterator[tuple[str, Section]]:
        for position, document in enumerate(self.documents, start=1):
            for section in document.sections:
                yield section_id(position, section.ordinal), section

    @property
    def fingerprint(self) -> str:
        """Changes with any file, its order, its text or its extractor.

        Later confirmations and approvals are bound to it. The file's name is
        left out: renaming a file does not change what it says.
        """
        content = [
            [
                document.sha256,
                document.kind,
                document.extractor,
                [s.model_dump(mode="json") for s in document.sections],
            ]
            for document in self.documents
        ]
        text = json.dumps(content, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()


def source_set(documents: Sequence[ExtractedDocument]) -> SourceSet:
    """Raises ``IntakeRefused`` if the documents cannot be used together."""
    if not documents:
        raise IntakeRefused("empty")
    if len(documents) > MAX_DOCUMENTS:
        raise IntakeRefused("too_many_documents")
    if len({document.sha256 for document in documents}) < len(documents):
        raise IntakeRefused("duplicate_document")
    if sum(document.char_count for document in documents) > MAX_TOTAL_CHARS:
        raise IntakeRefused("too_much_text")
    return SourceSet(documents=tuple(documents))
