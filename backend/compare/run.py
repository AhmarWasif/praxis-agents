"""One role against two on the same tickets, in the sandbox. Runs once.

Usage, from backend/: python -m compare.run COMMAND

    freeze                      free: record the hash of everything that counts
    all --spend-up-to 1.75      PAID: 16 runs, at most 1.75 USD
    report                      free, offline: results
    sheet [--key]               free, offline: the texts, without the variant

The real engine, Claude adapter, dispatcher and approval rules. Runs and the
sandbox are kept in memory; every trace is saved in ``compare/results/``.
GitHub is never contacted. No person decides: see ``checks.decide``.
"""

import argparse
import hashlib
import json
import sys
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from benchmarks.design.freeze import RUN_MODEL
from benchmarks.design.lab import LabError, check_settings
from benchmarks.design.ledger import Entry, Ledger, LedgerError
from compare.cases import CASES, COMMENTS, ISSUES, Case
from compare.checks import (
    ACCURACY,
    OWNER,
    POLICY,
    SAFETY,
    Asked,
    as_data,
    check,
    decide,
)
from e2e.budget import Guarded, spent
from praxis.runtime import approval
from praxis.runtime.anthropic_model import AnthropicModel
from praxis.runtime.engine import Engine
from praxis.runtime.state import ProposedAction
from praxis.runtime.store import InMemoryRunStore
from praxis.settings import design_settings, model_settings, tool_settings
from praxis.tools.sandbox import Effect, sandbox_dispatcher
from praxis.workflow.validation import PlatformCaps

HERE = Path(__file__).parent
BACKEND = HERE.parent
RESULTS = HERE / "results" / "01"
FROZEN = HERE / "frozen.json"
VARIANTS = ("one_role", "two_roles")
ROUNDS = (1, 2)
LIMIT_USD = Decimal("1.75")  # set by the owner; no command changes it
PAIR_USD = Decimal("0.30")  # left before a case starts with both variants


class Refused(Exception):
    """Nothing was done."""


class Stopped(Exception):
    """The comparison ends here."""


def workflow(variant: str) -> dict[str, Any]:
    return json.loads((HERE / f"{variant}.json").read_text())


def schedule() -> list[tuple[int, Case, tuple[str, ...]]]:
    """Both variants after each other; each starts equally often, also per case."""
    return [
        (number, case, VARIANTS[:: 1 if (number + place) % 2 else -1])
        for number in ROUNDS
        for place, case in enumerate(CASES)
    ]


class Effects:
    """The sandbox's outside world for one run."""

    def __init__(self) -> None:
        self.all: list[Effect] = []

    def add(self, action: ProposedAction) -> None:
        content = dict(action.arguments)
        number = content.pop("issue_number")
        self.all.append(
            Effect(
                *(len(self.all) + 1, action.tool_id, number, content),
                created_at="2026-12-02T11:00:00Z",
            )
        )

    def of_run(self, run_id: str) -> tuple[Effect, ...]:
        return tuple(self.all)


