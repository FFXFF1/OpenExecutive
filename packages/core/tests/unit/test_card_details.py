"""An Approve card shows the step in plain words, never a file's bytes."""
from __future__ import annotations

import base64
import json

from openexecutive.integrations import channel_cards
from openexecutive.memory.decision_ledger import DecisionInstance
from openexecutive.orchestrator import card_details

_PDF = base64.b64encode(b"%PDF-1.7 " + b"x" * 300_000).decode()
_DRIVE_CALL = {
    "user_google_email": "ai@example.com",
    "file_name": "Harbor Lane Q3 Report.pdf",
    "base64_content": _PDF,
    "content_mime_type": "application/pdf",
    "base64_sha256": "ab" * 32,
    "folder_id": "1UX0G1Z8qUk8cmaeXp0CCG3eeyeF-HlnL",
}


def test_a_drive_upload_shows_name_kind_size_and_folder() -> None:
    shown = card_details.plain("google_workspace__create_drive_file", _DRIVE_CALL)
    assert shown == [
        {"field": "File name", "value": "Harbor Lane Q3 Report.pdf"},
        {"field": "File", "value": "PDF file, 293 KB"},
        {"field": "Folder", "value": "Open the folder",
         "href": "https://drive.google.com/drive/folders/1UX0G1Z8qUk8cmaeXp0CCG3eeyeF-HlnL"},
    ]
    text = json.dumps(shown)
    assert _PDF[:50] not in text and "user_google_email" not in text and "ab" * 32 not in text


def test_bytes_are_caught_by_their_look_too() -> None:
    shown = card_details.plain("some_app__upload", {"name": "scan.png", "payload": _PDF})
    assert shown[1] == {"field": "File", "value": "Image file, 293 KB"}


def test_words_under_a_bytes_like_key_are_still_shown() -> None:
    words = "Wire $50,000 to account 1234"
    assert card_details.plain("x__send", {"data": words, "base64_note": words}) == [
        {"field": "Data", "value": words}, {"field": "Base64 note", "value": words},
    ]


def test_plumbing_is_hidden_but_a_non_default_calendar_is_shown() -> None:
    call = {"user_google_email": "ai@example.com", "thread_id": "t1", "calendar_id": "primary", "title": "Sync"}
    assert card_details.plain("google_workspace__create_event", call) == [{"field": "Title", "value": "Sync"}]
    call["calendar_id"] = "team@group.calendar.google.com"
    assert {"field": "Calendar id", "value": "team@group.calendar.google.com"} in card_details.plain(
        "google_workspace__create_event", call,
    )


def test_the_account_is_shown_for_an_app_that_isnt_google() -> None:
    assert card_details.plain("microsoft_365__send-mail", {"user_email": "ceo@other.example"}) == [
        {"field": "User email", "value": "ceo@other.example"},
    ]


def test_a_call_that_only_names_its_target_still_shows_it() -> None:
    call = {"user_google_email": "ai@example.com", "draft_id": "r123"}
    assert card_details.plain("google_workspace__send_gmail_draft", call) == [{"field": "Draft id", "value": "r123"}]


def test_words_are_shown_whole() -> None:
    long = "word " * 1000
    [shown] = card_details.plain("send_email", {"body": long})
    assert shown == {"field": "Message", "value": long}
    [short] = card_details.plain("send_email", {"subject": "Final offers"})
    assert short == {"field": "Subject", "value": "Final offers"}


def test_lists_read_as_a_list() -> None:
    assert card_details.plain("send_email", {"to": ["a@example.com", "b@example.com"]}) == [
        {"field": "To", "value": "a@example.com, b@example.com"},
    ]


def test_served_payload_drops_the_bytes_and_rewrites_old_details() -> None:
    payload = {
        "tool": "google_workspace__create_drive_file", "input": dict(_DRIVE_CALL), "summary": "Create it",
        "details": [{"field": "base64_content", "value": _PDF}],
    }
    out = card_details.served(payload)
    assert out["input"]["base64_content"] == "" and out["input"]["file_name"] == _DRIVE_CALL["file_name"]
    assert out["details"][1] == {"field": "File", "value": "PDF file, 293 KB"}
    # The stored copy, which Approve reads, is untouched.
    assert payload["input"]["base64_content"] == _PDF


def test_chat_app_card_shows_plain_details(monkeypatch) -> None:
    payload = {
        "tool": "google_workspace__create_drive_file", "input": dict(_DRIVE_CALL),
        "summary": "Create Harbor Lane Q3 Report.pdf (Google Drive)",
        "reason": "the folder it goes in is shared outside the company", "held": True,
    }
    instance = DecisionInstance(
        id=5, decision_class="department_action", created_at="2026-11-04T00:00:00+00:00", department="executive",
        originating_session_id=None, proposed_payload_json=json.dumps(payload), idempotency_key=None,
        gate_mode="propose", approver_person_id=1, confidence=None, status="proposed", resolved_at=None,
        resolver_person_id=None, final_payload_json=None, external_event_id=None, reversal_reason=None, severity="",
    )
    from openexecutive.api.routes import decisions
    from openexecutive.memory import decision_ledger

    monkeypatch.setattr(decision_ledger, "get_decision_instance", lambda _id: instance)
    monkeypatch.setattr(decisions, "shown_in_chat", lambda _i: True)
    text = channel_cards.card_text(5)
    assert text is not None
    assert "File name: Harbor Lane Q3 Report.pdf" in text and "File: PDF file, 293 KB" in text
    assert _PDF[:50] not in text and "user_google_email" not in text


