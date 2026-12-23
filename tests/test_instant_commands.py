"""Instant local commands: parser gates, mocked execution, brain routing.

Nothing here touches a real volume key or opens a real app: press/launch are
injected fakes, and the default launcher is tested with Popen/which patched.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from fear.brain.async_conversation import AsyncConversationalBrain, UserContext
from fear.config import Settings
from fear.instant_commands import (
    InstantCommand,
    InstantLocalCommands,
    launch_app,
    parse_instant_command,
)
from fear.integrations.music import VK_VOLUME_DOWN, VK_VOLUME_MUTE, VK_VOLUME_UP

TZ = timezone(timedelta(hours=-3))
# Wednesday, 23 December 2026, 10:04 local.
NOW = datetime(2026, 12, 23, 10, 4, tzinfo=TZ)


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("que horas são?", "time"),
        ("que horas sao", "time"),
        ("quantas horas são", "time"),
        ("Fear, que horas são", "time"),
        ("me fala as horas", "time"),
        ("que dia é hoje", "date"),
        ("qual a data de hoje?", "date"),
        ("qual é a data de hoje", "date"),
        ("que horas são e que dia é hoje", "datetime"),
        ("aumenta o volume", "volume_up"),
        ("sobe o som", "volume_up"),
        ("mais volume", "volume_up"),
        ("pode aumentar o volume?", "volume_up"),
        ("diminui o volume", "volume_down"),
        ("abaixa o som por favor", "volume_down"),
        ("menos volume", "volume_down"),
        ("volume em 50%", "volume_set"),
        ("coloca o volume em cinquenta por cento", "volume_set"),
        ("volume no máximo", "volume_set"),
        ("mudo", "mute"),
        ("silencia", "mute"),
        ("deixa no mudo", "mute"),
        ("tira o mudo", "mute"),
        ("desmuta", "mute"),
        ("abre o spotify", "open_app"),
        ("abre a calculadora", "open_app"),
        ("quero abrir o bloco de notas", "open_app"),
        ("abre o explorador de arquivos", "open_app"),
        ("abre o navegador", "open_app"),
        ("abre o VS Code pra mim", "open_app"),
    ],
)
def test_parser_positives(text: str, kind: str) -> None:
    command = parse_instant_command(text)
    assert command is not None
    assert command.kind == kind


@pytest.mark.parametrize(
    "text",
    [
        # Questions *about* the topic stay conversation.
        "como aumento o volume no Windows?",
        "como faço pra abrir o spotify?",
        "que horas são em Tóquio?",
        "qual a data de hoje no Japão?",
        # Longer/compound sentences are not exactly one command.
        "abre o spotify e toca uma música",
        "aumenta o volume da TV",
        "quero que você aumente o volume",
        "abre a porta",
        "abre o word",
        "volume",
        "horas",
        "",
        # Existing deterministic routes keep their phrases: music,
        # reminders, briefing and depth modes must not be stolen.
        "pausa a música",
        "próxima música",
        "me lembra em 20 minutos de tirar a roupa",
        "timer de 10 minutos",
        "quais lembretes eu tenho?",
        "resumo do dia",
        "o que eu tenho hoje?",
        "modo direto",
    ],
)
def test_parser_negatives(text: str) -> None:
    assert parse_instant_command(text) is None


def test_parser_sizes_volume_moves() -> None:
    assert parse_instant_command("aumenta o volume") == InstantCommand("volume_up", presses=5)
    assert parse_instant_command("aumenta o volume um pouco") == InstantCommand(
        "volume_up", presses=2
    )
    assert parse_instant_command("sobe o som muito") == InstantCommand("volume_up", presses=10)
    assert parse_instant_command("volume em 30%") == InstantCommand("volume_set", percent=30)
    assert parse_instant_command("volume em cento e cinquenta") is None
    assert parse_instant_command("volume em 150%") == InstantCommand("volume_set", percent=100)
    assert parse_instant_command("volume no mínimo") == InstantCommand("volume_set", percent=0)
    assert parse_instant_command("abre o visual studio code") == InstantCommand(
        "open_app", app="vscode"
    )


def make_commands(**kwargs) -> tuple[InstantLocalCommands, list[int], list[str]]:
    keys: list[int] = []
    launched: list[str] = []

    def launch(app: str) -> bool:
        launched.append(app)
        return True

    commands = InstantLocalCommands(
        press=keys.append,
        launch=launch,
        platform="win32",
        clock=lambda: NOW,
        **kwargs,
    )
    return commands, keys, launched


def test_time_and_date_replies() -> None:
    commands, keys, launched = make_commands()
    assert commands.handle("que horas são?") == "Agora são 10h04."
    assert commands.handle("que dia é hoje") == "Hoje é quarta-feira, 23 de dezembro de 2026."
    assert commands.handle("que horas são e que dia é hoje") == (
        "Hoje é quarta-feira, 23 de dezembro de 2026. Agora são 10h04."
    )
    assert keys == [] and launched == []


def test_volume_keys_and_absolute_level() -> None:
    commands, keys, _ = make_commands()
    assert commands.handle("aumenta o volume") == "Volume aumentado."
    assert keys == [VK_VOLUME_UP] * 5
    keys.clear()
    assert commands.handle("diminui o volume um pouco") == "Volume diminuído."
    assert keys == [VK_VOLUME_DOWN] * 2
    keys.clear()
    # Absolute: walk to zero (50 presses of ~2%), then back up to ~50%.
    assert commands.handle("volume em 50%") == "Volume em torno de 50%."
    assert keys == [VK_VOLUME_DOWN] * 50 + [VK_VOLUME_UP] * 25
    keys.clear()
    assert commands.handle("mudo") == "Mudo alternado."
    assert keys == [VK_VOLUME_MUTE]


def test_open_app_and_honest_failures() -> None:
    commands, _, launched = make_commands()
    assert commands.handle("abre o spotify") == "Abrindo o Spotify."
    assert launched == ["spotify"]

    missing = InstantLocalCommands(
        press=lambda key: None, launch=lambda app: False, platform="win32"
    )
    assert missing.handle("abre a calculadora") == "Não encontrei a calculadora neste PC."

    def broken(app: str) -> bool:
        raise OSError("nope")

    failing = InstantLocalCommands(press=lambda key: None, launch=broken, platform="win32")
    assert failing.handle("abre o navegador") == "Não encontrei o navegador neste PC."


def test_non_windows_and_press_failure_are_honest() -> None:
    linux = InstantLocalCommands(platform="linux", clock=lambda: NOW)
    assert linux.handle("aumenta o volume") == "Controle de volume só funciona no Windows por aqui."
    assert linux.handle("abre a calculadora") == "Só consigo abrir a calculadora no Windows."
    # Time/date work anywhere.
    assert linux.handle("que horas são") == "Agora são 10h04."

    def broken_press(key: int) -> None:
        raise OSError("no user32")

    commands = InstantLocalCommands(press=broken_press, platform="win32")
    assert commands.handle("aumenta o volume") == "Não consegui mexer no volume agora."


def test_machine_commands_need_the_owner() -> None:
    commands, keys, launched = make_commands()
    assert commands.handle("aumenta o volume", allow_machine=False) is None
    assert commands.handle("abre o spotify", allow_machine=False) is None
    assert keys == [] and launched == []
    # Time/date are not machine commands.
    assert commands.handle("que horas são", allow_machine=False) == "Agora são 10h04."


def test_default_launcher_uses_fixed_executables(monkeypatch: pytest.MonkeyPatch) -> None:
    popen_calls: list[list[str]] = []
    monkeypatch.setattr(
        "fear.instant_commands.subprocess.Popen",
        lambda args: popen_calls.append(list(args)),
    )
    monkeypatch.setattr(
        "fear.instant_commands.shutil.which",
        lambda name: f"C:\\Windows\\System32\\{name}",
    )
    assert launch_app("calculator", platform="win32") is True
    assert popen_calls == [["C:\\Windows\\System32\\calc.exe"]]

    # Not installed / not Windows: no launch attempt, honest False.
    monkeypatch.setattr("fear.instant_commands.shutil.which", lambda name: None)
    assert launch_app("notepad", platform="win32") is False
    assert launch_app("explorer", platform="linux") is False
    assert popen_calls == [["C:\\Windows\\System32\\calc.exe"]]


class FakeMemory:
    def __init__(self) -> None:
        self.added: list[tuple[str, str, str]] = []

    def get_facts_about_speaker(self, speaker: str, n_results: int = 10, user_id: str = ""):
        return []

    def query_memories(self, query: str, n_results: int = 5, filter_by_speaker=None, user_id=""):
        return []

    def add_memory(self, text: str, speaker: str, source: str, user_id: str = "") -> str:
        self.added.append((text, speaker, source))
        return "fake-1"


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.asyncio
async def test_brain_answers_instantly_without_a_model(streaming: bool) -> None:
    memory = FakeMemory()
    keys: list[int] = []
    brain = AsyncConversationalBrain(
        settings=Settings(openrouter_api_key="", ollama_url=""),
        memory=memory,  # type: ignore[arg-type]
        instant_commands=InstantLocalCommands(press=keys.append, platform="win32"),
    )
    if streaming:
        session = await brain.open_stream("aumenta o volume", "Lucas")
        reply = "".join([chunk async for chunk in session.stream])
    else:
        reply = (await brain.process_command("aumenta o volume", "Lucas")).reply
    assert reply == "Volume aumentado."
    assert keys == [VK_VOLUME_UP] * 5
    assert memory.added == [("aumenta o volume", "Lucas", "instant")]


@pytest.mark.asyncio
async def test_brain_non_owner_cannot_drive_the_machine() -> None:
    memory = FakeMemory()
    keys: list[int] = []
    brain = AsyncConversationalBrain(
        settings=Settings(openrouter_api_key="", ollama_url=""),
        memory=memory,  # type: ignore[arg-type]
        instant_commands=InstantLocalCommands(
            press=keys.append, platform="win32", clock=lambda: NOW
        ),
    )
    guest = UserContext(user_id="guest", is_owner=False)
    # Falls through to conversation (no model configured here); no key pressed.
    result = await brain.process_command("aumenta o volume", "Ana", guest)
    assert result.reply != "Volume aumentado."
    assert keys == []
    # But the guest still gets the time instantly.
    result = await brain.process_command("que horas são?", "Ana", guest)
    assert result.reply == "Agora são 10h04."
