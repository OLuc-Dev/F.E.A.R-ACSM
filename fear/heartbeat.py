"""Heartbeat: a quiet periodic checklist for speaking first — rarely.

Inspired by the heartbeat/check-in idea in local-assistant projects (e.g.
aceFelix/jarvis, Apache-2.0; enthali/jarvis, MIT); written from scratch for
F.E.A.R. The panel polls ``POST /heartbeat/claim`` while open; each poll runs
a short deterministic checklist over data the system already has:

- a reminder/timer about to come due (pre-warning, so it never surprises);
- the owner's next calendar commitment starting soon.

Everything else stays silent. No model call, no new service, nothing paid.
The policy is deliberately stingy, because a presence that talks too much
stops being a presence:

- quiet hours (23h–7h local) — due reminders still announce themselves,
  the heartbeat never does;
- at most one heartbeat announcement per ``BUDGET_SECONDS`` per user;
- each reminder/commitment is pre-warned once, ever (persisted), so two
  open windows — or a restart — never repeat it;
- nothing is said in the last ``MIN_LEAD_SECONDS`` before the moment
  itself: the due announcement is already on its way.
"""

from __future__ import annotations

import math
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from fear.reminders import Reminder, ReminderStore

# Checklist windows: how far ahead each signal earns a pre-warning.
REMINDER_LEAD_SECONDS = 15 * 60
COMMITMENT_LEAD_SECONDS = 30 * 60
# Closer than this, the real announcement is imminent — don't double-speak.
MIN_LEAD_SECONDS = 2 * 60
# Interruption budget: one heartbeat announcement per user per this long.
BUDGET_SECONDS = 45 * 60
# Quiet hours, local time: [QUIET_FROM, 24) and [0, QUIET_UNTIL).
QUIET_FROM = 23
QUIET_UNTIL = 7
# Spoken text stays short: long labels/titles are cut, not read in full.
_MAX_LABEL = 60


@dataclass(frozen=True, slots=True)
class HeartbeatCandidate:
    """One checklist hit, ready to claim: stable key, spoken text, when."""

    key: str
    text: str
    due_at: float


def _short(text: str, limit: int = _MAX_LABEL) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _minutes_until(due_at: float, now: datetime) -> int:
    return max(1, math.ceil((due_at - now.timestamp()) / 60))


def _clock(moment: datetime) -> str:
    """ "15h30", or "15h" on the hour — how the time is said out loud."""
    if moment.minute == 0:
        return f"{moment.hour}h"
    return f"{moment.hour}h{moment.minute:02d}"


def is_quiet_hours(now: datetime) -> bool:
    """Whether the heartbeat must stay silent at ``now`` (local time)."""
    return now.hour >= QUIET_FROM or now.hour < QUIET_UNTIL


def heartbeat_candidate(
    now: datetime,
    reminders: list[Reminder],
    commitments: list[tuple[datetime, str]] | tuple[tuple[datetime, str], ...] = (),
) -> HeartbeatCandidate | None:
    """The single checklist hit worth saying now, or None for silence.

    Soonest moment wins; a reminder beats a commitment at the same time
    (it was set by voice, for this machine, minutes ago).
    """
    if is_quiet_hours(now):
        return None
    moment = now.timestamp()
    candidates: list[HeartbeatCandidate] = []

    for reminder in reminders:
        lead = reminder.due_at - moment
        if MIN_LEAD_SECONDS < lead <= REMINDER_LEAD_SECONDS:
            minutes = _minutes_until(reminder.due_at, now)
            label = _short(reminder.label)
            text = (
                f"Daqui a {minutes} minutos: {label}."
                if label
                else f"Seu timer acaba em {minutes} minutos."
            )
            candidates.append(
                HeartbeatCandidate(key=f"reminder:{reminder.id}", text=text, due_at=reminder.due_at)
            )

    for start, title in commitments:
        if start.tzinfo is None:
            start = start.replace(tzinfo=now.tzinfo)
        lead = start.timestamp() - moment
        if MIN_LEAD_SECONDS < lead <= COMMITMENT_LEAD_SECONDS:
            minutes = _minutes_until(start.timestamp(), now)
            local = start.astimezone(now.tzinfo)
            candidates.append(
                HeartbeatCandidate(
                    key=f"commitment:{start.isoformat()}:{_short(title)}",
                    text=(
                        f"Compromisso em {minutes} minutos: "
                        f"{_short(title) or 'sem título'}, às {_clock(local)}."
                    ),
                    due_at=start.timestamp(),
                )
            )

    if not candidates:
        return None
    # Soonest first; reminders (key prefix) win ties over commitments.
    return min(candidates, key=lambda item: (item.due_at, not item.key.startswith("reminder:")))


class HeartbeatStore:
    """Which pre-warnings already went out, and when the budget was spent.

    Lives in the reminders database file (its own table), scoped per user,
    so a restart or a second window never repeats an announcement.
    """

    def __init__(self, path: str = ":memory:") -> None:
        self._lock = threading.Lock()
        if path != ":memory:":
            Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS heartbeat_announcements (
                    scope TEXT NOT NULL DEFAULT '',
                    key TEXT NOT NULL,
                    announced_at REAL NOT NULL,
                    PRIMARY KEY (scope, key)
                )
                """
            )
            self._conn.commit()

    def claim(
        self, scope: str, candidate: HeartbeatCandidate, *, now: float | None = None
    ) -> str | None:
        """The text to say, if the budget and dedupe allow it; else None.

        A budget-blocked candidate is *not* recorded: if the budget frees
        up while it is still inside its window, a later poll may say it.
        """
        moment = time.time() if now is None else now
        with self._lock:
            seen = self._conn.execute(
                "SELECT 1 FROM heartbeat_announcements WHERE scope = ? AND key = ?",
                (scope, candidate.key),
            ).fetchone()
            if seen:
                return None
            last = self._conn.execute(
                "SELECT MAX(announced_at) AS at FROM heartbeat_announcements WHERE scope = ?",
                (scope,),
            ).fetchone()
            if last["at"] is not None and moment - last["at"] < BUDGET_SECONDS:
                return None
            self._conn.execute(
                "INSERT INTO heartbeat_announcements (scope, key, announced_at) VALUES (?, ?, ?)",
                (scope, candidate.key, moment),
            )
            # Old keys are useless once their moment has long passed.
            self._conn.execute(
                "DELETE FROM heartbeat_announcements WHERE announced_at < ?",
                (moment - 7 * 24 * 3600,),
            )
            self._conn.commit()
        return candidate.text


async def claim_heartbeat(
    reminders: ReminderStore,
    heartbeat: HeartbeatStore,
    scope: str,
    *,
    calendar: Any | None = None,
    now: datetime | None = None,
) -> str:
    """Run the checklist once: the announcement to speak now, or "".

    A broken calendar never takes the heartbeat down: any failure there
    just leaves commitments out of this poll.
    """
    moment = now or datetime.now().astimezone()
    if is_quiet_hours(moment):
        return ""
    pending = reminders.pending(scope, now=moment.timestamp())
    commitments: list[tuple[datetime, str]] = []
    if calendar is not None:
        try:
            commitments = await calendar.upcoming_events(3)
        except Exception:
            commitments = []
    candidate = heartbeat_candidate(moment, pending, commitments)
    if candidate is None:
        return ""
    return heartbeat.claim(scope, candidate, now=moment.timestamp()) or ""
