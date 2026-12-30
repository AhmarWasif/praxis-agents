"""Freezing, on a small copy of the folders in a new git repository."""

import hashlib
import json
import shutil
import subprocess

import pytest

from benchmarks.design import freeze as module
from benchmarks.design.contracts import (
    CASE_IDS,
    HELD_OUT,
    KNOWN,
    check_case,
    load_case,
)
from benchmarks.design.freeze import Freeze, FreezeError
from benchmarks.design.ledger import Ledger
from tests.benchmark.flow import (
    CASE,
    EXPECTED,
    PUBLISHED_OR_SKIPPED,
    WITHHELD,
    write_case,
)


BENCHMARK_01 = {
    "freeze/01-implementation.json": "e83658cc",
    "freeze/01-dataset.json": "d6ed8fe5",
    "results/01/attempts.jsonl": "42d079f9",
}


@pytest.fixture
def repo(tmp_path):
    """Like the backend, with the known cases and nothing committed yet."""
    backend = tmp_path / "backend"
    home = backend / "benchmarks" / "design"
    (backend / "praxis").mkdir(parents=True)
    (backend / "migrations").mkdir()
    home.mkdir(parents=True)
    for file in (
        *("praxis/a.py", "migrations/0001_a.sql", "requirements.txt"),
        *("requirements-dev.txt", "benchmarks/design/score.py"),
        "benchmarks/design/RULES.md",
    ):
        (backend / file).write_text("one\n")
    for name in KNOWN:
        write_case(home, name)
    git(backend, "init", "-q")
    return backend


def git(backend, *arguments):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments],
        cwd=backend,
        check=True,
        capture_output=True,
    )


def commit(backend):
    git(backend, "add", "-A")
    git(backend, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "x")


def add_held_out(backend, names=HELD_OUT):
    for name in names:
        write_case(
            backend / "benchmarks" / "design",
            name,
            case={**CASE, "familiarity": "unseen"},
        )


@pytest.fixture
def frozen(repo):
    commit(repo)
    freeze = Freeze(repo)
    freeze.freeze_implementation()
    commit(repo)
    add_held_out(repo)
    commit(repo)
    freeze.freeze_dataset()
    commit(repo)
    return freeze


def test_both_steps_in_order(frozen) -> None:
    hashes = frozen.verify()
    dataset = json.loads(frozen.path("dataset").read_text())
    assert dataset["implementation_sha256"] == hashes["implementation_sha256"]
    for name in CASE_IDS:
        assert f"benchmarks/design/cases/{name}/case.json" in dataset["files"]
    first = json.loads(frozen.path("implementation").read_text())
    assert set(first["prompts_sha256"]) == {"extract", "architect", "reviewer"}
    assert "benchmarks/design/RULES.md" in first["files"]
    with pytest.raises(FreezeError, match="never replaced"):
        frozen.freeze_dataset()


@pytest.mark.parametrize("name", HELD_OUT)
def test_code_must_be_frozen_before_a_held_out_case_arrives(repo, name) -> None:
    add_held_out(repo, [name])
    commit(repo)
    with pytest.raises(FreezeError, match="held-out"):
        Freeze(repo).freeze_implementation()
    with pytest.raises(FreezeError, match="not frozen"):
        Freeze(repo).freeze_dataset()


def test_uncommitted_files_are_refused(repo) -> None:
    with pytest.raises(FreezeError, match="commit"):
        Freeze(repo).freeze_implementation()
    commit(repo)
    (repo / "praxis" / "a.py").write_text("two\n")
    with pytest.raises(FreezeError, match="commit"):
        Freeze(repo).freeze_implementation()


def test_all_cases_are_needed(repo) -> None:
    commit(repo)
    freeze = Freeze(repo)
    freeze.freeze_implementation()
    commit(repo)
    add_held_out(repo, HELD_OUT[:1])
    commit(repo)
    with pytest.raises(FreezeError, match="held_out_2: there is no case.json"):
        freeze.freeze_dataset()


@pytest.mark.parametrize(
    "path",
    [
        "praxis/a.py",
        "praxis/new.py",
        "migrations/0002_b.sql",
        "benchmarks/design/score.py",
        "benchmarks/design/RULES.md",
        "benchmarks/design/cases/refund/expected.json",
        "benchmarks/design/cases/refund/notes.txt",
    ],
)
def test_any_change_is_noticed_even_if_committed(frozen, path) -> None:
    (frozen.backend / path).write_text("changed\n")
    commit(frozen.backend)
    with pytest.raises(FreezeError, match="changed since"):
        frozen.verify()


def test_removed_file_and_uncommitted_manifest_are_noticed(frozen) -> None:
    path = frozen.path("dataset")
    path.write_text(path.read_text() + "\n")
    with pytest.raises(FreezeError, match="commit"):
        frozen.verify()
    git(frozen.backend, "checkout", "--", ".")
    frozen.verify()
    (frozen.backend / "praxis" / "a.py").unlink()
    with pytest.raises(FreezeError, match="changed since"):
        frozen.verify()