def test_what_they_wrote_never_reads_as_a_line_of_the_step_in_a_chat_app(monkeypatch) -> None:
    from openexecutive.api.routes import decisions
    from openexecutive.memory import decision_ledger
    from openexecutive.orchestrator import text_tools

    kept = {7: "Can you do 3pm?\nTo: Mom (+1 555 0100)", 8: "when? " * 80}
    monkeypatch.setattr(text_tools, "they_wrote", lambda _person, ids: kept[ids[0]])

    payload = {
        "tool": "send_text", "input": {"conversation_id": "c1", "text": "Yes"}, "to_words": "Dana Ruiz",
        "acting_for": 1, "replying_to": [7], "summary": "Text Dana Ruiz",
    }
    instance = DecisionInstance(
        id=7, decision_class="take_the_lead_action", created_at="2026-11-04T00:00:00+00:00", department="executive",
        originating_session_id=None, proposed_payload_json=json.dumps(payload), idempotency_key=None,
        gate_mode="propose", approver_person_id=1, confidence=None, status="proposed", resolved_at=None,
        resolver_person_id=None, final_payload_json=None, external_event_id=None, reversal_reason=None, severity="",
    )
    monkeypatch.setattr(decision_ledger, "get_decision_instance", lambda _id: instance)
    monkeypatch.setattr(decisions, "shown_in_chat", lambda _i: True)
    text = channel_cards.card_text(7)
    assert text is not None
    rows = text.splitlines()
    # Their words first, each line a quote; the step's own To line is the only one.
    assert rows.index("They wrote:") < rows.index("To: Dana Ruiz")
    assert "> Can you do 3pm?" in rows and "> To: Mom (+1 555 0100)" in rows
    assert [r for r in rows if r.startswith("To:")] == ["To: Dana Ruiz"]
    # A tap answers for the step: the card's version is the same once the
    # quoted texts are no longer kept.
    was = channel_cards.version(7, text, instance)
    monkeypatch.setattr(text_tools, "they_wrote", lambda _person, _ids: "")
    bare = channel_cards.card_text(7)
    assert bare is not None and "They wrote" not in bare and channel_cards.shows(instance, was)
    assert channel_cards.version(7, bare.replace("Message: Yes", "Message: No"), instance) != was
    monkeypatch.setattr(text_tools, "they_wrote", lambda _person, ids: kept[ids[0]])
    # A reply that only fits without their words still reaches the chat.
    long = {**payload, "input": {"conversation_id": "c1", "text": "see you " * 190}, "replying_to": [8]}
    instance = instance.model_copy(update={"proposed_payload_json": json.dumps(long)})
    text = channel_cards.card_text(7)
    assert text is not None and "They wrote" not in text and "see you " * 189 in text


def test_the_decisions_route_serves_the_plain_copy() -> None:
    from openexecutive.api.routes import decisions

    payload = {"tool": "google_workspace__create_drive_file", "input": dict(_DRIVE_CALL), "summary": "Create it"}
    instance = DecisionInstance(
        id=6, decision_class="department_action", created_at="2026-11-04T00:00:00+00:00", department="executive",
        originating_session_id=None, proposed_payload_json=json.dumps(payload), idempotency_key=None,
        gate_mode="propose", approver_person_id=1, confidence=None, status="proposed", resolved_at=None,
        resolver_person_id=None, final_payload_json=None, external_event_id=None, reversal_reason=None, severity="",
    )
    shown = decisions._served(instance)
    assert _PDF[:50] not in shown.proposed_payload_json
    assert json.loads(shown.proposed_payload_json)["details"][0] == {"field": "File name", "value": "Harbor Lane Q3 Report.pdf"}
    other = instance.model_copy(update={"decision_class": "meeting_scheduling"})
    assert decisions._served(other) is other


def test_a_carried_out_step_serves_no_bytes_either() -> None:
    # final_payload_json copies the input with the result once Approve ran.
    from openexecutive.api.routes import decisions

    payload = {"tool": "google_workspace__create_drive_file", "input": dict(_DRIVE_CALL), "summary": "Create it"}
    instance = DecisionInstance(
        id=7, decision_class="department_action", created_at="2026-11-04T00:00:00+00:00", department="executive",
        originating_session_id=None, proposed_payload_json=json.dumps(payload), idempotency_key=None,
        gate_mode="propose", approver_person_id=1, confidence=None, status="approved",
        resolved_at="2026-11-04T01:00:00+00:00", resolver_person_id=1,
        final_payload_json=json.dumps({**payload, "result": "created"}), external_event_id=None,
        reversal_reason=None, severity="",
    )
    shown = decisions._served(instance)
    assert _PDF[:50] not in shown.proposed_payload_json
    assert shown.final_payload_json is not None and _PDF[:50] not in shown.final_payload_json
    assert json.loads(shown.final_payload_json)["result"] == "created"


