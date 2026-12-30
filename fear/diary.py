"""Automatic Obsidian diary: one note per day, from what F.E.A.R. heard.

Inspired by the journal-folder + minimal-frontmatter pattern in local
Obsidian setups (e.g. OneMore07/NoteFlowOS, MIT); written from scratch.
Deterministic and local: no model call, nothing paid, nothing invented —
the note lists, in time order, the things the owner actually told F.E.A.R.
that day (conversation, voice, reminders set), grouped by kind.

The note lives at ``<vault>/Diário F.E.A.R./YYYY-MM-DD.md``. Only the block
between the ``fear:diary`` markers belongs to F.E.A.R.: anything the owner
writes outside it is preserved verbatim on every update, and the file is
only rewritten when the block actually changes (so the nightly auto-write
can run on every heartbeat poll without churning the vault). The
frontmatter flag ``fear_diary: true`` tells the Obsidian watcher to skip
the note, so the diary never feeds back into memory as new "notes".

Ask for it any time ("escreve o diário de hoje"); with the panel open it
also writes itself from ``AUTO_FROM_HOUR`` on. ``FEAR_DIARY=false`` turns
both off. Writing into the vault is a machine action: owner only, like the
routines and the instant commands.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from pathlib import Path

from fear.instant_commands import normalize_utterance
from fear.memory.personal_memory import PersonalMemory, PersonalMemoryResult

DIARY_FOLDER = "Diário F.E.A.R."
AUTO_FROM_HOUR = 21
_START = "<!-- fear:diary:start -->"
_END = "<!-- fear:diary:end -->"
_BLOCK = re.compile(re.escape(_START) + r".*?" + re.escape(_END), re.DOTALL)

# Sources that are the owner telling F.E.A.R. something worth a diary line.
# Everything else (its own replies, indexed Obsidian paragraphs, instant
# commands, routine switches, briefing/diary requests) stays out.
_CONVERSATION_SOURCES = frozenset({"conversation", "voice", "manual"})
_REMINDER_SOURCES = frozenset({"reminder"})
_OTHER_SOURCES = frozenset({"music", "calendar"})

_WEEKDAYS = (
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
)

_COMMAND = re.compile(
    r"(?:escreve|escrever|atualiza|atualizar|gera|gerar|faz|fazer|monta|montar|salva|salvar)"
    r"(?: ai)? (?:o |meu )?diario(?: de hoje| do dia)?(?: no obsidian)?"
    r"|diario de hoje"
)


def is_diary_command(text: str) -> bool:
    """Whether ``text`` is exactly a diary request (anchored, like routines)."""
    return _COMMAND.fullmatch(normalize_utterance(text)) is not None


def diary_path(vault: str | Path, day: datetime) -> Path:
    return Path(vault).expanduser() / DIARY_FOLDER / f"{day:%Y-%m-%d}.md"


def _line(item: PersonalMemoryResult, zone: tzinfo | None) -> str:
    moment = datetime.fromtimestamp(item.timestamp, tz=zone)
    text = " ".join(item.text.split())
    return f"- **{moment:%H:%M}** — {text}"


def build_diary_block(items: list[PersonalMemoryResult], day: datetime) -> str:
    """The managed block for ``day``: what was said, in time order."""
    ordered = sorted(items, key=lambda item: item.timestamp)
    conversation = [i for i in ordered if i.source in _CONVERSATION_SOURCES]
    reminders = [i for i in ordered if i.source in _REMINDER_SOURCES]
    other = [i for i in ordered if i.source in _OTHER_SOURCES]
    lines = [_START, "## O que você me contou hoje", ""]
    if conversation:
        lines.extend(_line(item, day.tzinfo) for item in conversation)
    else:
        lines.append("Nada registrado nas conversas de hoje.")
    if reminders:
        lines.extend(["", "## Lembretes que você pediu", ""])
        lines.extend(_line(item, day.tzinfo) for item in reminders)
    if other:
        lines.extend(["", "## Também rolou", ""])
        lines.extend(_line(item, day.tzinfo) for item in other)
    lines.extend(["", _END])
    return "\n".join(lines)


def render_diary_note(items: list[PersonalMemoryResult], day: datetime) -> str:
    """A brand-new diary note: minimal frontmatter, heading, managed block."""
    title = f"{day:%d/%m/%Y} — {_WEEKDAYS[day.weekday()]}"
    return (
        "---\n"
        "fear_diary: true\n"
        f"date: {day:%Y-%m-%d}\n"
        "tags: [diario, fear]\n"
        "---\n\n"
        f"# Diário — {title}\n\n"
        f"{build_diary_block(items, day)}\n"
    )


@dataclass(frozen=True, slots=True)
class DiaryResult:
    path: Path
    entries: int
    changed: bool  # False when the note already said exactly this


class DiaryService:
    """Writes the owner's diary note from the day's memories."""

    def __init__(self, memory: PersonalMemory, vault: str | Path = "") -> None:
        self._memory = memory
        self._vault = str(vault or "")

    def vault_path(self) -> str:
        """The configured vault: explicit, else the env the watcher uses."""
        return self._vault or os.getenv("OBSIDIAN_VAULT_PATH", "").strip()

    def write_today(
        self, user_id: str, *, now: datetime | None = None, vault: str | Path = ""
    ) -> DiaryResult | None:
        """Create/update today's note; None when no vault is configured.

        Only the managed block is replaced — the owner's own writing in
        the note survives — and an unchanged block leaves the file alone.
        """
        target_vault = str(vault or self.vault_path())
        if not target_vault:
            return None
        moment = now or datetime.now().astimezone()
        start = moment.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        items = self._memory.memories_between(user_id, start.timestamp(), end.timestamp())
        entries = sum(
            1
            for item in items
            if item.source in _CONVERSATION_SOURCES | _REMINDER_SOURCES | _OTHER_SOURCES
        )
        path = diary_path(target_vault, moment)
        block = build_diary_block(items, moment)
        if path.exists():
            current = path.read_text(encoding="utf-8", errors="ignore")
            if _BLOCK.search(current):
                updated = _BLOCK.sub(lambda _m: block, current, count=1)
            else:
                updated = current.rstrip() + "\n\n" + block + "\n"
            if updated == current:
                return DiaryResult(path=path, entries=entries, changed=False)
        else:
            updated = render_diary_note(items, moment)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".md.tmp")
        temporary.write_text(updated, encoding="utf-8")
        os.replace(temporary, path)
        return DiaryResult(path=path, entries=entries, changed=True)

    def maybe_write_tonight(
        self, user_id: str, *, now: datetime | None = None, vault: str | Path = ""
    ) -> DiaryResult | None:
        """The nightly auto-write: from ``AUTO_FROM_HOUR`` on, silently."""
        moment = now or datetime.now().astimezone()
        if moment.hour < AUTO_FROM_HOUR:
            return None
        return self.write_today(user_id, now=moment, vault=vault)
