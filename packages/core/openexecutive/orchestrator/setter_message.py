"""The message a follow-up's run writes for the person who set it.

A follow-up a teammate set for themselves ("check the inbox every hour and
tell me what came in") runs without them, and the runner sends what the run
wrote to their own address, once (``scheduler.runner._run_teammate_followup``).
The run is told to write the message and send nothing, but its stored intent
often says "send Logan a short update", so it would also send it itself: a
second copy, or a "Message someone" card for every hour that stacks up while
the runner's email already went.

On such a run (``Session.message_for_person_id``), a send to that person —
``message_person`` with their id (or 0, which the model passes for "the person
this is for"), a chat DM to one of their own ids, or a mail
send only to their own addresses — is the message itself: its text is kept on
the session (``Session.messages_for_person``) and the runner sends it, once.
Every other step goes on to the turn's own handlers as before.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

Handler = Callable[[dict[str, Any]], Awaitable[Any]]

# The chat DM tools: the argument that names who they reach, and the
# person's own id for it.
_DM_TOOLS: dict[str, tuple[str, str]] = {
    "send_telegram_message": ("chat_id", "telegram_chat_id"),
    "send_slack_dm": ("user_id", "slack_user_id"),
    "send_discord_dm": ("discord_user_id", "discord_user_id"),
}

_KEPT_NOTE = (
    "This is the message to {name}: it is sent to them once, when this run "
    "ends, together with anything else you send them on this run, so it is "
    "not sent again here. Reply with it as your answer."
)


def setter_of(session: Any) -> Any | None:
    """The person this run writes a message for, or None on any other turn."""
    person_id = getattr(session, "message_for_person_id", None)
    if person_id is None:
        return None
    from openexecutive.people.store import get_person

    try:
        return get_person(int(person_id))
    except Exception:
        return None


def _keep(session: Any, person: Any, text: str) -> str:
    kept = getattr(session, "messages_for_person", None)
    if isinstance(kept, list):
        kept.append(text.strip())
    name = getattr(person, "full_name", "") or "them"
    return json.dumps({"status": "kept", "note": _KEPT_NOTE.format(name=name)})


def _names_them(tool: str, tool_input: dict[str, Any], person: Any) -> bool:
    if tool == "message_person":
        try:
            person_id = int(tool_input.get("person_id"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            # Not an id at all ("sam"): the tool's own error lets it look
            # the person up.
            return False
        # Their own id, or 0, which the model passes for "the person this is
        # for" (the lab's case). Any other id is a guess at someone else:
        # the tool answers it.
        return person_id in (person.id, 0)
    key, attr = _DM_TOOLS[tool]
    own = str(getattr(person, attr, None) or "").strip()
    return bool(own) and str(tool_input.get(key) or "").strip() == own


def _with_artifact(text: str, tool_input: dict[str, Any], person: Any) -> str:
    """``text`` with the artifact it shares, as ``message_person`` adds it
    (its title and link). "" when that artifact can't be read, so the call
    goes on to the tool, which says why."""
    artifact_id = str(tool_input.get("artifact_id") or "").strip()
    if not text or not artifact_id:
        return text
    from openexecutive.config import get_settings
    from openexecutive.orchestrator.schedule_tools import _artifact_link_line

    try:
        link = _artifact_link_line(artifact_id, get_settings().ui_base_url, int(person.id))
    except LookupError:
        return ""
    return f"{text.rstrip()}\n\n{link}"


def _arguments(tool_input: dict[str, Any]) -> Any:
    """A ``call_tool``'s arguments, decoded when the model sent them as a JSON
    string (the gateway decodes those too)."""
    arguments = tool_input.get("arguments")
    if isinstance(arguments, str):
        try:
            return json.loads(arguments)
        except ValueError:
            return None
    return arguments


def keeps(session: Any, tool_name: str, tool_input: Any) -> bool:
    """Whether this step is the run's message to its person, which the
    handlers here keep: it reaches only them, so like a message only to the
    owner (``levels.only_to_owner``) it never waits on a card. A direct
    call's ``tool_name`` and input, or ``call_tool`` with the gateway's
    ``{"name", "arguments"}``. Fails closed."""
    try:
        person = setter_of(session)
        if person is None or not isinstance(tool_input, dict):
            return False
        if tool_name == "call_tool":
            arguments = _arguments(tool_input)
            return (
                isinstance(arguments, dict)
                and _mail_only_to(str(tool_input.get("name") or ""), arguments, person)
                and not _has_attachment(arguments)
                and bool(_mail_text(arguments).strip())
            )
        if tool_name not in ("message_person", *_DM_TOOLS) or not str(tool_input.get("text") or "").strip():
            return False
        if tool_input.get("artifact_id") and not _with_artifact("x", tool_input, person):
            return False
        return _names_them(tool_name, tool_input, person)
    except Exception:
        return False


def handlers_for(handlers: dict[str, Handler], session: Any) -> dict[str, Handler]:
    """``handlers`` with a send to the run's person kept as its message."""
    person = setter_of(session)
    if person is None:
        return handlers
    out = dict(handlers)
    for name in ("message_person", *_DM_TOOLS):
        inner = handlers.get(name)
        if inner is None:
            continue

        async def wrapped(tool_input: dict[str, Any], _name: str = name, _inner: Handler = inner) -> Any:
            if isinstance(tool_input, dict) and _names_them(_name, tool_input, person):
                text = _with_artifact(str(tool_input.get("text") or "").strip(), tool_input, person)
                if text:
                    return _keep(session, person, text)
            return await _inner(tool_input)

        out[name] = wrapped
    return out


