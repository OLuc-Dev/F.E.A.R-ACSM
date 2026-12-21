"""Startup briefing: a short spoken summary of the day, on open or on request.

Inspired by the "morning digest" idea in local-assistant projects (e.g.
OpenJarvis, Apache-2.0); written from scratch for F.E.A.R. Like reminders and
calendar, the voice route is deterministic clear-intent patterns, so ordinary
chat that merely mentions a summary is never hijacked. Everything here is
composed from data the system already has — today's reminders and, when the
owner's Google Calendar is connected, the next commitment. No model call, no
new service, nothing paid.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from fear.reminders import Reminder, ReminderStore

# Clear-intent gates, matched on accent-folded text. A bare "resumo" is not
# enough ("faz um resumo disso" stays conversation); the ask has to be about
# the day itself.
_REQUEST = re.compile(
    r"\bbriefing\b"
    r"|\bresumo\s+(?:do\s+(?:meu\s+)?dia|de\s+hoje)\b"
    r"|\bo\s+que\s+(?:eu\s+)?tenho\s+(?:(?:pra|para)\s+fazer\s+|(?:pra|para)\s+)?hoje\b"
    r"|\bo\s+que\s+(?:tem|vem)\s+(?:pra|para)\s+hoje\b"
    r"|\bcomo\s+(?:ta|esta|vai\s+ser)\s+(?:o\s+)?meu\s+dia\b"
    r"|\b(?:me\s+)?(?:da|passa|mostra|fala|conta)\b[^.?!]*\bmeu\s+dia(?:\s+hoje)?\b"
)

_WEEKDAYS = (
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
)
_MONTHS = (
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
)

# Spoken text stays short: long labels/titles are cut, not read in full.
_MAX_LABEL = 60
_MAX_COMMITMENT = 120


def _fold(text: str) -> str:
    """Lowercase without accents, so "tá"/"dá" match the patterns above."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def is_briefing_request(text: str) -> bool:
    """Whether ``text`` clearly asks for the day briefing (not just a summary)."""
    return bool(_REQUEST.search(_fold(text)))


def name_from_email(email: str) -> str:
    """The name to greet by, mirroring the frontend's ``greetingName``.

    The longest word of at least three letters in the local part
    ("lucas.silva7@…" → "Lucas"), or "" when there is none.
    """
    local = email.split("@")[0] if email else ""
    words = [part for part in re.split(r"[._\-+\d]+", local) if len(part) >= 3]
    if not words:
        return ""
    name = max(words, key=len)
    return name[0].upper() + name[1:].lower()


def _clock(moment: datetime) -> str:
    """ "10h04", or "10h" on the hour — how the time is said out loud."""
    if moment.minute == 0:
        return f"{moment.hour}h"
    return f"{moment.hour}h{moment.minute:02d}"


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _reminder_phrase(reminder: Reminder, tz: Any) -> str:
    due = datetime.fromtimestamp(reminder.due_at, tz=tz)
    label = _short(reminder.label, _MAX_LABEL) if reminder.label.strip() else "timer"
    return f"{label} às {_clock(due)}"


def _reminders_sentence(now: datetime, reminders: Iterable[Reminder]) -> str:
    upcoming = sorted(
        (item for item in reminders if item.due_at > now.timestamp()),
        key=lambda item: item.due_at,
    )
    today = [
        item
        for item in upcoming
        if datetime.fromtimestamp(item.due_at, tz=now.tzinfo).date() == now.date()
    ]
    if today:
        listed = [_reminder_phrase(item, now.tzinfo) for item in today[:2]]
        extra = len(today) - len(listed)
        if extra:
            listed.append(f"mais {extra}")
        noun = "lembrete" if len(today) == 1 else "lembretes"
        return f"Você tem {len(today)} {noun} hoje: {' e '.join(listed)}."
    if upcoming:
        nxt = upcoming[0]
        due = datetime.fromtimestamp(nxt.due_at, tz=now.tzinfo)
        if due.date() == now.date() + timedelta(days=1):
            when = "amanhã"
        else:
            when = _WEEKDAYS[due.weekday()]
        label = _short(nxt.label, _MAX_LABEL) if nxt.label.strip() else "timer"
        return f"Nenhum lembrete pra hoje. O próximo é {when} às {_clock(due)}: {label}."
    return "Nenhum lembrete pra hoje."


def _calendar_sentence(calendar_summary: str) -> str:
    if not calendar_summary.strip():
        return ""
    if "agenda está limpa" in calendar_summary:
        return "Sua agenda está limpa."
    for line in calendar_summary.splitlines():
        line = line.strip()
        if line.startswith("•"):
            commitment = _short(line.lstrip("•").strip(), _MAX_COMMITMENT)
            if commitment:
                return f"Próximo compromisso: {commitment.rstrip('.')}."
    return ""


def compose_briefing(
    now: datetime,
    name: str = "",
    reminders: Iterable[Reminder] = (),
    calendar_summary: str = "",
) -> str:
    """The briefing text: greeting, date/time, today's reminders, next event."""
    if 5 <= now.hour < 12:
        greeting = "Bom dia"
    elif 12 <= now.hour < 18:
        greeting = "Boa tarde"
    else:
        greeting = "Boa noite"
    if name.strip():
        greeting = f"{greeting}, {name.strip()}"
    weekday = _WEEKDAYS[now.weekday()]
    weekday = weekday[0].upper() + weekday[1:]
    parts = [
        f"{greeting}.",
        f"{weekday}, {now.day} de {_MONTHS[now.month - 1]}, {_clock(now)}.",
        _reminders_sentence(now, reminders),
    ]
    calendar = _calendar_sentence(calendar_summary)
    if calendar:
        parts.append(calendar)
    return " ".join(parts)


async def build_briefing(
    store: ReminderStore,
    scope: str,
    *,
    calendar: Any | None = None,
    name: str = "",
    now: datetime | None = None,
) -> str:
    """Compose the briefing from the reminder store and (optionally) calendar.

    A broken calendar never takes the briefing down: any failure there just
    leaves the agenda sentence out.
    """
    moment = now or datetime.now().astimezone()
    pending = store.pending(scope, now=moment.timestamp())
    calendar_summary = ""
    if calendar is not None:
        try:
            calendar_summary = await calendar.upcoming(3)
        except Exception:
            calendar_summary = ""
    return compose_briefing(moment, name=name, reminders=pending, calendar_summary=calendar_summary)
