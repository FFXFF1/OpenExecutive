"""The picture each "What I did" step shows (orchestrator/step_icons.py)."""
from __future__ import annotations

from openexecutive.orchestrator import step_icons
from openexecutive.orchestrator.activity_labels import summarize_activity


def test_every_mapped_tool_has_a_known_icon() -> None:
    assert set(step_icons._BY_TOOL.values()) <= step_icons.ICONS


def test_unknown_tools_fall_back() -> None:
    assert step_icons.icon_for("") == ""
    assert step_icons.icon_for("", "work") == "think"
    assert step_icons.icon_for("some_extension_tool") == "app"
    assert step_icons.icon_for("ms365__list_calendar_events") == "calendar"
    assert step_icons.icon_for("oe__browser_look") == "page"


def test_site_of_keeps_only_public_names() -> None:
    assert step_icons.site_of("https://www.PapaJohns.com/order/specialty") == "papajohns.com"
    assert step_icons.site_of("http://shop.example.co.uk:8080/x") == "shop.example.co.uk"
    for bad in ("ftp://example.com", "https://127.0.0.1/", "http://localhost:3000", "/knowledge", "", None,
                "https://[::1]/", "javascript:alert(1)"):
        assert step_icons.site_of(bad) == ""


def test_valid_site_never_takes_an_ip_in_any_spelling() -> None:
    assert step_icons.valid_site("papajohns.com") and step_icons.valid_site("123.example.com")
    for bad in ("10.0.0.1", "0x7f.0x1", "127.1", "1.2.3.0x4", "localhost", "a.b-", "example.com\n"):
        assert not step_icons.valid_site(bad)


def test_the_activity_never_carries_the_asked_for_address() -> None:
    evt = summarize_activity([{"id": "1", "name": "browser_open_tab", "input": {"url": "https://www.papajohns.com/"}}])
    assert evt is not None and "site" not in evt
    assert step_icons.opens_page("oe__browser_navigate") and not step_icons.opens_page("browser_look")


def test_a_known_apps_call_carries_its_site() -> None:
    assert step_icons.app_site("stripe__list_customers") == "stripe.com"
    assert step_icons.app_site("oe__hubspot__update_deal") == "hubspot.com"
    # A server someone named themselves, and a built-in tool, carry none.
    assert step_icons.app_site("acme_crm__list_deals") == ""
    assert step_icons.app_site("my_calendar") == ""
    evt = summarize_activity([
        {"id": "1", "name": "call_tool", "input": {"name": "sentry__search_issues", "arguments": {}}},
    ])
    assert evt is not None and evt["site"] == "sentry.io"
    assert evt["label"].endswith("· Sentry…")


def test_google_and_microsoft_tools_carry_the_product_they_reach() -> None:
    assert step_icons.app_site("google_workspace__search_gmail_messages") == "mail.google.com"
    assert step_icons.app_site("google_workspace__list_calendar_events") == "calendar.google.com"
    assert step_icons.app_site("google_workspace__read_sheet_values") == "sheets.google.com"
    assert step_icons.app_site("google_workspace__search_drive_files") == "drive.google.com"
    assert step_icons.app_site("google_workspace__whatever") == "google.com"
    assert step_icons.app_site("microsoft_365__list-mail-messages") == "outlook.office.com"
    assert step_icons.app_site("microsoft_365__list_calendar_events") == "outlook.office.com"
    assert step_icons.app_site("microsoft_365__send-chat-message") == "teams.microsoft.com"
    assert step_icons.app_site("microsoft_365__create-reply-draft") == "outlook.office.com"
    assert step_icons.app_site("google_workspace__query_freebusy") == "calendar.google.com"
    assert step_icons.app_site("microsoft_365__list_drives") == "microsoft.com"
    assert step_icons.app_site("slack__post_message") == "slack.com"


def test_mail_and_calendar_sites_by_provider() -> None:
    assert step_icons.mail_site("google") == "mail.google.com"
    assert step_icons.mail_site("microsoft") == "outlook.office.com"
    assert step_icons.calendar_site("google") == "calendar.google.com"
    assert step_icons.calendar_site("microsoft") == "outlook.office.com"
    assert step_icons.mail_site("") == step_icons.calendar_site("other") == ""