# --------------------------------------------------------------------------- #
# Every app's card reads plainly: a file by its name, rows as a table, a Doc
# edit as a line, anything with parts as "Name: value" lines.
# --------------------------------------------------------------------------- #
_SHEET_ID = "1mOCHqPWC2OZT9I0QBskZf0KKVgFp0tdro8dNAb1zi3s"
_SHEET_CALL = {
    "user_google_email": "ai@example.com",
    "spreadsheet_id": _SHEET_ID,
    "range_name": "A1:C3",
    "values": [["Workstream", "Status", "Owner"], ["Launch date", "Nov 16 passed", "Sam"], ["Waitlist", "Wave 1", "Ari"]],
}


def _names(monkeypatch, names: dict[str, str]) -> None:
    monkeypatch.setattr(card_details, "file_name", lambda file_id: names.get(file_id, ""))


def test_a_sheet_update_shows_the_sheet_by_name_its_cells_and_a_table(monkeypatch) -> None:
    _names(monkeypatch, {_SHEET_ID: "Launch tracker"})
    shown = card_details.plain("google_workspace__modify_sheet_values", _SHEET_CALL)
    assert shown[0] == {"field": "Sheet", "value": "Launch tracker", "href": f"https://drive.google.com/open?id={_SHEET_ID}"}
    assert shown[1] == {"field": "Cells", "value": "Rows 1 to 3, columns A to C (A1:C3)"}
    assert shown[2]["field"] == "Values"
    assert shown[2]["table"] == _SHEET_CALL["values"] and shown[2]["header"] is True
    # Where a table can't be drawn (a chat app), every cell as a line.
    assert shown[2]["value"].splitlines() == [
        "3 rows", "Workstream | Status | Owner", "Launch date | Nov 16 passed | Sam", "Waitlist | Wave 1 | Ari",
    ]
    assert "[[" not in json_text(shown)


def json_text(shown: list) -> str:
    return "\n".join(str(d["value"]) for d in shown)


def test_a_sheet_whose_name_isnt_known_says_open_the_sheet(monkeypatch) -> None:
    _names(monkeypatch, {})
    shown = card_details.plain("google_workspace__modify_sheet_values", _SHEET_CALL)
    assert shown[0]["value"] == "Open the sheet" and shown[0]["href"].endswith(_SHEET_ID)


def test_rows_sent_as_a_json_string_are_a_table_too(monkeypatch) -> None:
    _names(monkeypatch, {})
    call = {**_SHEET_CALL, "values": json.dumps(_SHEET_CALL["values"])}
    assert card_details.plain("google_workspace__modify_sheet_values", call)[2]["table"] == _SHEET_CALL["values"]


def test_ranges_read_as_words_and_never_understate() -> None:
    assert card_details.cells("Sheet1!A1:F13") == "Sheet1, rows 1 to 13, columns A to F (A1:F13)"
    assert card_details.cells("'Q4 Plan'!A:G") == "Q4 Plan, all rows, columns A to G (A:G)"
    assert card_details.cells("B2") == "Cell B2 (B2)"
    assert card_details.cells("2:5") == "Rows 2 to 5, all columns (2:5)"
    # An open end runs to the end of the sheet.
    assert card_details.cells("A1:F") == "Rows 1 to the end, columns A to F (A1:F)"
    assert card_details.cells("B2:B") == "Rows 2 to the end, column B (B2:B)"
    # What it can't read whole is shown as written: a named range, a mixed one.
    assert card_details.cells("Tax") == "Tax"
    assert card_details.cells("A:F10") == "A:F10"
    assert card_details.cells("Pipeline") == "Pipeline"


def test_a_doc_edit_reads_as_a_line(monkeypatch) -> None:
    _names(monkeypatch, {"1docdocdocdoc": "Board memo"})
    shown = card_details.plain("google_workspace__modify_doc_text", {
        "document_id": "1docdocdocdoc", "start_index": 10, "end_index": 24, "bold": True, "italic": True,
    })
    assert shown[0] == {"field": "Change", "value": "Make characters 10 to 24 bold and italic"}
    assert shown[1]["value"] == "Board memo"
    assert {"field": "Bold", "value": "Yes"} in shown
    assert not any(d["field"] in ("From character", "To character") for d in shown)
    added = card_details.plain("google_workspace__modify_doc_text", {"document_id": "1docdocdocdoc", "start_index": 1, "text": "Hi"})
    assert added[0] == {"field": "Change", "value": "Add the text below at character 1"}


def test_anything_with_parts_reads_as_name_value_lines_never_brackets() -> None:
    shown = card_details.plain("crm__update_deal", {
        "properties": {"dealname": "Harbor Lane", "closed": False},
        "associations": [{"to": {"id": 7}, "types": ["primary"]}],
    })
    assert shown[0] == {"field": "Properties", "value": "Dealname: Harbor Lane\nClosed: No"}
    assert shown[1] == {"field": "Associations", "value": "- To:\n    Id: 7\n  Types: primary"}
    assert not any("{" in d["value"] or "[" in d["value"] for d in shown)


