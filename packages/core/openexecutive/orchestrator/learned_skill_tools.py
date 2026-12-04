"""``keep_skill`` and ``open_skill``: the Executive keeps how it did a job,
and reads it back the next time (``memory.learned_skills``).

``keep_skill`` only notes the skill; once the reply is written,
``learned_skills.keep_turn_skills`` checks it again and keeps it for the
speaker alone. ``open_skill`` reads one of the speaker's own skills, offered
by name in the turn's ``<skills>`` block, and counts a use.

Neither tool allows a step: following a skill, every step goes through the
usual Approvals level, Your rules and In training. Neither is offered to an
unattended run or a turn private to the principal by email
(``schedule_tools``' withheld sets). Their dispatch audit rows are private
(``executive._private_tool_row``): a skill is the speaker's own.

The schemas are static, so the cached tool prefix never moves.
"""
from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Awaitable, Callable
from typing import Any

KEEP_SKILL_TOOL: dict[str, Any] = {
    "name": "keep_skill",
    "description": (
        "Keep how you did a job for this person, so the next time you do the same kind of job you can "
        "start from it instead of working it out again. Use it after a job that took several steps, "
        "hit a dead end and found a way round, or that the person corrected; or, after following a "
        "skill you opened, when a step no longer worked (same name, with what changed). Never for a "
        "one-off lookup or a plain answer; most turns keep nothing. Write it in plain everyday words, "
        "naming sites, folders and services by name: no links, addresses, tool names, record ids, "
        "passwords or codes. It allows nothing: every step still goes through the usual approvals. "
        "They can see, edit and remove it under Memories."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "The job, in a few words, e.g. 'Pay the power bill'. Reuse a skill's name to update it.",
            },
            "when_to_use": {
                "type": "string",
                "description": "One line on when it applies, e.g. 'When asked to pay or check the power bill'.",
            },
            "steps": {
                "type": "array",
                "items": {"type": "string"},
                "description": "The steps that worked, in order, one short line each.",
            },
            "watch_out": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Traps you hit and the way round each, one short line each.",
            },
            "check": {
                "type": "string",
                "description": "How to tell the job worked.",
            },
            "change": {
                "type": "string",
                "description": "When updating a skill: what you changed and why, in one line.",
            },
        },
        "required": ["name", "when_to_use", "steps"],
    },
}

OPEN_SKILL_TOOL: dict[str, Any] = {
    "name": "open_skill",
    "description": (
        "Read one of this person's skills (how you did a job like this before), by the id the <skills> "
        "block gives, before you start that job. Follow it where it still holds; it allows nothing on "
        "its own, and the current request wins."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"id": {"type": "integer", "description": "The skill's id from the <skills> block."}},
        "required": ["id"],
    },
}

LEARNED_SKILL_TOOLS: list[dict[str, Any]] = [KEEP_SKILL_TOOL, OPEN_SKILL_TOOL]


# Keep calls noted per turn (audit turn id), so a call past
# ``learned_skills.MAX_PER_TURN`` hears at once that it isn't kept.
_NOTED_THIS_TURN: dict[str, int] = {}
_TURNS_REMEMBERED = 256
# Keep calls of one round run on worker threads at once.
_NOTED_LOCK = threading.Lock()


def _count_this_turn() -> int:
    """This turn's keep calls noted so far, counting this one."""
    from openexecutive.audit.context import get_active_turn_id

    turn = get_active_turn_id() or ""
    with _NOTED_LOCK:
        if turn not in _NOTED_THIS_TURN:
            while len(_NOTED_THIS_TURN) >= _TURNS_REMEMBERED:
                _NOTED_THIS_TURN.pop(next(iter(_NOTED_THIS_TURN)))
            _NOTED_THIS_TURN[turn] = 0
        _NOTED_THIS_TURN[turn] += 1
        return _NOTED_THIS_TURN[turn]


def _keep_skill(tool_input: dict[str, Any]) -> str:
    from openexecutive.memory import learned_skills
    from openexecutive.orchestrator import outside_content
    from openexecutive.orchestrator.schedule_tools import current_session

    reason = learned_skills.why_not_kept(current_session.get())
    if reason is not None:
        return json.dumps({"status": "not_kept", "message": reason})
    draft = learned_skills.check_skill(tool_input)
    if draft is None:
        return json.dumps({"status": "not_kept", "message": (
            "Not kept: give a short name, one line on when it applies and at least one step, in plain "
            "words, with no links, addresses, tool names, record ids, passwords or codes."
        )})
    if _count_this_turn() > learned_skills.MAX_PER_TURN:
        return json.dumps({"status": "not_kept", "message": (
            f"Not kept: at most {learned_skills.MAX_PER_TURN} are kept from one reply. Carry on with the reply."
        )})
    return json.dumps({
        "status": "noted",
        "skill": {"name": draft.name, "when_to_use": draft.when, "steps": list(draft.steps),
                  "watch_out": list(draft.watch_out), "check": draft.check, "change": draft.note,
                  # Read so far this turn; the keep step adds what was read after.
                  "outside": learned_skills.read_outside(outside_content.current())},
        "message": (
            "Noted. It is kept once your reply is written, if this reply did the job in a few steps or "
            "followed one they had; the chat then shows it under Memory updated. Don't tell them it is "
            "saved."
        ),
    })


def _open_skill(tool_input: dict[str, Any]) -> str:
    from openexecutive.memory import learned_skills
    from openexecutive.memory.worked_out import _their_own_turn
    from openexecutive.orchestrator.schedule_tools import current_session

    session = current_session.get()
    person_id = getattr(session, "caller_person_id", None)
    try:
        skill_id = int(tool_input.get("id"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return json.dumps({"status": "not_found", "message": "Give the skill's id from the <skills> block."})
    if (not learned_skills._enabled() or not isinstance(person_id, int)
            or not _their_own_turn(session, person_id)):
        return json.dumps({"status": "not_found", "message": "No skill of this person's by that id."})
    skill = learned_skills.get_skill(skill_id, person_id=person_id)
    if skill is None or skill.get("retired_at"):
        return json.dumps({"status": "not_found", "message": "No skill of this person's by that id."})
    if skill.get("private"):
        # Kept on a turn that touched their mailbox: this turn becomes private
        # the same way before its steps enter it, so nothing from it reaches
        # shared memory (as recall_history does for their notes).
        from types import SimpleNamespace

        from openexecutive.orchestrator.history_tools import _keep_private

        if not _keep_private(session, SimpleNamespace(id=person_id)):
            return json.dumps({"status": "not_opened", "message": (
                "I couldn't keep this conversation private, so I didn't open that one. Do the job without it.")})
    if not learned_skills._no_speaker(session):
        learned_skills.record_use(skill_id, person_id=person_id)
    text = learned_skills.render_skill(skill)
    if skill.get("from_outside"):
        # Written on a turn that read outside text: checked like the quoted
        # words it may carry, and the level decides what follows.
        from openexecutive.orchestrator import outside_content

        outside_content.mark_pending(outside_content.QUOTED, text)
    return json.dumps({"status": "ok", "name": skill["name"], "skill": text})


async def handle_keep_skill(tool_input: dict[str, Any]) -> str:
    # Off the event loop: the own-turn check reads the People list.
    return await asyncio.to_thread(_keep_skill, tool_input)


async def handle_open_skill(tool_input: dict[str, Any]) -> str:
    return await asyncio.to_thread(_open_skill, tool_input)


LEARNED_SKILL_TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], Awaitable[str]]] = {
    "keep_skill": handle_keep_skill,
    "open_skill": handle_open_skill,
}