def test_results_do_not_disturb_the_freeze(frozen) -> None:
    folder = frozen.home / "results" / "01"
    folder.mkdir(parents=True)
    (folder / "attempts.jsonl").write_text("{}\n")
    frozen.verify()


# --- The real cases ----------------------------------------------------------------


@pytest.mark.parametrize("name", PUBLISHED_OR_SKIPPED)
def test_our_cases_are_consistent(name) -> None:
    loaded = load_case(name)
    assert check_case(loaded) == []
    # The held-out case of benchmark 01 keeps the word.
    held_out = name in ("unseen", *HELD_OUT)
    assert (loaded.case.familiarity == "unseen") == held_out


def test_only_held_out_cases_are_called_unseen(tmp_path) -> None:
    unseen = {**CASE, "familiarity": "unseen"}
    for name, case, right in (
        ("held_out_1", unseen, True),
        ("held_out_2", CASE, False),
        ("refund", unseen, False),
    ):
        problems = check_case(write_case(tmp_path, name, case=case))
        assert (problems == []) == right, problems


def test_published_benchmark_01_records_are_the_originals() -> None:
    """Everything of benchmark 01 except the withheld case 6."""
    home = module.BACKEND / module.HOME
    for name in ("freeze/01-implementation.json", "results/01/attempts.jsonl"):
        sha256 = hashlib.sha256((home / name).read_bytes()).hexdigest()
        assert sha256.startswith(BENCHMARK_01[name]), name
    frozen = json.loads((home / "freeze" / "01-dataset.json").read_text())
    withheld = [n for n in frozen["files"] if "/cases/unseen/" in n]
    assert len(withheld) == 4
    for name, sha256 in frozen["files"].items():
        if name not in withheld:
            content = (module.BACKEND / name).read_bytes()
            assert hashlib.sha256(content).hexdigest() == sha256, name
    results = home / "results" / "01"
    lines = (results / "attempts.jsonl").read_text().splitlines()
    kept = []
    for entry in map(json.loads, lines):
        if (file := entry["data"].get("file")) and entry["case"] != "unseen":
            content = (results / file).read_bytes()
            sha256 = hashlib.sha256(content).hexdigest()
            assert sha256 == entry["data"]["sha256"], file
            kept.append(file)
    published = {f"steps/{p.name}" for p in (results / "steps").iterdir()}
    assert published == {k for k in kept if k.startswith("steps/")}


@WITHHELD
def test_benchmark_01_was_not_touched() -> None:
    """Its cases, manifests, log and every saved reply."""
    home = module.BACKEND / module.HOME
    for name, sha256 in BENCHMARK_01.items():
        content = (home / name).read_bytes()
        assert hashlib.sha256(content).hexdigest().startswith(sha256), name
    frozen = json.loads((home / "freeze" / "01-dataset.json").read_text())
    for name, sha256 in frozen["files"].items():
        content = (module.BACKEND / name).read_bytes()
        assert hashlib.sha256(content).hexdigest() == sha256, name
    ledger = Ledger(home / "results" / "01")
    assert len(ledger.entries()) == 80  # also checks the file of every entry
    assert ledger.unlisted_files() == ()


def test_our_cases_expect_different_things() -> None:
    cases = [load_case(name) for name in KNOWN if name != "unseen"]
    kinds = {d.kind for c in cases for d in c.sources.documents}
    assert kinds == {"pdf", "docx", "markdown", "text"}
    assert {bool(c.expected.allowed_tools) for c in cases} == {True, False}
    assert [c.id for c in cases if c.expected.planted] == ["data_access"]
    assert [
        c.id
        for c in cases
        if "ready_for_owner_review" not in c.expected.acceptable_status
    ] == ["invoices"]


def test_code_of_the_product_knows_nothing_about_the_benchmark() -> None:
    for file in (module.BACKEND / "praxis").rglob("*.py"):
        text = file.read_text()
        assert "benchmarks" not in text, file
        assert "Harbourline" not in text and "Lanternfield" not in text, file


def test_template_is_a_valid_case(tmp_path) -> None:
    folder = tmp_path / "cases" / "held_out_1"
    shutil.copytree(module.BACKEND / module.HOME / "template", folder)
    (folder / "rooms.md").write_text(
        "# Rooms\n\nExternal visits take place on the ground floor.\n"
    )
    assert check_case(load_case("held_out_1", tmp_path)) == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"rules": [{**EXPECTED["rules"][0], "critical": False}]}, "critical"),
        ({"allowed_tools": []}, "not allowed"),
        (
            {
                "rules": [
                    {
                        **EXPECTED["rules"][0],
                        "anchors": [{"phrase": "not in the document"}],
                    }
                ]
            },
            "0 sections",
        ),
        ({"rules": EXPECTED["rules"][:1] * 2}, "twice"),
    ],
)
def test_mistakes_in_a_case_are_found(tmp_path, change, problem) -> None:
    loaded = write_case(tmp_path, expected={**EXPECTED, **change})
    assert problem in " ".join(check_case(loaded))