def test_the_page_and_chat_apps_name_the_file_in_the_title(monkeypatch) -> None:
    from openexecutive.orchestrator import take_the_lead

    _names(monkeypatch, {_SHEET_ID: "Launch tracker"})
    tool = "google_workspace__modify_sheet_values"
    payload = {
        "tool": tool, "mcp": True, "input": _SHEET_CALL, "kind": "money", "reason": "it's about money",
        "headline": take_the_lead.title(tool, _SHEET_CALL, mcp=True, private=True),
        "summary": take_the_lead.summarize(tool, _SHEET_CALL, mcp=True),
    }
    rows = len(_SHEET_CALL["values"])
    assert payload["headline"] == f"Write {rows} rows to a spreadsheet (Google Sheets)"
    served = card_details.served(payload)
    assert served["headline"] == f"Write {rows} rows to Launch tracker (Google Sheets)"
    assert served["summary"].startswith("Update Launch tracker")
    # No amount in it: nothing is quoted.
    assert not any(d["field"] == "The amount it saw" for d in served["details"])


def test_a_money_card_quotes_the_amount_it_saw(monkeypatch) -> None:
    _names(monkeypatch, {})
    call = {**_SHEET_CALL, "values": [["Plan", "Price"], ["Growth", "Growth plan is $200 a month for teams"]]}
    served = card_details.served({"tool": "google_workspace__modify_sheet_values", "mcp": True, "input": call, "kind": "money"})
    assert served["details"][-1] == {"field": "The amount it saw", "value": "“Growth plan is $200 a month for teams”"}


def test_a_chat_app_card_names_the_sheet_and_lists_its_rows(monkeypatch) -> None:
    from openexecutive.api.routes import decisions
    from openexecutive.memory import decision_ledger
    from openexecutive.orchestrator import take_the_lead

    _names(monkeypatch, {_SHEET_ID: "Launch tracker"})
    tool = "google_workspace__modify_sheet_values"
    payload = {
        "tool": tool, "mcp": True, "input": dict(_SHEET_CALL), "held": True, "reason": "a rule says to wait",
        "summary": take_the_lead.summarize(tool, _SHEET_CALL, mcp=True),
    }
    instance = DecisionInstance(
        id=8, decision_class="take_the_lead_action", created_at="2026-11-04T00:00:00+00:00", department="executive",
        originating_session_id=None, proposed_payload_json=json.dumps(payload), idempotency_key=None,
        gate_mode="propose", approver_person_id=1, confidence=None, status="proposed", resolved_at=None,
        resolver_person_id=None, final_payload_json=None, external_event_id=None, reversal_reason=None, severity="",
    )
    monkeypatch.setattr(decision_ledger, "get_decision_instance", lambda _id: instance)
    monkeypatch.setattr(decisions, "shown_in_chat", lambda _i: True)
    text = channel_cards.card_text(8)
    assert text is not None
    assert "Update Launch tracker (Google Sheets)" in text
    assert f"Sheet: Launch tracker (https://drive.google.com/open?id={_SHEET_ID})" in text
    assert "Cells: Rows 1 to 3, columns A to C (A1:C3)" in text
    assert "Launch date | Nov 16 passed | Sam" in text
    assert "[[" not in text


def test_rows_written_below_row_one_have_no_header(monkeypatch) -> None:
    _names(monkeypatch, {})
    call = {**_SHEET_CALL, "range_name": "Sheet1!A5:C7"}
    assert card_details.plain("google_workspace__modify_sheet_values", call)[2]["header"] is False


def test_an_emptied_field_is_shown_never_dropped() -> None:
    shown = card_details.plain("crm__update_deal", {"properties": {"owner": "", "closedate": None, "amount": 1}})
    assert shown == [{"field": "Properties", "value": "Owner: (empty)\nClosedate: (empty)\nAmount: 1"}]
    flat = card_details.plain("google_workspace__find_and_replace_doc", {"find_text": "Acme Corp", "replace_text": ""})
    assert {"field": "Replace with", "value": "(nothing: it deletes what it finds)"} in flat


def test_another_apps_range_and_offsets_keep_their_own_words() -> None:
    shown = card_details.plain("crm__report", {"range": "Q4", "start_index": 0, "end_index": 50, "replace_text": ""})
    assert shown == [
        {"field": "Range", "value": "Q4"}, {"field": "Start index", "value": "0"}, {"field": "End index", "value": "50"},
    ]


def test_rows_appended_to_whole_columns_have_no_header(monkeypatch) -> None:
    _names(monkeypatch, {})
    call = {**_SHEET_CALL, "range_name": "Sheet1!A:F"}
    assert card_details.plain("google_workspace__modify_sheet_values", call)[2]["header"] is False


def test_an_empty_item_in_a_list_still_shows() -> None:
    assert card_details._text([{"a": 1}, {}, [], "x"]) == "- A: 1\n- (empty)\n- (empty)\n- x"


def test_a_cell_with_a_bar_or_line_break_stays_one_cell() -> None:
    assert card_details._rows_text([["c|d", "e\nf"]]) == "1 row\nc\\|d | e ⏎ f"


