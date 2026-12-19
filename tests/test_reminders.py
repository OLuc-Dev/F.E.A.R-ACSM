"""Timers/reminders by voice: parsing, persistence, claim-once delivery."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from fear.reminders import ReminderService, ReminderStore, parse_duration_seconds

NOW = datetime(2026, 12, 18, 13, 0, tzinfo=timezone(timedelta(hours=-3)))


def service() -> tuple[ReminderService, ReminderStore]:
    store = ReminderStore()
    return ReminderService(store), store


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("20 minutos", 1200),
        ("1 hora e 30 minutos", 5400),
        ("uma hora e meia", 5400),
        ("meia hora", 1800),
        ("três dias", 3 * 86400),
        ("90 segundos", 90),
        ("vinte minutos", 1200),
    ],
)
def test_parse_duration(text: str, seconds: float) -> None:
    from fear.reminders import _fold

    assert parse_duration_seconds(_fold(text)) == seconds


def test_relative_reminder_with_label() -> None:
    svc, store = service()
    reply = svc.handle("me lembra em 20 minutos de tirar a roupa", "u1", now=NOW)
    assert reply == "Fechado. Te lembro em 20 minutos: tirar a roupa."
    pending = store.pending("u1", now=NOW.timestamp())
    assert len(pending) == 1
    assert pending[0].label == "tirar a roupa"
    assert pending[0].due_at == pytest.approx(NOW.timestamp() + 1200)


def test_label_before_duration_and_timer_without_label() -> None:
    svc, store = service()
    svc.handle("me lembra de ligar pro banco em 1 hora", "u1", now=NOW)
    reply = svc.handle("coloca um timer de 10 minutos", "u1", now=NOW)
    assert reply == "Timer ligado: 10 minutos."
    labels = [item.label for item in store.pending("u1", now=NOW.timestamp())]
    assert labels == ["", "ligar pro banco"]  # pending comes out in due order


def test_clock_reminder_rolls_to_tomorrow() -> None:
    svc, store = service()
    reply = svc.handle("me avisa às 15h30 de sair", "u1", now=NOW)
    assert reply == "Fechado. Te lembro às 15h30: sair."
    reply = svc.handle("me lembra às 7 da manhã de acordar", "u1", now=NOW)
    assert "07h00" in (reply or "")
    dues = [item.due_at for item in store.pending("u1", now=NOW.timestamp())]
    assert dues[1] > NOW.timestamp() + 12 * 3600  # tomorrow morning


def test_list_and_cancel() -> None:
    svc, _ = service()
    svc.handle("me lembra em 20 minutos de tirar a roupa", "u1", now=NOW)
    svc.handle("timer de 5 minutos", "u1", now=NOW)
    listing = svc.handle("quais lembretes eu tenho?", "u1", now=NOW)
    assert listing is not None and "tirar a roupa em 20 minutos" in listing
    assert svc.handle("cancela o lembrete de tirar a roupa", "u1", now=NOW) == (
        "Cancelado: tirar a roupa."
    )
    assert svc.handle("cancela todos os lembretes", "u1", now=NOW) == "Cancelado o timer."
    assert svc.handle("quais lembretes eu tenho?", "u1", now=NOW) == "Nenhum lembrete ativo."


def test_claim_due_announces_once_and_scopes_by_user() -> None:
    svc, store = service()
    svc.handle("me lembra em 5 minutos de beber água", "u1", now=NOW)
    svc.handle("timer de 5 minutos", "u2", now=NOW)
    later = NOW.timestamp() + 301
    due = store.claim_due("u1", now=later)
    assert [item.announcement for item in due] == ["Lembrete: beber água."]
    assert store.claim_due("u1", now=later) == []  # claimed: never twice
    assert [item.announcement for item in store.claim_due("u2", now=later)] == ["O timer acabou."]


def test_persistence_across_restart(tmp_path) -> None:  # type: ignore[no-untyped-def]
    path = str(tmp_path / "reminders.db")
    ReminderService(ReminderStore(path)).handle(
        "me lembra em 20 minutos de tirar a roupa", "u1", now=NOW
    )
    reopened = ReminderStore(path)
    assert [item.label for item in reopened.pending("u1", now=NOW.timestamp())] == ["tirar a roupa"]


@pytest.mark.parametrize(
    "text",
    [
        "você lembra do que eu falei ontem?",
        "me lembra de comprar leite",  # no when: conversation asks
        "esse timer do jogo é muito curto",
        "que horas são?",
    ],
)
def test_ordinary_chat_is_not_hijacked(text: str) -> None:
    svc, _ = service()
    assert svc.handle(text, "u1", now=NOW) is None


def test_absurd_duration_is_refused() -> None:
    svc, store = service()
    reply = svc.handle("timer de 90 dias", "u1", now=NOW)
    assert reply is not None and "não rola" in reply
    assert store.pending("u1", now=NOW.timestamp()) == []
