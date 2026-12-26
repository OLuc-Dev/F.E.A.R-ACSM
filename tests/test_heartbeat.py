"""Heartbeat checklist: windows, quiet hours, budget, dedupe, resilience."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from fear.heartbeat import (
    BUDGET_SECONDS,
    HeartbeatCandidate,
    HeartbeatStore,
    claim_heartbeat,
    heartbeat_candidate,
    is_quiet_hours,
)
from fear.reminders import Reminder, ReminderStore

TZ = timezone(timedelta(hours=-3))
# Saturday, 26 December 2026, 10:04 local.
NOW = datetime(2026, 12, 26, 10, 4, tzinfo=TZ)


def reminder(label: str, due: datetime, rid: str = "r1") -> Reminder:
    return Reminder(id=rid, scope="u1", label=label, due_at=due.timestamp(), created_at=0)


def test_reminder_inside_window_earns_a_prewarning() -> None:
    candidate = heartbeat_candidate(NOW, [reminder("tirar a roupa", NOW + timedelta(minutes=12))])
    assert candidate is not None
    assert candidate.text == "Daqui a 12 minutos: tirar a roupa."
    assert candidate.key == "reminder:r1"


def test_unlabelled_timer_and_long_label() -> None:
    candidate = heartbeat_candidate(NOW, [reminder("", NOW + timedelta(minutes=10))])
    assert candidate is not None
    assert candidate.text == "Seu timer acaba em 10 minutos."

    long = heartbeat_candidate(NOW, [reminder("x" * 200, NOW + timedelta(minutes=10))])
    assert long is not None
    assert len(long.text) < 90
    assert long.text.endswith("….")


def test_outside_window_and_too_close_stay_silent() -> None:
    assert heartbeat_candidate(NOW, [reminder("longe", NOW + timedelta(minutes=16))]) is None
    # The due announcement itself is imminent; don't double-speak.
    assert heartbeat_candidate(NOW, [reminder("já", NOW + timedelta(minutes=1))]) is None
    assert heartbeat_candidate(NOW, []) is None


def test_commitment_inside_window_earns_a_prewarning() -> None:
    start = NOW + timedelta(minutes=25)
    candidate = heartbeat_candidate(NOW, [], [(start, "dentista")])
    assert candidate is not None
    assert candidate.text == "Compromisso em 25 minutos: dentista, às 10h29."

    far = heartbeat_candidate(NOW, [], [(NOW + timedelta(minutes=31), "dentista")])
    assert far is None


def test_soonest_wins_and_reminder_wins_ties() -> None:
    soon_commitment = heartbeat_candidate(
        NOW,
        [reminder("roupa", NOW + timedelta(minutes=14))],
        [(NOW + timedelta(minutes=20), "dentista")],
    )
    assert soon_commitment is not None
    assert "roupa" in soon_commitment.text

    tie = heartbeat_candidate(
        NOW,
        [reminder("roupa", NOW + timedelta(minutes=10))],
        [(NOW + timedelta(minutes=10), "dentista")],
    )
    assert tie is not None
    assert "roupa" in tie.text


def test_quiet_hours_silence_everything() -> None:
    for hour in (23, 0, 3, 6):
        night = NOW.replace(hour=hour)
        assert is_quiet_hours(night)
        assert heartbeat_candidate(night, [reminder("x", night + timedelta(minutes=10))]) is None
    for hour in (7, 12, 22):
        assert not is_quiet_hours(NOW.replace(hour=hour))


def test_claim_dedupes_and_enforces_the_budget() -> None:
    store = HeartbeatStore()
    first = HeartbeatCandidate(key="reminder:a", text="A.", due_at=0)
    second = HeartbeatCandidate(key="reminder:b", text="B.", due_at=0)
    other_user = HeartbeatCandidate(key="reminder:a", text="A.", due_at=0)

    assert store.claim("u1", first, now=1_000) == "A."
    # Same moment again: never twice, even after the budget.
    assert store.claim("u1", first, now=1_000 + BUDGET_SECONDS + 1) is None
    # A different moment inside the budget: held, but not consumed...
    assert store.claim("u1", second, now=1_000 + 60) is None
    # ...so it can still land once the budget frees up.
    assert store.claim("u1", second, now=1_000 + BUDGET_SECONDS) == "B."
    # Budgets and dedupe are per user.
    assert store.claim("u2", other_user, now=1_000 + 60) == "A."


def test_claim_heartbeat_end_to_end_with_a_broken_calendar() -> None:
    reminders = ReminderStore()
    reminders.add("u1", "tirar a roupa", (NOW + timedelta(minutes=12)).timestamp(), now=0)
    heartbeat = HeartbeatStore()

    class BrokenCalendar:
        async def upcoming_events(self, max_results: int = 3) -> list[tuple[datetime, str]]:
            raise RuntimeError("calendar down")

    text = asyncio.run(
        claim_heartbeat(reminders, heartbeat, "u1", calendar=BrokenCalendar(), now=NOW)
    )
    assert text == "Daqui a 12 minutos: tirar a roupa."
    # Second poll: already pre-warned, stays silent.
    again = asyncio.run(claim_heartbeat(reminders, heartbeat, "u1", now=NOW))
    assert again == ""


def test_claim_heartbeat_quiet_hours_and_nothing_due() -> None:
    reminders = ReminderStore()
    night = NOW.replace(hour=23, minute=30)
    reminders.add("u1", "tarde", (night + timedelta(minutes=10)).timestamp(), now=0)
    assert asyncio.run(claim_heartbeat(reminders, HeartbeatStore(), "u1", now=night)) == ""
    assert asyncio.run(claim_heartbeat(ReminderStore(), HeartbeatStore(), "u1", now=NOW)) == ""