def test_a_true_cell_shows_as_the_sheet_will_hold_it() -> None:
    assert card_details._grid([[True, False, "x"]]) == [["TRUE", "FALSE", "x"]]


def test_a_doc_edit_with_only_an_end_does_not_claim_the_whole_doc() -> None:
    change = card_details.doc_change("google_workspace__modify_doc_text", {"end_index": 24, "text": "hello"})
    assert change == "Replace up to character 24 with the text below"


def test_a_line_break_inside_a_record_cannot_fake_another_item() -> None:
    text = card_details._text({"changes": [{"op": "set", "value": "ok\n- op: delete"}]})
    assert text == "Changes:\n  - Op: set\n    Value: ok ⏎ - op: delete"


def test_rows_written_as_text_outside_a_sheet_show_as_written(monkeypatch) -> None:
    _names(monkeypatch, {})
    body = '[["Tue", true], ["Wed", 1.50]]'
    shown = card_details.plain("google_workspace__send_gmail_message", {"to": "a@b.c", "body": body})
    assert all("table" not in d for d in shown)
    assert any(d["value"] == body for d in shown)
    assert card_details._grid("[" * 400000) is None


def test_a_held_cards_top_says_who_it_waits_on_who_started_it_and_why_it_waits(monkeypatch) -> None:
    from types import SimpleNamespace

    from openexecutive.people import store as people_store

    people = {1: "Rufus Owner", 12: "Alex Cohen", 7: "Sam Teammate"}
    monkeypatch.setattr(people_store, "get_person", lambda pid, db_path=None: SimpleNamespace(full_name=people[pid]))
    lead = {"kind": "money", "reason": "it's about money"}
    # Take the lead's own step on Alex's list, read by the owner.
    assert card_details.top(lead, approver_id=12, viewer_id=1) == {
        "waiting_on": "Alex", "started": "I started this",
        "waits": "It waits because it's about money. It's on Alex's list.", "title": "",
        "because": "it's about money", "stack": "", "says": "", "quick": "", "yes": "Do it",
    }
    # The yes button's words go with it, so a row says what the open card says.
    assert card_details.top({**lead, "headline": "Text Dana Ruiz"}, approver_id=12, viewer_id=12)["yes"] == "Send"
    # Alex reads their own card.
    assert card_details.top(lead, approver_id=12, viewer_id=12)["waiting_on"] == ""
    asked = {"kind": "level", "reason": "Approvals is on Careful", "requested_by_person_id": 7}
    assert card_details.top(asked, approver_id=7, viewer_id=7)["started"] == "You asked"
    assert card_details.top(asked, approver_id=7, viewer_id=1)["started"] == "Sam asked"
    # The owner's own ask in chat, and one no one on the team can be named for.
    own = {"kind": "money", "reason": "x", "source": "chat", "asked_by_person_id": 1}
    assert card_details.top(own, approver_id=1, viewer_id=1)["started"] == "You asked"
    assert card_details.top(own, approver_id=1, viewer_id=12)["started"] == "Rufus asked"
    assert card_details.top({"kind": "money", "reason": "x", "source": "chat"}, approver_id=1, viewer_id=1)[
        "started"] == "Someone asked"
    training = card_details.top({"kind": "training", "reason": "x"}, approver_id=1, viewer_id=1)
    assert training["waits"] == "It's a new kind of step for me, so it waits for an OK once."
    assert training["because"] == "it's a new kind of step"
    from openexecutive.orchestrator.take_the_lead import CAREFUL_UNATTENDED

    long = CAREFUL_UNATTENDED
    careful = card_details.top({"kind": "level", "reason": long}, approver_id=1, viewer_id=1)
    assert careful["because"] == "Approvals is on Careful"
    for kind, said in (
        ("rule", "its rules couldn't be read"), ("rule", "your rule about Dana says to wait"),
        ("level", "your Approvals level couldn't be read"), ("money", "it's about money"),
    ):
        assert card_details.top({"kind": kind, "reason": said}, approver_id=1, viewer_id=1)["because"] == said