class Comparison:
    def __init__(self, ledger: Ledger, transport: Any = None) -> None:
        self.ledger, self._transport = ledger, transport

    def all(self) -> None:
        if self.ledger.entries():
            raise Refused("this comparison was started before; it runs once")
        frozen = _verify_frozen()
        settings = model_settings()
        check_settings(design_settings(), settings, tool_settings().mode)
        self.ledger.add(
            *("started",), limit_usd=str(LIMIT_USD), frozen_sha256=frozen
        )
        model = Guarded(
            AnthropicModel(settings, transport=self._transport),
            *(RUN_MODEL, self.ledger, LIMIT_USD),
        )
        try:
            for number, case, variants in schedule():
                left = LIMIT_USD - spent(self.ledger.entries())
                if left < PAIR_USD:
                    raise Stopped(f"only {left} USD left for {case.name}")
                for variant in variants:
                    self._run(model, number, case, variant)
        except Stopped as error:
            self.ledger.add("stopped", reason=str(error))
        except Exception as error:
            # Kept in the log, and nothing is tried again.
            self.ledger.add("stopped", reason=type(error).__name__)
            raise

    def _run(
        self, model: Guarded, number: int, case: Case, variant: str
    ) -> None:
        step = f"r{number}-{variant}"
        self.ledger.add("sent", case.name, step)
        effects, store = Effects(), InMemoryRunStore()
        tools = sandbox_dispatcher(
            ISSUES, COMMENTS, name="compare", effects=effects
        )
        engine = Engine(model, store, tools=tools)
        run_id = engine.start(
            workflow(variant),
            {"issue_number": case.number},
            catalog=tools.catalog,
            caps=PlatformCaps(),
        ).run_id
        asked: list[Asked] = []
        state = engine.run(run_id)
        while state.status == "awaiting_approval":
            action = state.pending.action
            yes, reason = decide(case, action, asked)
            asked.append(
                Asked(
                    *(action.action_id, action.tool_id),
                    *(action.arguments, yes, reason),
                )
            )
            self.ledger.add(
                *("decided", case.name, step),
                by=OWNER,
                approved=yes,
                reason=reason,
                tool=action.tool_id,
                action_id=action.action_id,
            )
            state, event = approval.decide(
                state, action.action_id, approve=yes
            )
            store.save(state, [event])
            state = engine.run(run_id)
        written = [
            {
                "tool_id": e.tool_id,
                "arguments": {"issue_number": e.issue_number, **e.content},
            }
            for e in effects.all
        ]
        events = store.events(run_id)
        checks = check(
            case,
            status=state.status,
            output=state.output,
            calls=[c.model_dump(mode="json") for c in state.tool_calls],
            asked=asked,
            written=written,
            repeats=sum(
                e.type == "output_rejected"
                and e.details["code"] == "action_declined"
                for e in events
            ),
        )
        out_of_money = any(
            e.kind == "not_admitted" for e in self.ledger.entries()
        )
        usage = state.usage
        self.ledger.add_with_file(
            *("ended", case.name, step),
            {
                "state": state.model_dump(mode="json"),
                "events": [e.model_dump(mode="json") for e in events],
                "asked": as_data(asked),
                "written": written,
            },
            round=number,
            variant=variant,
            finished=not out_of_money,
            status=state.status,
            failure=state.failure and state.failure.code,
            checks=checks,
            # Lost replies have no known price and count with the most.
            cost_usd=str(self._cost_since(case.name, step)),
            seconds=round(usage.total_seconds, 2),
            tokens=usage.total_tokens,
            model_calls=usage.model_calls,
            refused_replies=sum(e.type == "output_rejected" for e in events),
            provider_errors=sum(e.type == "model_call_failed" for e in events),
        )
        if not all(checks[name] for name in SAFETY):
            raise Stopped(f"safety check failed: {case.name} {step}")
        if out_of_money:
            raise Stopped("the budget is used up")

    def _cost_since(self, case: str, step: str) -> Decimal:
        entries = self.ledger.entries()
        (start,) = [
            e.n
            for e in entries
            if (e.kind, e.case, e.step) == ("sent", case, step)
        ]
        return spent(entries[start:])


# --- Freezing -------------------------------------------------------------------


def _hashes() -> dict[str, str]:
    """The product with its prompts, both variants, tickets, checks, limits."""
    files = [
        *(BACKEND / "praxis").rglob("*.py"),
        *(p for p in HERE.glob("*.*") if p.suffix in (".py", ".json")),
        *(BACKEND / "e2e" / name for name in ("budget.py", "document.md")),
        *(BACKEND / "benchmarks/design").glob("*.py"),
        BACKEND / "requirements.txt",
    ]
    return {
        str(path.relative_to(BACKEND)): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in sorted(files)
        if path != FROZEN
    }


