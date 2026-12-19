"""Timers and reminders by voice — the Jarvis staple, deterministic on purpose.

Like music and calendar, this routes by clear intent patterns instead of
generic tool-calling: "me lembra em 20 minutos de tirar a roupa", "timer de
10 minutos pro ovo", "me avisa às 15h30", "quais lembretes eu tenho?",
"cancela o timer". Anything less explicit falls through to conversation, so
ordinary chat that merely mentions remembering is never hijacked.

Reminders persist in their own SQLite file, scoped per user, and survive a
restart. The panel polls ``claim_due`` and speaks what came due; claiming
marks delivery atomically, so two open windows never announce the same
reminder twice, and one that comes due while the window is closed is
announced at the next opening instead of being lost.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

# A timer shorter than this is a typo; longer than this is a calendar's job.
MIN_SECONDS = 5
MAX_SECONDS = 30 * 24 * 3600

_NUMBER_WORDS = {
    "um": 1,
    "uma": 1,
    "dois": 2,
    "duas": 2,
    "tres": 3,
    "quatro": 4,
    "cinco": 5,
    "seis": 6,
    "sete": 7,
    "oito": 8,
    "nove": 9,
    "dez": 10,
    "onze": 11,
    "doze": 12,
    "treze": 13,
    "catorze": 14,
    "quatorze": 14,
    "quinze": 15,
    "vinte": 20,
    "trinta": 30,
    "quarenta": 40,
    "cinquenta": 50,
    "sessenta": 60,
    "noventa": 90,
}
_UNIT_SECONDS = {
    "segundo": 1,
    "segundos": 1,
    "minuto": 60,
    "minutos": 60,
    "min": 60,
    "hora": 3600,
    "horas": 3600,
    "dia": 86400,
    "dias": 86400,
}
_NUM = r"(?:\d+(?:[.,]\d+)?|" + "|".join(_NUMBER_WORDS) + r")"
_UNIT = r"(?:segundos?|minutos?|min|horas?|dias?)"
_DURATION_PAIR = re.compile(rf"\b({_NUM})\s*({_UNIT})\b")
_HALF_HOUR = re.compile(r"\bmeia\s+hora\b")
_AND_A_HALF = re.compile(rf"\b({_NUM})\s+horas?\s+e\s+meia\b")

# Clear-intent gates. "me lembra"/"me avisa" must be an instruction, and a
# bare "lembrete/timer/alarme" must come with a duration or clock time.
_ASK = re.compile(r"\b(?:me\s+)?(?:lembra|avisa|acorda)\b")
_NOUN = re.compile(r"\b(?:lembrete|timer|alarme|cronometro)\b")
_LIST = re.compile(
    r"\b(?:quais|lista|mostra|tenho|algum|alguns)\b[^.?!]*\b(?:lembretes?|timers?|alarmes?)\b"
    r"|\b(?:lembretes?|timers?|alarmes?)\s+(?:ativos?|pendentes?)\b"
)
_CANCEL = re.compile(
    r"\b(?:cancela|cancelar|apaga|apagar|remove|remover|desliga|para)\b[^.?!]*"
    r"\b(lembretes?|timers?|alarmes?)\b\s*(?:de|do|da|para|pra)?\s*(.*?)\s*[.?!]*$"
)
_CLOCK = re.compile(
    r"\b(?:as|para\s+as|pras?)\s*(\d{1,2})(?:\s*h\s*(\d{2})?|[:h](\d{2}))?"
    r"\s*(da\s+manha|da\s+tarde|da\s+noite|de\s+madrugada)?\b"
)


def _fold(text: str) -> str:
    """Lowercase without accents, so "às"/"três" match the patterns above."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _number(token: str) -> float:
    if token in _NUMBER_WORDS:
        return float(_NUMBER_WORDS[token])
    return float(token.replace(",", "."))