def _mail_text(arguments: dict[str, Any]) -> str:
    """A mail send's text: Gmail's ``body``, else the first ``content``
    string anywhere in it (Outlook's ``body.Message.Body.Content``), as plain
    text when its format says HTML (Gmail's ``body_format``, Outlook's
    ``contentType`` beside the content): the runner sends it as written."""
    from openexecutive.integrations.workspace._html import html_to_text
    from openexecutive.orchestrator.mcp_gateway import _norm_key

    def is_html(holder: dict[str, Any], *keys: str) -> bool:
        return any(
            _norm_key(str(k)) in keys and str(v).strip().lower() == "html" for k, v in holder.items()
        )

    body = arguments.get("body")
    if isinstance(body, str):
        return html_to_text(body) if is_html(arguments, "bodyformat") else body

    def walk(value: Any) -> str:
        if isinstance(value, dict):
            for key, v in value.items():
                if isinstance(v, str) and _norm_key(str(key)) == "content":
                    return html_to_text(v) if is_html(value, "contenttype") else v
            for v in value.values():
                found = walk(v)
                if found:
                    return found
        elif isinstance(value, list):
            for v in value:
                found = walk(v)
                if found:
                    return found
        return ""

    return walk(arguments)


def _has_attachment(value: Any) -> bool:
    """Whether a mail send carries a file anywhere in its arguments (Gmail's
    ``attachments``, Outlook's ``Message.Attachments``)."""
    from openexecutive.orchestrator.mcp_gateway import _norm_key

    if isinstance(value, dict):
        return any(
            (_norm_key(str(k)) == "attachments" and bool(v)) or _has_attachment(v) for k, v in value.items()
        )
    if isinstance(value, list):
        return any(_has_attachment(v) for v in value)
    return False


def _mail_only_to(tool: str, arguments: dict[str, Any], person: Any) -> bool:
    from openexecutive.orchestrator.mcp_gateway import _norm_key, _normalize_tool_name
    from openexecutive.orchestrator.take_the_lead import _MAIL_SEND_TOOLS, _mail_addresses

    if _normalize_tool_name(tool) not in _MAIL_SEND_TOOLS:
        return False
    recipients = _mail_addresses(arguments, _norm_key)
    if not recipients:
        return False
    own = {a.strip().lower() for a in [person.email or "", *person.email_aliases] if a and a.strip()}
    return recipients <= own


def call_tool_for(call_tool: Handler, session: Any) -> Handler:
    """The gateway's ``call_tool`` with a mail send only to the run's person
    kept as its message."""
    person = setter_of(session)
    if person is None:
        return call_tool

    async def handler(tool_input: dict[str, Any]) -> Any:
        if isinstance(tool_input, dict):
            arguments = _arguments(tool_input)
            name = str(tool_input.get("name") or "")
            # A mail with a file goes on as it is: the runner sends text only.
            if isinstance(arguments, dict) and _mail_only_to(name, arguments, person) and not _has_attachment(arguments):
                text = _mail_text(arguments).strip()
                if text:
                    return _keep(session, person, text)
        return await call_tool(tool_input)

    return handler