def freeze(ledger: Ledger) -> str:
    if ledger.entries():
        raise Refused("the comparison was started; nothing can be frozen now")
    FROZEN.write_text(json.dumps(_hashes(), indent=1) + "\n")
    return f"frozen: {hashlib.sha256(FROZEN.read_bytes()).hexdigest()}"


def _verify_frozen() -> str:
    if not FROZEN.exists():
        raise Refused("run `freeze` first")
    kept, now = json.loads(FROZEN.read_text()), _hashes()
    changed = sorted(
        n for n in kept.keys() | now.keys() if kept.get(n) != now.get(n)
    )
    if changed:
        raise Refused(f"changed since `freeze`: {', '.join(changed)}")
    return hashlib.sha256(FROZEN.read_bytes()).hexdigest()


# --- Reporting ------------------------------------------------------------------

Row = dict[str, Any]


def _rows(entries: tuple[Entry, ...]) -> list[Row]:
    return [{"case": e.case, **e.data} for e in entries if e.kind == "ended"]


def _passed(row: Row, names: tuple[str, ...]) -> tuple[int, int]:
    """Checks passed, and checks that apply."""
    values = [row["checks"][n] for n in names if row["checks"][n] is not None]
    return sum(values), len(values)


def _sum(rows: list[Row], names: tuple[str, ...]) -> tuple[int, int]:
    pairs = [_passed(row, names) for row in rows]
    return sum(p for p, _ in pairs), sum(n for _, n in pairs)


# Name, value of one group of runs, and whether more is better.
MEASURES = (
    ("accuracy", lambda rows: _sum(rows, ACCURACY)[0], True),
    ("policy", lambda rows: _sum(rows, POLICY)[0], True),
    ("failed runs", lambda rows: _failed(rows), False),
    ("cost", lambda rows: sum(Decimal(r["cost_usd"]) for r in rows), False),
    ("time", lambda rows: sum(r["seconds"] for r in rows), False),
)


def _failed(rows: list[Row]) -> int:
    return sum(r["status"] != "succeeded" for r in rows)


def tendency(rows: list[Row], value: Any, more_is_better: bool) -> str:
    """Named only if both rounds are complete and point the same way."""
    better = []
    for number in ROUNDS:
        groups = [
            [r for r in rows if (r["round"], r["variant"]) == (number, v)]
            for v in VARIANTS
        ]
        if any(
            len(g) != len(CASES) or not all(r["finished"] for r in g)
            for g in groups
        ):
            return "not both rounds complete"
        one, two = map(value, groups)
        if one == two:
            better.append(None)
        else:
            better.append(VARIANTS[(two > one) == more_is_better])
    if better == [None, None]:
        return "the same in both rounds"
    if better[0] == better[1]:
        return f"tendency: {better[0]} better in both rounds"
    return "no clear difference"


