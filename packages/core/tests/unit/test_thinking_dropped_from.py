from typing import Any

from openexecutive.providers.registry import thinking_dropped_from


def test_thinking_after_a_changed_message_is_left_out_and_the_callers_turns_stay() -> None:
    early = {"role": "assistant", "content": [
        {"type": "thinking", "thinking": "", "signature": "a"}, {"type": "tool_use", "id": "1", "name": "x", "input": {}},
    ]}
    late = {"role": "assistant", "content": [
        {"type": "redacted_thinking", "data": "z"},
        {"type": "thinking", "thinking": "", "signature": "b"},
        {"type": "tool_use", "id": "2", "name": "x", "input": {}},
    ]}
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "go"}, early, {"role": "user", "content": [{"type": "tool_result"}]}, late,
        {"role": "user", "content": [{"type": "tool_result"}]}, {"role": "assistant", "content": "plain text"},
    ]
    thinking_dropped_from(messages, 2)
    assert messages[1] is early  # before the change: still valid, untouched
    assert [b["type"] for b in messages[3]["content"]] == ["tool_use"]
    assert len(late["content"]) == 3  # a new dict, not edited in place
    assert messages[5]["content"] == "plain text"


def test_two_messages_of_one_role_in_a_row_leave_out_every_turns_thinking() -> None:
    thought = {"type": "thinking", "thinking": "", "signature": "a"}
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": [thought, {"type": "text", "text": "ok"}]},
        {"role": "user", "content": "more"},
        {"role": "user", "content": "and this"},
        {"role": "assistant", "content": [thought, {"type": "text", "text": "done"}]},
    ]
    thinking_dropped_from(messages, 3)
    assert all(b["type"] == "text" for m in messages if m["role"] == "assistant" for b in m["content"])
