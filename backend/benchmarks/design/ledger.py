"""The attempt log: one line per event, only ever added to.

Each line holds the hash of the line before it, and the hash of every result
file. Removing, changing or reordering anything in between is noticed. Cutting
lines off the end is not visible here; ``run reconcile`` compares the log with
the database for that.
"""

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from benchmarks.design.contracts import NUMBER, ROOT

RESULTS = ROOT / "results" / NUMBER
Kind = Literal[
    "started",
    "sent",  # written before a request is made
    "created",  # the IDs it was given
    "ended",
    "not_admitted",  # refused by the budget; nothing was sent
    "closed",  # no more steps for this case
    "assessed",  # by a person
    "model_assessed",  # by a model: kept apart and never counted
    "reconciled",
]
FIRST = "0" * 64


class LedgerError(RuntimeError):
    pass


@dataclass(frozen=True)
class Entry:
    n: int
    at: str
    kind: Kind
    case: str | None
    step: str | None
    data: dict[str, Any]
    previous: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(_line(self).encode()).hexdigest()


def _line(entry: Entry) -> str:
    return json.dumps(vars(entry), sort_keys=True)


class Ledger:
    def __init__(self, folder: Path = RESULTS) -> None:
        self.folder = folder
        self._path = folder / "attempts.jsonl"

    def entries(self) -> tuple[Entry, ...]:
        """All entries. Raises ``LedgerError`` if anything was altered."""
        if not self._path.exists():
            return ()
        entries, previous = [], FIRST
        for number, line in enumerate(self._path.read_text().splitlines(), 1):
            try:
                entry = Entry(**json.loads(line))
            except (ValueError, TypeError):
                raise LedgerError(f"line {number} cannot be read") from None
            if (entry.n, entry.previous) != (number, previous):
                raise LedgerError(f"line {number} does not follow the one before")
            entries.append(entry)
            previous = entry.sha256
        for entry in entries:
            if name := entry.data.get("file"):
                self.read(name, entry.data["sha256"])
        return tuple(entries)

    def read(self, name: str, sha256: str) -> Any:
        path = self.folder / name
        text = path.read_text() if path.is_file() else ""
        if hashlib.sha256(text.encode()).hexdigest() != sha256:
            raise LedgerError(f"{name} is missing or was changed")
        return json.loads(text)

    def unlisted_files(self) -> tuple[str, ...]:
        """Result files without a line, for example after a crash."""
        listed = {e.data.get("file") for e in self.entries()}
        there = (
            f"{kind}/{path.name}"
            for kind in ("steps", "assessments", "model_assessments")
            for path in sorted((self.folder / kind).glob("*"))
        )
        return tuple(name for name in there if name not in listed)

    def add(
        self,
        kind: Kind,
        case: str | None = None,
        step: str | None = None,
        **data: Any,
    ) -> Entry:
        entries = self.entries()
        entry = Entry(
            n=len(entries) + 1,
            at=datetime.now(UTC).isoformat(timespec="seconds"),
            kind=kind,
            case=case,
            step=step,
            data=json.loads(json.dumps(data)),
            previous=entries[-1].sha256 if entries else FIRST,
        )
        self.folder.mkdir(parents=True, exist_ok=True)
        with self._path.open("a") as file:
            file.write(_line(entry) + "\n")
            file.flush()
            os.fsync(file.fileno())
        return entry

    def add_with_file(
        self, kind: Kind, case: str, step: str, content: Any, **data: Any
    ) -> Entry:
        """Keep ``content`` in a new file, then log it with its hash."""
        text = json.dumps(content, indent=1, sort_keys=True) + "\n"
        sha256 = hashlib.sha256(text.encode()).hexdigest()
        folder = {
            "assessed": "assessments",
            "model_assessed": "model_assessments",
        }.get(kind, "steps")
        number = len(self.entries()) + 1
        name = f"{folder}/{number:03}-{case}-{step}-{sha256[:8]}.json"
        (self.folder / folder).mkdir(parents=True, exist_ok=True)
        with (self.folder / name).open("x") as file:
            file.write(text)
        return self.add(kind, case, step, **data, file=name, sha256=sha256)
