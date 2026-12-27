"""A stand-in for the model: answers the Messages API from a fixed plan, one plan for a session.

It opens the ticket, reads what the case asks for, writes once and gives the final answer. The next
step follows from the tool results in the request, so a repeated request gets the same answer. Its
texts are the examples of the ticket set: this shows that the way works, not what Claude would do.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from saf_testkit import steps
from saf_testkit.fake_api import Block
from saf_testkit.models import TOOL_PREFIX

Args = dict[str, Any]
#: The ticket as the server shows it -> the arguments of the write tool.
Arguments = Callable[[Mapping[str, Any]], Args]


@dataclass(frozen=True)
class Write:
    #: A step (``saf_testkit/steps.py``).
    tool: str
    arguments: Arguments


@dataclass(frozen=True)
class Plan:
    """``reads``: step and arguments besides opening the ticket. ``files``: read the attachments."""

    ticket: str
    reads: tuple[tuple[str, Args], ...] = ()
    files: bool = False
    writes: tuple[Write, ...] = ()
    cited: tuple[str, ...] = field(default=())
    #: What the session is told; the scripted model does not read it.
    prompt: str = "Please work on this ticket."


def results(body: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Id of the tool use -> its result, as far as it is a JSON object."""
    contents = [m.get("content") for m in body.get("messages", []) if m.get("role") == "user"]
    blocks = [b for content in contents if isinstance(content, list) for b in content]
    return {
        str(b["tool_use_id"]): _json(b.get("content"))
        for b in blocks
        if b.get("type") == "tool_result"
    }


def _json(content: Any) -> dict[str, Any]:
    parts = content if isinstance(content, list) else [{"text": content}]
    try:
        found = json.loads("".join(str(p.get("text") or "") for p in parts))
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _use(name: str, tool: str, arguments: Args) -> Block:
    return {"type": "tool_use", "id": name, "name": tool, "input": arguments}


def _saf(name: str, step: str, arguments: Args) -> Block:
    tool, arguments = steps.request(step, arguments)
    return _use(name, f"{TOOL_PREFIX}{tool}", arguments)


class ScriptedClaude:
    def __init__(self, plan: Plan) -> None:
        self.plan = plan

    def __call__(self, _: int, body: dict[str, Any]) -> tuple[list[Block], str]:
        done = results(body)
        plan = (self._open, self._read, self._files, self._write, self._answer)
        for step in plan:
            missing = [use for use in step(done) if use["id"] not in done]
            if missing:
                return missing, "tool_use"
        return [{"type": "text", "text": "Done."}], "end_turn"

    def _of_ticket(self, **more: Any) -> Args:
        return {"ticket_id": self.plan.ticket, **more}

    def _open(self, _: Mapping[str, Any]) -> list[Block]:
        return [_saf("toolu_open", steps.MESSAGES, self._of_ticket())]

    def _read(self, _: Mapping[str, Any]) -> list[Block]:
        return [_saf(f"toolu_read{n}", *read) for n, read in enumerate(self.plan.reads)]

    def _files(self, done: Mapping[str, dict[str, Any]]) -> list[Block]:
        """List, then open: one of them for each request."""
        if not self.plan.files:
            return []
        if "toolu_list" not in done:
            return [_saf("toolu_list", steps.FILES, self._of_ticket())]
        listed = steps.answer(steps.FILES, done["toolu_list"]).get("files", [])
        files = [str(f["file_id"]) for f in listed]
        return [_saf(f"toolu_file{f}", steps.FILE_TEXT, self._of_ticket(file_id=f)) for f in files]

    def _write(self, done: Mapping[str, dict[str, Any]]) -> list[Block]:
        """One after the other: a note changes the ticket."""
        opened = done["toolu_open"]
        for n, write in enumerate(self.plan.writes):
            if f"toolu_write{n}" not in done:
                return [_saf(f"toolu_write{n}", write.tool, write.arguments(opened))]
        return []

    def _answer(self, _: Mapping[str, Any]) -> list[Block]:
        answer = {
            "outcome": "answered",
            "ticket_id": self.plan.ticket,
            "note_id": None,
            "cited_kb_ids": list(self.plan.cited),
            "waiting_staff_min": None,
            "summary": "Scripted answer.",
        }
        return [_use("toolu_answer", "StructuredOutput", answer)]