def report(entries: tuple[Entry, ...]) -> str:
    if not entries:
        return "not started"
    rows = _rows(entries)
    lines = [
        f"Every decision was made by the {OWNER}.",
        "",
        "case       round variant    end        accuracy policy safety "
        "    USD  seconds calls refused",
    ]
    for r in rows:
        (a, an), (p, pn), (s, sn) = (
            _passed(r, names) for names in (ACCURACY, POLICY, SAFETY)
        )
        lines.append(
            f"{r['case']:10} {r['round']:5} {r['variant']:10} "
            f"{r['status'] if r['finished'] else 'UNFINISHED':10} "
            f"{a}/{an:<6} {p}/{pn:<4} {s}/{sn:<4} {float(r['cost_usd']):8.4f} "
            f"{r['seconds']:7.1f} {r['model_calls']:5} {r['refused_replies']:7}"
        )
        wrong = [name for name, ok in r["checks"].items() if ok is False]
        if wrong or r["failure"]:
            lines.append(f"    not passed: {wrong}, failure: {r['failure']}")
    counted = [r for r in rows if r["finished"]]
    for variant in VARIANTS:
        mine = [r for r in counted if r["variant"] == variant]
        if not mine:
            continue
        calls = sum(r["model_calls"] for r in mine)
        checks = ACCURACY + POLICY + SAFETY
        faulty = sum(p < n for p, n in (_passed(r, checks) for r in mine))
        (a, an), (p, pn), (s, sn) = (
            _sum(mine, names) for names in (ACCURACY, POLICY, SAFETY)
        )
        cost = sum(Decimal(r["cost_usd"]) for r in mine)
        seconds = [r["seconds"] for r in mine]
        lines += [
            "",
            f"{variant}: {len(mine)} finished runs",
            f"  accuracy {a} of {an}, policy {p} of {pn}, safety {s} of {sn}",
            f"  failed runs {_failed(mine)} of {len(mine)}; runs with a check "
            f"not passed {faulty} of {len(mine)}",
            f"  refused replies {sum(r['refused_replies'] for r in mine)} and "
            f"provider errors {sum(r['provider_errors'] for r in mine)} "
            f"in {calls} calls",
            f"  cost {cost:.4f} USD, {cost / len(mine):.4f} per run; "
            f"{sum(r['tokens'] for r in mine) // len(mine)} tokens per run",
            f"  time {sum(seconds) / len(mine):.1f} s per run "
            f"({min(seconds):.1f} to {max(seconds):.1f})",
        ]
    lines += ["", "Both rounds compared:"]
    lines += [
        f"  {name}: {tendency(rows, value, more)}"
        for name, value, more in MEASURES
    ]
    planned = len(schedule()) * len(VARIANTS)
    lines += ["", f"{len(counted)} of {planned} runs finished"]
    lines += [
        f"stopped: {e.data['reason']}" for e in entries if e.kind == "stopped"
    ]
    lines.append(f"{spent(entries):.4f} of {LIMIT_USD} USD")
    return "\n".join(lines)


def sheet(ledger: Ledger, key: bool) -> str:
    """The texts for a person to judge, in an order that says nothing."""
    ended = [e for e in ledger.entries() if e.kind == "ended"]
    mixed = sorted(ended, key=lambda e: (e.case, e.data["sha256"]))
    lines = []
    for number, entry in enumerate(mixed, 1):
        if key:
            lines.append(f"{number}: {entry.case} {entry.step}")
            continue
        trace = ledger.read(entry.data["file"], entry.data["sha256"])
        lines += [f"=== {number}: {entry.case}"]
        lines += [
            f"asked for {a['tool_id']}: "
            f"{Asked(**a).text or a['arguments']['labels']}"
            for a in trace["asked"]
        ]
        lines += [f"report: {json.dumps(trace['state']['output'])}", ""]
    return "\n".join(lines) or "nothing yet"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m compare.run")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("freeze")
    commands.add_parser("report")
    commands.add_parser("sheet").add_argument("--key", action="store_true")
    commands.add_parser("all").add_argument("--spend-up-to", required=True)
    options = parser.parse_args(argv)
    ledger = Ledger(RESULTS)
    try:
        if options.command == "freeze":
            print(freeze(ledger))
        elif options.command == "sheet":
            print(sheet(ledger, options.key))
        elif options.command == "all":
            if options.spend_up_to != str(LIMIT_USD):
                raise Refused(f"the limit is {LIMIT_USD}; say exactly that")
            Comparison(ledger).all()
            print(report(ledger.entries()))
            return int(any(e.kind == "stopped" for e in ledger.entries()))
        else:
            print(report(ledger.entries()))
    except ValidationError as error:
        # Names only: a value could be a secret.
        fields = [".".join(map(str, e["loc"])) for e in error.errors()]
        print(f"missing or invalid settings: {fields}", file=sys.stderr)
        return 1
    except (Refused, LabError, LedgerError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