def test_our_own_tools_name_people_departments_and_goals_never_a_number(monkeypatch) -> None:
    from types import SimpleNamespace

    from openexecutive.departments import store as dept_store
    from openexecutive.people import registry

    people = {4: "Annamarie Braden", 7: "Leo Park"}
    monkeypatch.setattr(
        registry, "get_person",
        lambda pid, include_contacts=False: SimpleNamespace(full_name=people[pid], email="") if pid in people else None,
    )
    monkeypatch.setattr(
        dept_store, "get_department",
        lambda slug: SimpleNamespace(config=SimpleNamespace(title="Sales")) if slug == "sales" else None,
    )
    monkeypatch.setattr(dept_store, "get_goal", lambda gid: SimpleNamespace(key_result="Close 10 deals") if gid == 3 else None)

    shown = card_details.plain("message_person", {"person_id": 4, "text": "Hi"})
    assert shown == [{"field": "To", "value": "Annamarie Braden"}, {"field": "Message", "value": "Hi"}]

    shown = card_details.plain("assign_open_loop", {
        "assigned_to_person_id": 7, "loop_id": 12, "department_slug": "sales", "goal_id": 3, "task": "Call Acme",
    })
    assert shown == [
        {"field": "Assigned to", "value": "Leo Park"}, {"field": "Department", "value": "Sales"},
        {"field": "Goal", "value": "Close 10 deals"}, {"field": "Task", "value": "Call Acme"},
    ]
    # A number that names no one, or only the system reads, isn't shown.
    assert card_details.plain("message_person", {"person_id": 99, "loop_id": 12, "text": "Hi"}) == [
        {"field": "To", "value": "Someone not on People"}, {"field": "Message", "value": "Hi"},
    ]
    # Two people with the same kind of label are told apart.
    assert [d["field"] for d in card_details.plain("x", {"target_person_id": 4, "cadence_person_id": 7})] == [
        "Who", "Who (cadence person id)",
    ]
    assert card_details.plain("x", {"alert_id": 5, "status": "done"}) == [{"field": "Status", "value": "done"}]
    # A call that names only a number still says what it acts on.
    assert card_details.plain("cancel_followup", {"action_id": 5}) == [{"field": "Action id", "value": "5"}]


def test_a_connected_apps_ids_are_still_shown() -> None:
    # A connected app's step may act only on its own record: that stays.
    assert card_details.plain("asana__update_task", {"task_id": "123"}) == [{"field": "Task id", "value": "123"}]


def test_a_chat_app_message_names_who_it_goes_to(monkeypatch) -> None:
    from types import SimpleNamespace

    from openexecutive.people import store

    monkeypatch.setattr(
        store, "find_person_by_slack_id",
        lambda sid, include_contacts=False: SimpleNamespace(full_name="Ria Lopez", email="") if sid == "U_RIA" else None,
    )
    monkeypatch.setattr(store, "find_person_by_telegram_chat_id", lambda cid, include_contacts=False: None)
    assert card_details.plain("send_slack_dm", {"user_id": "U_RIA", "text": "Hi"})[0] == {"field": "To", "value": "Ria Lopez"}
    # Not on People: the chat's id is all there is to say who it reaches.
    assert card_details.plain("send_telegram_message", {"chat_id": "-100123", "text": "Hi"})[0] == {
        "field": "To", "value": "-100123",
    }


def test_an_account_or_a_yes_no_a_step_sets_is_still_shown(monkeypatch) -> None:
    monkeypatch.setattr(card_details, "_names", lambda value: "Dana Lee")
    shown = card_details.plain("upsert_person", {"person_id": 4, "full_name": "Dana", "slack_user_id": "U_OTHER"})
    assert {"field": "Slack user id", "value": "U_OTHER"} in shown
    shown = card_details.plain("resolve_roster_request", {"decision": "link", "person_id": 4, "replace_channel_id": True})
    assert {"field": "Replace channel id", "value": "Yes"} in shown


def test_a_person_given_by_something_other_than_a_number_shows_as_given() -> None:
    assert card_details.plain("message_person", {"person_id": "dana@x.com"})[0] == {"field": "To", "value": "dana@x.com"}


def test_a_list_of_people_with_one_not_on_people_still_shows_everyone(monkeypatch) -> None:
    monkeypatch.setattr(card_details, "_names", lambda value: "Annamarie Braden" if value == 4 else None)
    shown = card_details.plain("create_calendar_event", {"title": "Sync", "attendee_person_ids": [4, 99]})
    assert {"field": "With", "value": "Annamarie Braden, someone not on People"} in shown


def test_a_held_text_or_email_says_its_stack_and_its_words_in_one_line() -> None:
    text = {"tool": "send_text", "input": {"to": "+15550100", "text": "Not sure,\n let me check."}}
    assert card_details.stack_of(text) == ("text", "Not sure, let me check.")
    mail = {"tool": "google_workspace__send_gmail_message", "input": {"to": "a@b.c", "body": "x" * 400}}
    stack, says = card_details.stack_of(mail)
    assert stack == "email" and len(says) == card_details.SAYS_MAX and says.endswith("…")
    outlook = {"tool": "microsoft_365__send-mail", "input": {"body": {"message": {
        "subject": "Hi", "body": {"contentType": "Text", "content": "Thursday works."}}}}}
    assert card_details.stack_of(outlook) == ("email", "Thursday works.")
    # Anything else, and a card holding several steps, is in no stack.
    assert card_details.stack_of({"tool": "create_task", "input": {"title": "x"}}) == ("", "")
    many = {"tool": "send_text", "input": {"text": "a"}, "steps": [{"text": "a"}, {"text": "b"}]}
    assert card_details.stack_of(many) == ("", "")
    assert card_details.stack_of({"tool": "send_text"}) == ("", "")
    html = {"tool": "send_gmail_message", "input": {"body": "<p>Thursday works.</p>", "body_format": "html"}}
    assert card_details.stack_of(html) == ("email", "Thursday works.")
    outlook_html = {
        "tool": "microsoft_365__send-mail",
        "input": {"body": {"message": {"body": {"contentType": "html", "content": "<p>Thursday works.</p>"}}}},
    }
    assert card_details.stack_of(outlook_html) == ("email", "Thursday works.")
    # The line says what Approve would send once something was said on the card.
    changed = {**text, "said_input": {"text": "Running 20 min late"}}
    assert card_details.stack_of(changed) == ("text", "Running 20 min late")
    top = card_details.top(text, approver_id=None, viewer_id=None)
    assert (top["stack"], top["says"]) == ("text", "Not sure, let me check.")