def parse_duration_seconds(folded: str) -> float | None:
    """Total seconds from every "<n> <unit>" pair ("1 hora e 30 minutos")."""
    total = 0.0
    rest = folded
    half = _AND_A_HALF.search(rest)
    if half:
        total += _number(half.group(1)) * 3600 + 1800
        rest = rest[: half.start()] + " " + rest[half.end() :]
    elif _HALF_HOUR.search(rest):
        total += 1800
        rest = _HALF_HOUR.sub(" ", rest)
    for amount, unit in _DURATION_PAIR.findall(rest):
        total += _number(amount) * _UNIT_SECONDS[unit]
    return total or None


def _clock_due(folded: str, now: datetime) -> datetime | None:
    match = _CLOCK.search(folded)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or match.group(3) or 0)
    period = match.group(4) or ""
    if hour > 23 or minute > 59:
        return None
    if period in ("da tarde", "da noite") and hour < 12:
        hour += 12
    elif period == "da manha" and hour == 12:
        hour = 0
    due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if due <= now:
        due += timedelta(days=1)
    return due


def _label(original: str, folded: str) -> str:
    """What to remind about: the text after "de/para", minus the time part."""
    text = original.strip().strip(".?!")
    # "me lembra de tirar a roupa em 20 minutos" / "... em 20 min de ..."
    match = re.search(r"\b(?:de|para|pra)\s+(.+)$", text, re.IGNORECASE)
    label = match.group(1) if match else ""
    # Cut a trailing duration/clock phrase off the label.
    label = re.split(
        r"\s+(?:em|daqui\s+a|as|às)\s+(?=\d|meia\b|" + "|".join(_NUMBER_WORDS) + r"\b)",
        label,
        flags=re.IGNORECASE,
    )[0]
    label = label.strip(" .?!")
    # A label that is only a duration ("timer de 10 minutos") is no label.
    if (
        label
        and parse_duration_seconds(_fold(label))
        and not re.search(
            r"[a-z]{3,}",
            _fold(label)
            .replace("minutos", "")
            .replace("minuto", "")
            .replace("horas", "")
            .replace("hora", "")
            .replace("segundos", "")
            .replace("segundo", "")
            .replace("dias", "")
            .replace("dia", ""),
        )
    ):
        return ""
    if _fold(label) in ("", "timer", "lembrete", "alarme"):
        return ""
    return label[:200]


def _humanize(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds} segundo" + ("s" if seconds != 1 else "")
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        text = f"{minutes} minuto" + ("s" if minutes != 1 else "")
        return text + (f" e {secs} segundos" if secs else "")
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        text = f"{hours} hora" + ("s" if hours != 1 else "")
        return text + (f" e {minutes} minutos" if minutes else "")
    days, hours = divmod(hours, 24)
    text = f"{days} dia" + ("s" if days != 1 else "")
    return text + (f" e {hours} horas" if hours else "")


@dataclass(slots=True)
class Reminder:
    id: str
    scope: str
    label: str
    due_at: float
    created_at: float

    @property
    def announcement(self) -> str:
        if self.label:
            return f"Lembrete: {self.label}."
        return "O timer acabou."


