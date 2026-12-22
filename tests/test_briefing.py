"""Startup briefing: intent gate, spoken composition, calendar resilience."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from fear.briefing import build_briefing, compose_briefing, is_briefing_request, name_from_email
from fear.reminders import Reminder, ReminderStore

TZ = timezone(timedelta(hours=-3))
# Sunday, 20 December 2026, 10:04 local.
NOW = datetime(2026, 12, 20, 10, 4, tzinfo=TZ)


def reminder(label: str, due: datetime) -> Reminder:
    return Reminder(
        id=label or "timer", scope="u1", label=label, due_at=due.timestamp(), created_at=0
    )


@pytest.mark.parametrize(
    "text",
    [
        "me dá o briefing",
        "briefing",
        "resumo do dia",
        "me passa o resumo do meu dia",
        "o que eu tenho hoje?",
        "o que tenho pra fazer hoje",
        "como tá meu dia?",
        "como está o meu dia",
        "me conta meu dia hoje",
        "o que tem pra hoje?",
    ],
)
def test_briefing_request_positives(text: str) -> None:
    assert is_briefing_request(text)


@pytest.mark.parametrize(
    "text",
    [
        "faz um resumo disso",
        "resume esse texto pra mim",
        "como tá seu dia?",
        "o que eu tenho que fazer?",
        "me lembra em 20 minutos de tirar a roupa",
        "que dia é hoje?",
        "meu dia foi puxado hoje",
    ],
)
def test_briefing_request_negatives(text: str) -> None:
    assert not is_briefing_request(text)


@pytest.mark.parametrize(
    ("email", "name"),
    [
        ("lucas.silva7@example.com", "Lucas"),
        ("ext_lucas@example.com", "Lucas"),
        ("ana@example.com", "Ana"),
        ("a1@example.com", ""),
        ("", ""),
    ],
)
def test_name_from_email(email: str, name: str) -> None:
    assert name_from_email(email) == name


def test_compose_morning_with_name_and_one_reminder() -> None:
    text = compose_briefing(
        NOW,
        name="Lucas",
        reminders=[reminder("tirar a roupa", NOW.replace(hour=15, minute=30))],
        calendar_summary="Seus próximos compromissos:\n• 21/12 09:00 — dentista\n• 22/12 10:00 — banco",
    )
    assert text == (
        "Bom dia, Lucas. Domingo, 20 de dezembro, 10h04. "
        "Você tem 1 lembrete hoje: tirar a roupa às 15h30. "
        "Próximo compromisso: 21/12 09:00 — dentista."
    )


def test_compose_afternoon_and_night_without_name() -> None:
    afternoon = compose_briefing(NOW.replace(hour=15, minute=0))
    assert afternoon.startswith("Boa tarde. Domingo, 20 de dezembro, 15h.")
    night = compose_briefing(NOW.replace(hour=23, minute=5))
    assert night.startswith("Boa noite. Domingo, 20 de dezembro, 23h05.")
    early = compose_briefing(NOW.replace(hour=3, minute=0))
    assert early.startswith("Boa noite.")


def test_compose_no_reminders_and_clean_calendar() -> None:
    text = compose_briefing(
        NOW, calendar_summary="Sua agenda está limpa — nada nos próximos compromissos."
    )
    assert text.endswith("Nenhum lembrete pra hoje. Sua agenda está limpa.")


def test_compose_empty_calendar_is_omitted() -> None:
    text = compose_briefing(NOW, calendar_summary="")
    assert "agenda" not in text
    assert "compromisso" not in text


def test_compose_two_and_three_reminders_today() -> None:
    two = compose_briefing(
        NOW,
        reminders=[
            reminder("ligar pro banco", NOW.replace(hour=14, minute=0)),
            reminder("", NOW.replace(hour=16, minute=30)),
        ],
    )
    assert "Você tem 2 lembretes hoje: ligar pro banco às 14h e timer às 16h30." in two

    three = compose_briefing(
        NOW,
        reminders=[
            reminder("um", NOW.replace(hour=12, minute=0)),
            reminder("dois", NOW.replace(hour=14, minute=0)),
            reminder("três", NOW.replace(hour=18, minute=0)),
        ],
    )
    assert "Você tem 3 lembretes hoje: um às 12h e dois às 14h e mais 1." in three


def test_compose_next_reminder_tomorrow_and_later() -> None:
    tomorrow = compose_briefing(
        NOW, reminders=[reminder("academia", (NOW + timedelta(days=1)).replace(hour=9, minute=0))]
    )
    assert "Nenhum lembrete pra hoje. O próximo é amanhã às 9h: academia." in tomorrow

    later = compose_briefing(
        NOW, reminders=[reminder("viagem", (NOW + timedelta(days=3)).replace(hour=8, minute=15))]
    )
    assert "O próximo é quarta-feira às 8h15: viagem." in later


def test_compose_ignores_past_reminders_and_truncates_long_labels() -> None:
    past = compose_briefing(NOW, reminders=[reminder("ontem", NOW - timedelta(hours=1))])
    assert "Nenhum lembrete pra hoje." in past

    long_label = "x" * 200
    text = compose_briefing(NOW, reminders=[reminder(long_label, NOW.replace(hour=12))])
    assert long_label not in text
    assert "…" in text


class ExplodingCalendar:
    async def upcoming(self, max_results: int = 8) -> str:
        raise RuntimeError("calendar is down")


class FakeCalendar:
    async def upcoming(self, max_results: int = 8) -> str:
        return "Seus próximos compromissos:\n• 21/12 09:00 — dentista"


def test_build_briefing_survives_broken_calendar() -> None:
    store = ReminderStore()
    store.add("u1", "tirar a roupa", NOW.replace(hour=15, minute=30).timestamp())
    text = asyncio.run(
        build_briefing(store, "u1", calendar=ExplodingCalendar(), name="Lucas", now=NOW)
    )
    assert text.startswith("Bom dia, Lucas.")
    assert "tirar a roupa às 15h30" in text
    assert "compromisso" not in text


def test_build_briefing_with_calendar_and_scope() -> None:
    store = ReminderStore()
    store.add("other", "não é seu", NOW.replace(hour=12).timestamp())
    text = asyncio.run(build_briefing(store, "u1", calendar=FakeCalendar(), now=NOW))
    assert "Nenhum lembrete pra hoje." in text
    assert "Próximo compromisso: 21/12 09:00 — dentista." in text