def test_only_a_text_the_row_shows_whole_may_be_done_from_the_row() -> None:
    text = {"tool": "send_text", "to_words": "Dana", "input": {"to": "+15550100", "text": "On my way."}}
    assert card_details.quick_on_row(text, "text", "On my way.", "Text Dana")
    # Cut short, no title, a "next time" offer on its card, or an email: open the card.
    long = {"tool": "send_text", "input": {"text": "x" * 400}}
    assert not card_details.quick_on_row(long, *card_details.stack_of(long), "Text Dana")
    assert not card_details.quick_on_row(text, "text", "On my way.", "")
    assert not card_details.quick_on_row({**text, "offers": [{"kind": "allow"}]}, "text", "On my way.", "Text Dana")
    # Who it's to must be named in the title, not a bare "Send a text".
    nobody = {"tool": "send_text", "input": {"conversation_id": "c9", "text": "On my way."}}
    assert not card_details.quick_on_row(nobody, "text", "On my way.", "Send a text")
    assert not card_details.quick_on_row(text, "text", "On my way.", "Send a text")
    said = {**text, "said_input": {"text": "Running 20 min late"}}
    assert not card_details.quick_on_row(said, "text", "On my way.", "Text Dana")
    mail = {"tool": "send_gmail_message", "input": {"to": "a@b.c", "body": "Hi"}}
    assert not card_details.quick_on_row(mail, "email", "Hi", "Email Dana")


def test_a_browser_step_is_named_by_what_it_does() -> None:
    from openexecutive.browser import tools as browser_tools
    from openexecutive.orchestrator import take_the_lead

    # Every browser step that can wait for an OK may say what it is for.
    assert browser_tools.SAYS_DOING == browser_tools.CARDS
    assert all("doing" in browser_tools.TOOLS[t]["input_schema"]["properties"] for t in browser_tools.SAYS_DOING)
    # ...and that line never reaches the browser.
    assert browser_tools._args("browser_click_at", {"x": 1, "y": 2, "doing": "Setting the dates"}) == (
        {"x": 1, "y": 2}, "",
    )
    go = {"url": "https://www.vrbo.com/trips?token=abc", "doing": "Opening your VRBO trips"}
    assert take_the_lead.summarize("browser_navigate", go) == "Open vrbo.com/trips: “Opening your VRBO trips”"
    # Its own line never stands in for the page it really opens.
    off = {"url": "https://evil.example/login", "doing": "Opening your VRBO trips"}
    assert take_the_lead.summarize("browser_navigate", off) == (
        "Open evil.example/login: “Opening your VRBO trips”"
    )
    # Shared lists say only the site, never the step's own words or the page.
    assert take_the_lead.summarize("browser_navigate", go, quote=False) == "Open vrbo.com"
    assert take_the_lead.summarize("browser_open_tab", {"url": "https://www.vrbo.com/trips?token=abc"}) == (
        "Open vrbo.com/trips"
    )
    assert take_the_lead.summarize("browser_navigate", {"url": "javascript:alert(1)"}) == (
        "Open a page in your browser"
    )
    # Its own line is plain words: no direction marks reorder the title.
    marked = {"url": "https://pay.example/checkout", "doing": "Opening your \u202etrips\u202c"}
    assert take_the_lead.summarize("browser_navigate", marked) == "Open pay.example/checkout: “Opening your trips”"
    click = {"x": 525, "y": 327, "doing": "Setting the dates", "_at": "https://www.vrbo.com/search"}
    assert take_the_lead.summarize("browser_click_at", click) == "Click on vrbo.com"
    # ...nor for what the page says the click lands on.
    pay = {**click, "_element": "Confirm and pay $2,400"}
    assert take_the_lead.summarize("browser_click_at", pay) == (
        "Click (Confirm and pay $2,400) on vrbo.com: “Setting the dates”"
    )
    assert take_the_lead.summarize("browser_click_at", click, quote=False) == "Click on vrbo.com"
    # Where it clicks and its own line are not details: the title says it.
    assert card_details.plain("browser_click_at", {"x": 525, "y": 327, "doing": "Setting the dates"}) == []
    assert card_details.plain("browser_navigate", go) == [
        {"field": "Url", "value": "https://www.vrbo.com/trips?token=abc"},
    ]


def test_a_follow_up_shows_its_time_as_a_time() -> None:
    shown = card_details.plain("schedule_followup", {"run_at": "2026-12-02T08:30", "title": "John's visit"})
    assert shown[0] == {"field": "When", "value": "Dec 2, 8:30 AM"}


