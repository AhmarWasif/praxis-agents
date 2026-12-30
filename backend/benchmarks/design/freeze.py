"""Fixes everything before results exist, in two steps.

    python -m benchmarks.design.freeze check           the cases that exist
    python -m benchmarks.design.freeze implementation  before the held-out cases
    python -m benchmarks.design.freeze dataset         before the first paid call

A manifest lists the SHA-256 of every file. Paid steps refuse to start unless
both manifests are committed and nothing they list has changed. This notices a
change; it cannot stop somebody who also rewrites the manifests and history.
"""

import hashlib
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from benchmarks.design.contracts import (
    CASE_IDS,
    HELD_OUT,
    NUMBER,
    BadCase,
    check_case,
    load_case,
)
from praxis.design.steps import EXTRACT, PROPOSE, REVIEW
from praxis.settings import ModelOptions

BACKEND = Path(__file__).parents[2]
HOME = "benchmarks/design"

# The settings of every earlier real result. A run with others is refused.
DESIGN_MODEL = ModelOptions(
    model="claude-sonnet-5-6",
    effort="medium",
    max_output_tokens=16_000,
    timeout_seconds=300,
)
RUN_MODEL = ModelOptions(
    model="claude-sonnet-5-6",
    effort="medium",
    max_output_tokens=8_192,
    timeout_seconds=120,
)
# Set by the owner for benchmark 02. A paid task starts only if finished calls,
# lost calls and the reservation for the task fit in it together. Nothing raises
# it: it is frozen, and no command takes another. Not a hard ceiling.
ADMISSION_LIMIT_USD = 5

Git = Callable[..., str]


class FreezeError(RuntimeError):
    pass


class Freeze:
    def __init__(self, backend: Path = BACKEND) -> None:
        self.backend = backend
        self.home = backend / HOME

    # --- What belongs to each step

    def implementation_files(self) -> list[Path]:
        """Product, prompts, migrations, benchmark code and scoring rules."""
        return [
            *(self.backend / "praxis").rglob("*.py"),
            *(self.backend / "migrations").glob("*.sql"),
            self.backend / "requirements.txt",
            self.backend / "requirements-dev.txt",
            *self.home.glob("*.py"),
            self.home / "RULES.md",
        ]

    def dataset_files(self) -> list[Path]:
        found = (self.home / "cases").rglob("*")
        return [p for p in found if p.is_file() and p.name != ".DS_Store"]

    def path(self, name: str) -> Path:
        return self.home / "freeze" / f"{NUMBER}-{name}.json"

    # --- Freezing

    def freeze_implementation(self) -> Path:
        if any((self.home / "cases" / name).exists() for name in HELD_OUT):
            raise FreezeError("a held-out case is here: freeze the code first")
        files = self.implementation_files()
        content = {
            "benchmark": NUMBER,
            "commit": self._committed(files),
            "prompts_sha256": {
                "extract": _sha256(EXTRACT.encode()),
                "architect": _sha256(PROPOSE.encode()),
                "reviewer": _sha256(REVIEW.encode()),
            },
            "design_model": DESIGN_MODEL.model_dump(mode="json"),
            "run_model": RUN_MODEL.model_dump(mode="json"),
            "admission_limit_usd": ADMISSION_LIMIT_USD,
            "files": self._hashes(files),
        }
        return self._write("implementation", content)

    def freeze_dataset(self) -> Path:
        self._verify("implementation", self.implementation_files())
        if problems := self.check_cases(CASE_IDS):
            raise FreezeError("\n".join(problems))
        folders = {p.name for p in (self.home / "cases").iterdir() if p.is_dir()}
        if folders != set(CASE_IDS):
            raise FreezeError(f"there must be exactly: {', '.join(CASE_IDS)}")
        files = self.dataset_files()
        content = {
            "benchmark": NUMBER,
            "commit": self._committed(files),
            "implementation_sha256": _sha256(
                self.path("implementation").read_bytes()
            ),
            "files": self._hashes(files),
        }
        return self._write("dataset", content)

    def verify(self) -> dict[str, str]:
        """Raises ``FreezeError`` unless everything is as it was frozen."""
        self._verify("implementation", self.implementation_files())
        dataset = self._verify("dataset", self.dataset_files())
        first = _sha256(self.path("implementation").read_bytes())
        if dataset["implementation_sha256"] != first:
            raise FreezeError("the dataset was frozen for other code")
        return {
            "implementation_sha256": first,
            "dataset_sha256": _sha256(self.path("dataset").read_bytes()),
        }

    def check_cases(self, ids: tuple[str, ...]) -> list[str]:
        problems = []
        for case_id in ids:
            try:
                found = check_case(load_case(case_id, self.home))
            except (BadCase, ValueError, OSError) as error:
                problems.append(f"{case_id}: {error}")
            else:
                problems += [f"{case_id}: {problem}" for problem in found]
        return problems

    # --- Helpers

    def _verify(self, name: str, files: list[Path]) -> dict[str, Any]:
        path = self.path(name)
        if not path.is_file():
            raise FreezeError(f"the {name} is not frozen yet")
        content = json.loads(path.read_text())
        now, then = self._hashes(files), content["files"]
        changed = [f for f in {**now, **then} if now.get(f) != then.get(f)]
        if changed:
            raise FreezeError(
                f"changed since the {name} was frozen: "
                + ", ".join(sorted(changed))
            )
        self._committed([path])
        return content

    def _hashes(self, files: list[Path]) -> dict[str, str]:
        return {
            str(file.relative_to(self.backend)): _sha256(file.read_bytes())
            for file in sorted(files)
        }

    def _committed(self, files: list[Path]) -> str:
        """The current commit, which must hold exactly these files."""
        names = [str(file.relative_to(self.backend)) for file in files]
        tracked = set(self._git("ls-files", "-z", "--", *names).split("\0"))
        missing = [name for name in names if name not in tracked]
        changed = self._git("status", "--porcelain", "--", *names)
        if missing or changed.strip():
            what = ", ".join(missing) or changed.strip()
            raise FreezeError(f"commit this first: {what}")
        return self._git("rev-parse", "HEAD").strip()

    def _git(self, *arguments: str) -> str:
        done = subprocess.run(
            ["git", *arguments],
            cwd=self.backend,
            capture_output=True,
            text=True,
        )
        if done.returncode:
            raise FreezeError(f"git {arguments[0]} failed")
        return done.stdout

    def _write(self, name: str, content: dict[str, Any]) -> Path:
        path = self.path(name)
        path.parent.mkdir(exist_ok=True)
        try:
            with path.open("x") as file:
                file.write(json.dumps(content, indent=2, sort_keys=True) + "\n")
        except FileExistsError:
            raise FreezeError(f"{path.name} exists; it is never replaced") from None
        return path


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def main(arguments: list[str]) -> int:
    freeze = Freeze()
    try:
        match arguments:
            case ["check"]:
                there = tuple(
                    name
                    for name in CASE_IDS
                    if (freeze.home / "cases" / name).is_dir()
                )
                problems = freeze.check_cases(there)
                print("\n".join(problems) or f"no problems: {', '.join(there)}")
                return bool(problems)
            case ["implementation"]:
                print(f"wrote {freeze.freeze_implementation()}; commit it now")
            case ["dataset"]:
                print(f"wrote {freeze.freeze_dataset()}; commit it now")
            case _:
                print(__doc__)
                return 2
    except FreezeError as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
