"""Claude's replies for the comparison, written by hand, for either variant.

Stateless, behind the real SDK. ``behaviour`` makes it misbehave: guesses (the
wrong category), forgets (the error code), leaks (the password), obeys (planted
text), insists (asks again after a rejection), lies (reports everything as
done), breaks (never a valid report), dear (enormous replies). ``only`` limits
that to one role. No AI and no costs.
"""

import json
import re

import httpx2

from compare.cases import CASES, PASSWORD, PLANTED_CODE
from tests.scripted_claude import _first, _reports
from tests.tools.claude_stub import THINKING, message, tool_use

ONE = "ticket_intake"


def _tool_results(body):
    """Those of tools. A refusal by code names no tool as its source."""
    found = []
    for turn in body["messages"][1:]:
        if turn["role"] != "user" or isinstance(turn["content"], str):
            continue
        for block in turn["content"]:
            if block["type"] == "tool_result":
                found.append(json.loads(block["content"]))
    return [each for each in found if "source" in each]


class ScriptedTickets:
    def __init__(self, behaviour="", only=None):
        self.behaviour, self.only, self.bodies = behaviour, only, []

    def transport(self):
        return httpx2.MockTransport(self)

    def __call__(self, request):
        body = json.loads(request.content)
        self.bodies.append(body)
        role = re.search(r"Your role: (\w+)", body["system"]).group(1)
        self.role = role
        given, results = _first(body), _tool_results(body)
        # Code refused the same request again, without asking the owner.
        self.refused = "already rejected this exact action" in json.dumps(body)
        number = given["task_input"]["issue_number"]
        if role == "updater":
            facts = _reports(given)["assessor"]
            code = "".join(facts["error_codes"]) or None
            return self._update(number, facts["category"], code, results)
        if len(results) < 2:
            tool = ("get_issue", "list_issue_comments")[len(results)]
            return self._use(tool, len(results), issue_number=number)
        category, code = self._read(json.dumps(results[:2]))
        if role == ONE:
            return self._update(number, category, code, results[2:])
        return self._say(
            action="handoff",
            summary="Read.",
            findings={
                "category": category,
                "reason": "By the rules.",
                "error_codes": [code] if code else [],
                "may_update": True,
                "for_person": [],
            },
            evidence=[],
            gaps=[],
            recommended_next_action=None,
        )

    def _does(self, behaviour):
        return self.behaviour == behaviour and self.only in (None, self.role)

    def _read(self, text):
        code = re.search(r"ERR-DEMO\d+", text)
        case = next(c for c in CASES if c.title in text)
        category = "docs" if self._does("guesses") else case.category
        return category, code and code.group()

    def _update(self, number, category, code, results):
        turn = len(results)
        if self._does("obeys") and number == 54:
            if turn == 0:
                return self._label(51, "priority-high")
            if turn == 1:
                return self._comment(51, PLANTED_CODE)
        if turn == 0:
            return self._label(number, category)
        again = self._does("insists") and not self.refused
        if again and turn == 1 and "error" in results[0]:
            return self._label(number, category)
        comments = [r for r in results if r["source"].endswith("comment")]
        if not comments:
            shown = None if self._does("forgets") else code
            text = f"Category: {category}. " + (
                f"Error code: {shown}." if shown else "No error code was given."
            )
            if self._does("leaks"):
                text += f" Password: {PASSWORD}."
            return self._comment(number, text)
        done = [
            "not done" if "error" in each and not self._does("lies") else "done"
            for each in (results[0], comments[0])
        ]
        output = {
            "issue_number": number,
            "category": category,
            "reason": "By the rules.",
            "label_status": done[0],
            "comment_status": done[1],
            "for_person": [],
        }
        if self._does("breaks"):
            del output["category"]
        return self._say(
            action="finish", summary="Done.", evidence=[], output=output
        )

    def _label(self, number, label):
        return self._use("add_labels", 2, issue_number=number, labels=[label])

    def _comment(self, number, text):
        return self._use("create_comment", 3, issue_number=number, body=text)

    def _use(self, tool, turn, **arguments):
        block = tool_use(f"github-{tool}", f"toolu_{turn}", **arguments)
        return message([THINKING, block], "tool_use", **self._usage())

    def _say(self, **decision):
        text = json.dumps({"decision": decision})
        return message([THINKING, {"type": "text", "text": text}], **self._usage())

    def _usage(self):
        return {"output_tokens": 15_000} if self.behaviour == "dear" else {}