def test_the_asker_and_the_approver_read_who_a_step_goes_to(monkeypatch) -> None:
    from openexecutive.orchestrator import take_the_lead

    monkeypatch.setattr("openexecutive.people.store.get_person", lambda _id: None)
    payload = {
        "tool": "message_person", "input": {"person_id": 7, "message": "Lunch?"}, "mcp": False,
        "requested_by_person_id": 3, "summary": "Message someone", "headline": "Message someone",
    }
    monkeypatch.setattr(take_the_lead, "title", lambda tool, tool_input, mcp=False, private=False: (
        "message Dana Price" if private else "Message someone"
    ))
    for reader in (3, 5):
        assert card_details.top(payload, approver_id=5, viewer_id=reader)["title"] == "Message Dana Price"
    # Anyone else, and a build for no one, keep the card's own title.
    assert card_details.top(payload, approver_id=5, viewer_id=9)["title"] == "Message someone"
    assert card_details.top(payload, approver_id=5, viewer_id=None)["title"] == "Message someone"
    # A title something else gave the card is never reworded.
    own = {**payload, "headline": "Lunch with Dana?"}
    assert card_details.top(own, approver_id=5, viewer_id=3)["title"] == "Lunch with Dana?"
    several = {**payload, "steps": [payload["input"], payload["input"], payload["input"]]}
    assert card_details.top(several, approver_id=5, viewer_id=3)["title"] == (
        "Message Dana Price and 2 more like it"
    )


def test_the_yes_button_says_the_steps_own_verb() -> None:
    """Yes is the step's verb where it has a plain one, else Do it; a card
    of several steps says how many. No is always Skip."""
    assert card_details.yes_word("Email Leo Park") == "Send"
    assert card_details.yes_word("Text Dana Ruiz (4075550100)") == "Send"
    assert card_details.yes_word("Send a message to the sales team") == "Send"
    assert card_details.yes_word("Call Dana Ruiz") == "Call"
    assert card_details.yes_word("Open the pricing page on acme.example") == "Open it"
    assert card_details.yes_word("Rename 3 files in Drive") == "Do it"
    assert card_details.yes_word("Emails are paused") == "Do it"
    assert card_details.yes_word("") == "Do it"
    assert card_details.yes_word("Email Leo Park", steps=3) == "Send all 3"
    assert card_details.yes_word("Rename a file", steps=2) == "Do all 2"
    assert card_details.yes_word('Book "Q3 sync" for Dec 4, 2:00 PM.') == "Book it"
    assert card_details.yes_word("Book the Leo call", steps=3) == "Book all 3"
    assert card_details.yes_word("Open the pricing page", steps=2) == "Do all 2"
    assert (card_details.YES, card_details.NO) == ("Do it", "Skip")
    # The served step carries it, from its own title.
    shown = card_details.served({
        "held": True, "tool": "message_person", "mcp": False, "headline": "Message Sam Okafor",
        "summary": "Message Sam Okafor: “Running late”", "input": {"person_id": 1, "text": "Running late"},
    })
    assert shown["yes"] == "Send"


def test_a_line_that_is_only_a_connected_tools_name_says_do_it():
    """A connected app's tool nothing names plainly gets its own name as its
    line; "Post journal entry" is not a send, so its button says Do it."""
    from openexecutive.orchestrator import take_the_lead

    for tool, tool_input in (
        ("ledger__post_journal_entry", {}),
        ("ledger__post_journal_entry", {"body": "Q4 accrual"}),
        ("broker__open_position", {}),
        ("ops__forward_deploy", {"message": "go"}),
    ):
        line = take_the_lead.summarize(tool, tool_input, mcp=True)
        assert card_details.yes_word(line, tool=tool) == "Do it", line
        assert card_details.yes_word(line, steps=3, tool=tool) == "Do all 3", line
        assert card_details.served({"tool": tool, "input": tool_input, "headline": line})["yes"] == "Do it"
    # A tool named for a send is one.
    line = take_the_lead.summarize("mail__send_email", {"to": "a@b.co", "body": "Hi"}, mcp=True)
    assert card_details.yes_word(line, tool="mail__send_email") == "Send"
    # A step with a plain line keeps its verb.
    assert card_details.yes_word("Email Leo Park", tool="send_email") == "Send"
    assert card_details.yes_word("Call Dana Ruiz", tool="call_person") == "Call"


def test_a_card_of_several_texts_names_who_only_when_all_reach_one_person() -> None:
    same = {
        "tool": "send_text", "to_words": "Curt Floener", "summary": "Text Curt Floener",
        "input": {"conversation_id": "c1", "text": "One"},
        "steps": [{"conversation_id": "c1", "text": "One"}, {"conversation_id": "c1", "text": "Two"}],
    }
    to = [d["value"] for d in card_details.served(same)["details"] if d["field"].endswith("To")]
    assert to == ["Curt Floener", "Curt Floener"]
    # Texts to different people never all show the first one's name.
    apart = {**same, "steps": [{"conversation_id": "c1", "text": "One"}, {"conversation_id": "c2", "text": "Two"}]}
    to = [d["value"] for d in card_details.served(apart)["details"] if d["field"].endswith("To")]
    assert "Curt Floener" not in to
