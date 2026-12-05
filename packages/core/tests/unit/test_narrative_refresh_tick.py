"""scheduler.runner._maybe_refresh_narrative: the scheduler's refresh of what Home reads (calendar, waiting mail, drafts)."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from openexecutive.scheduler import runner


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []

    async def _refresh() -> None:
        calls.append(1)
        return None

    from openexecutive.api.routes import today

    monkeypatch.setattr(today, "refresh_principal_reads", _refresh)
    monkeypatch.setattr(runner, "_last_narrative_refresh_at", None)
    monkeypatch.setattr(runner, "_narrative_task", None)
    monkeypatch.setattr(
        "openexecutive.memory.workspace_settings.get_user_timezone", lambda *a, **k: UTC
    )
    return calls


def _settings(monkeypatch: pytest.MonkeyPatch, minutes: int = 10) -> None:
    fake = SimpleNamespace(
        briefing_narrative_refresh_minutes=minutes,
        briefing_narrative_refresh_start_hour=6,
        briefing_narrative_refresh_end_hour=22,
    )
    monkeypatch.setattr("openexecutive.config.get_settings", lambda: fake)


async def test_refresh_is_throttled_and_daytime_only(
    started: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch)
    noon = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)

    assert runner._maybe_refresh_narrative(noon) is True
    await asyncio.sleep(0)
    assert runner._maybe_refresh_narrative(noon + timedelta(minutes=5)) is False
    assert runner._maybe_refresh_narrative(noon + timedelta(minutes=11)) is True
    await asyncio.sleep(0)
    assert len(started) == 2

    monkeypatch.setattr(runner, "_last_narrative_refresh_at", None)
    night = datetime(2026, 9, 28, 23, 30, tzinfo=UTC)
    assert runner._maybe_refresh_narrative(night) is False


async def test_refresh_off_when_minutes_is_zero(
    started: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, minutes=0)
    assert runner._maybe_refresh_narrative(datetime(2026, 9, 28, 12, tzinfo=UTC)) is False
    assert started == []


async def test_a_running_refresh_is_not_doubled(
    started: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings(monkeypatch, minutes=1)
    gate = asyncio.Event()

    async def _slow() -> None:
        await gate.wait()
        return None

    from openexecutive.api.routes import today

    monkeypatch.setattr(today, "refresh_principal_reads", _slow)
    noon = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)
    assert runner._maybe_refresh_narrative(noon) is True
    assert runner._maybe_refresh_narrative(noon + timedelta(minutes=5)) is False
    gate.set()
    task: Any = runner._narrative_task
    await task


def test_the_principal_opening_today_settles_drafts_at_most_every_two_minutes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scheduler's pass can be 30 minutes apart, or off: opening the
    page also settles the drafts (a draft sent from the mailbox stops being
    called unsent), throttled."""
    from fastapi import BackgroundTasks

    from openexecutive.api.routes import today

    monkeypatch.setattr(today, "_view_settled_at", None)
    t0 = datetime(2026, 9, 30, 15, 0, tzinfo=UTC)
    tasks = BackgroundTasks()

    assert today._maybe_settle_on_view(tasks, t0) is True
    assert today._maybe_settle_on_view(tasks, t0 + timedelta(seconds=90)) is False
    assert today._maybe_settle_on_view(tasks, t0 + timedelta(minutes=2)) is True
    assert [t.func for t in tasks.tasks] == [today.refresh_principal_reads] * 2


async def test_the_refresh_only_reads_and_never_writes_a_header_or_pings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Right now is gone: the tick refreshes what Home reads and nothing else,
    so no model call and no Right now chat message, whatever moved."""
    from types import SimpleNamespace

    from openexecutive.api.routes import today
    from openexecutive.briefing import live_signals, narrative, right_now_ping, waiting_on

    ran: list[str] = []

    async def _read(name: str) -> None:
        ran.append(name)

    async def _never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("Right now is no longer written or pinged")

    monkeypatch.setattr(live_signals, "refresh_calendar", lambda *a, **k: _read("calendar"))
    monkeypatch.setattr(live_signals, "settle_principal_drafts", lambda *a, **k: _read("drafts"))
    monkeypatch.setattr(waiting_on, "refresh", lambda *a, **k: _read("waiting"))
    monkeypatch.setattr(right_now_ping, "maybe_ping", _never)
    monkeypatch.setattr(narrative, "synthesize_briefing_narrative", _never)
    monkeypatch.setattr(
        "openexecutive.people.store.find_principal_person", lambda *a, **k: SimpleNamespace(id=1)
    )
    assert await today.refresh_principal_reads() is None
    assert sorted(ran) == ["calendar", "drafts", "waiting"]


async def test_the_refresh_reads_nothing_without_a_principal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A workspace with no principal yet reads no calendar, mail or drafts."""
    from openexecutive.api.routes import today
    from openexecutive.briefing import live_signals, waiting_on

    ran: list[str] = []

    async def _read(name: str) -> None:
        ran.append(name)

    monkeypatch.setattr(live_signals, "refresh_calendar", lambda *a, **k: _read("calendar"))
    monkeypatch.setattr(live_signals, "settle_principal_drafts", lambda *a, **k: _read("drafts"))
    monkeypatch.setattr(waiting_on, "refresh", lambda *a, **k: _read("waiting"))
    monkeypatch.setattr("openexecutive.people.store.find_principal_person", lambda *a, **k: None)
    assert await today.refresh_principal_reads() is None
    assert ran == []