class ReminderStore:
    """SQLite-backed reminders, one lock like the user store."""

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
                CREATE TABLE IF NOT EXISTS reminders (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL DEFAULT '',
                    label TEXT NOT NULL DEFAULT '',
                    due_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    delivered_at REAL,
                    cancelled INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            self._conn.commit()

    def add(self, scope: str, label: str, due_at: float, *, now: float | None = None) -> Reminder:
        reminder = Reminder(
            id=uuid.uuid4().hex,
            scope=scope,
            label=label,
            due_at=due_at,
            created_at=time.time() if now is None else now,
        )
        with self._lock:
            self._conn.execute(
                "INSERT INTO reminders (id, scope, label, due_at, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (reminder.id, scope, label, due_at, reminder.created_at),
            )
            self._conn.commit()
        return reminder

    def pending(self, scope: str, *, now: float | None = None) -> list[Reminder]:
        moment = time.time() if now is None else now
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reminders WHERE scope = ? AND cancelled = 0"
                " AND delivered_at IS NULL AND due_at > ? ORDER BY due_at",
                (scope, moment),
            ).fetchall()
        return [self._row(row) for row in rows]

    def claim_due(self, scope: str, *, now: float | None = None) -> list[Reminder]:
        """Due reminders, marked delivered in the same breath (announce once)."""
        moment = time.time() if now is None else now
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reminders WHERE scope = ? AND cancelled = 0"
                " AND delivered_at IS NULL AND due_at <= ? ORDER BY due_at",
                (scope, moment),
            ).fetchall()
            if rows:
                self._conn.executemany(
                    "UPDATE reminders SET delivered_at = ? WHERE id = ?",
                    [(moment, row["id"]) for row in rows],
                )
                self._conn.commit()
        return [self._row(row) for row in rows]

    def cancel(self, scope: str, needle: str = "") -> list[Reminder]:
        """Cancel pending reminders whose label contains ``needle`` (all if empty)."""
        folded = _fold(needle).strip()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reminders WHERE scope = ? AND cancelled = 0"
                " AND delivered_at IS NULL ORDER BY due_at",
                (scope,),
            ).fetchall()
            chosen = [row for row in rows if not folded or folded in _fold(row["label"])]
            if chosen:
                self._conn.executemany(
                    "UPDATE reminders SET cancelled = 1 WHERE id = ?",
                    [(row["id"],) for row in chosen],
                )
                self._conn.commit()
        return [self._row(row) for row in chosen]

    @staticmethod
    def _row(row: sqlite3.Row) -> Reminder:
        return Reminder(
            id=row["id"],
            scope=row["scope"],
            label=row["label"],
            due_at=row["due_at"],
            created_at=row["created_at"],
        )


class ReminderService:
    """Intent handling: text in, spoken reply out, or None for conversation."""

    def __init__(self, store: ReminderStore) -> None:
        self.store = store

    def handle(self, text: str, scope: str, *, now: datetime | None = None) -> str | None:
        folded = _fold(text)
        moment = now or datetime.now().astimezone()

        cancel = _CANCEL.search(folded)
        if cancel and (_NOUN.search(folded) or "lembrete" in folded):
            needle = cancel.group(2).strip()
            if needle.startswith(("o ", "a ", "os ", "as ")):
                needle = needle.split(" ", 1)[1]
            cancelled = self.store.cancel(scope, "" if needle in ("", "todos", "tudo") else needle)
            if not cancelled:
                return "Não tinha nenhum lembrete pendente pra cancelar."
            if len(cancelled) == 1:
                label = cancelled[0].label
                return f"Cancelado{': ' + label if label else ' o timer'}."
            return f"Cancelei {len(cancelled)} lembretes."

        if _LIST.search(folded):
            pending = self.store.pending(scope, now=moment.timestamp())
            if not pending:
                return "Nenhum lembrete ativo."
            parts = []
            for item in pending:
                when = _humanize(item.due_at - moment.timestamp())
                parts.append(f"{item.label or 'timer'} em {when}")
            return "Você tem: " + "; ".join(parts) + "."

        if not (_ASK.search(folded) or _NOUN.search(folded)):
            return None
        seconds = parse_duration_seconds(folded)
        clock = None if seconds else _clock_due(folded, moment)
        if seconds is None and clock is None:
            # "me lembra de comprar leite" has no when — let conversation ask.
            return None
        if seconds is not None and not (MIN_SECONDS <= seconds <= MAX_SECONDS):
            return (
                "Esse tempo não rola pra um timer. "
                f"Consigo de {_humanize(MIN_SECONDS)} até {_humanize(MAX_SECONDS)}."
            )
        due = moment + timedelta(seconds=seconds) if seconds else clock
        assert due is not None
        label = _label(text, folded)
        self.store.add(scope, label, due.timestamp(), now=moment.timestamp())
        if seconds:
            when = f"em {_humanize(seconds)}"
        else:
            when = f"às {due.strftime('%Hh%M')}"
        if label:
            return f"Fechado. Te lembro {when}: {label}."
        return f"Timer ligado: {_humanize(seconds) if seconds else when}."
