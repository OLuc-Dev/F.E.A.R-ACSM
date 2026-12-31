"""Private mode ("modo privado"): anchored parser, persistence in the
desktop prefs file, the brain's persistence gate on both reply paths, the
diary refusal, the paused Obsidian watcher, and the panel endpoints.

Nothing here touches a real model or memory store: the brain gets a fake
memory that only records what it was asked to persist.
"""

from __future__ import annotations

import json
import types

import pytest

from fear.desktop_prefs import DesktopPrefs, load_prefs, save_prefs
from fear.private_mode import PrivateModeService, parse_private_mode_command


@pytest.mark.parametrize(
    ("text", "action"),
    [
        ("modo privado", "enable"),
        ("ativa o modo privado", "enable"),
        ("ligar modo privado", "enable"),
        ("entra no modo privado", "enable"),
        ("Fear, modo privado por favor", "enable"),
        ("não grava nada", "enable"),
        ("não grava mais nada", "enable"),
        ("para de gravar", "enable"),
        ("desliga o modo privado", "disable"),
        ("sair do modo privado", "disable"),
        ("desativar modo privado", "disable"),
        ("pode gravar de novo", "disable"),
        ("volta a gravar", "disable"),
        ("modo privado está ativo?", "status"),
        ("o modo privado tá ligado", "status"),
        ("você está gravando?", "status"),
        ("tá gravando", "status"),
        ("estou no modo privado?", "status"),
    ],
)
def test_parse_private_mode_commands(text: str, action: str) -> None:
    command = parse_private_mode_command(text)
    assert command is not None
    assert command.action == action


@pytest.mark.parametrize(
    "text",
    [
        "o modo privado é bom?",
        "como funciona o modo privado?",
        "ativa o modo privado e abre o spotify",
        "não grava nada disso no papel",
        "você está gravando a tela?",
        "gravar de novo o vídeo",
        "modo normal",  # the routines' deactivate, not private mode's
        "modo foco",
        "privado",
        "",
    ],
)
def test_ambiguous_phrases_fall_through(text: str) -> None:
    assert parse_private_mode_command(text) is None


def test_service_persists_and_survives_restart(tmp_path) -> None:
    path = tmp_path / "desktop.json"
    service = PrivateModeService(path)
    assert not service.enabled()
    reply = service.handle("modo privado")
    assert reply is not None and "Modo privado ligado" in reply
    # A fresh service over the same file (a restart) still sees it on.
    assert PrivateModeService(path).enabled()
    assert load_prefs(path).private_mode
    reply = service.handle("você está gravando?")
    assert reply is not None and "não estou gravando" in reply
    reply = service.handle("pode gravar de novo")
    assert reply is not None and "retroativamente" in reply
    assert not PrivateModeService(path).enabled()


def test_service_replies_when_already_in_that_state(tmp_path) -> None:
    service = PrivateModeService(tmp_path / "desktop.json")
    reply = service.handle("desliga o modo privado")
    assert reply is not None and "já está desligado" in reply
    service.set_enabled(True)
    reply = service.handle("modo privado")
    assert reply is not None and "já está ligado" in reply
    reply = service.handle("modo privado está ativo?")
    assert reply is not None and "ligado" in reply


def test_old_prefs_without_the_field_load_as_off(tmp_path) -> None:
    path = tmp_path / "desktop.json"
    path.write_text(json.dumps({"claps": True, "active_routine": "foco"}), encoding="utf-8")
    prefs = load_prefs(path)
    assert prefs.private_mode is False
    assert prefs.claps and prefs.active_routine == "foco"


def test_toggling_preserves_the_other_prefs(tmp_path) -> None:
    path = tmp_path / "desktop.json"
    save_prefs(path, DesktopPrefs(claps=True, active_routine="foco", proactive_mode="fala"))
    PrivateModeService(path).set_enabled(True)
    prefs = load_prefs(path)
    assert prefs.private_mode
    assert (prefs.claps, prefs.active_routine, prefs.proactive_mode) == (True, "foco", "fala")
    # And a routine-style whole-dataclass save keeps private mode.
    prefs.active_routine = ""
    save_prefs(path, prefs)
    assert load_prefs(path).private_mode


def test_non_owner_cannot_toggle_via_service(tmp_path) -> None:
    service = PrivateModeService(tmp_path / "desktop.json")
    assert service.handle("modo privado", allow_machine=False) is None
    assert not service.enabled()


# --- the brain ---------------------------------------------------------------


class FakeMemory:
    def __init__(self) -> None:
        self.added: list[tuple[str, str, str]] = []

    def get_facts_about_speaker(self, speaker, n_results=10, user_id=""):
        return []

    def query_memories(self, query, n_results=5, filter_by_speaker=None, user_id=""):
        return []

    def memories_between(self, user_id, start, end):
        return []

    def add_memory(self, text, speaker, source, user_id="") -> str:
        self.added.append((text, speaker, source))
        return f"fake-{len(self.added)}"


class FakeClient:
    """Minimal AsyncOpenAI stand-in: fixed reply, streamable."""

    def __init__(self, reply: str = "resposta") -> None:
        self.reply = reply

        async def create(*, model, messages, stream=False, max_tokens=None):
            if stream:

                async def gen():
                    yield types.SimpleNamespace(
                        choices=[types.SimpleNamespace(delta=types.SimpleNamespace(content=reply))]
                    )

                return gen()
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=reply))]
            )

        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=create))


def _brain(tmp_path, memory: FakeMemory):
    from fear.brain.async_conversation import AsyncConversationalBrain
    from fear.config import Settings

    brain = AsyncConversationalBrain(
        settings=Settings(
            openrouter_api_key="",
            ollama_url="",
            desktop_settings_path=str(tmp_path / "desktop.json"),
        ),
        memory=memory,  # type: ignore[arg-type]
    )
    brain.client = FakeClient()  # type: ignore[assignment]
    return brain


@pytest.mark.parametrize("streaming", [False, True])
async def test_brain_private_mode_records_nothing(tmp_path, streaming: bool) -> None:
    memory = FakeMemory()
    brain = _brain(tmp_path, memory)

    async def say(text: str) -> str:
        if streaming:
            session = await brain.open_stream(text, "Lucas")
            return "".join([chunk async for chunk in session.stream])
        result = await brain.process_command(text, "Lucas")
        return result.reply

    reply = await say("modo privado")
    assert "Modo privado ligado" in reply
    assert memory.added == []  # toggling itself leaves no trace

    reply = await say("meu segredo é esse aqui")
    assert reply == "resposta"
    assert memory.added == []  # neither the turn nor the reply persisted

    # A reminder asked for in private still works; it just isn't a memory.
    reply = await say("me lembra em 20 minutos de tirar a roupa")
    assert "Te lembro em 20 minutos" in reply
    assert memory.added == []

    reply = await say("você está gravando?")
    assert "não estou gravando" in reply
    assert memory.added == []

    reply = await say("desliga o modo privado")
    assert "retroativamente" in reply
    assert memory.added == []  # nothing from the private stretch, retroactively

    result = await brain.process_command("agora pode guardar isso", "Lucas")
    assert result.remembered
    assert [text for text, _, _ in memory.added] == ["agora pode guardar isso", "resposta"]


async def test_brain_remembered_flag_is_honest_in_private(tmp_path) -> None:
    memory = FakeMemory()
    brain = _brain(tmp_path, memory)
    await brain.process_command("modo privado", "Lucas")
    result = await brain.process_command("que horas são?", "Lucas")
    assert result.reply  # instant command still answered
    assert not result.remembered
    assert memory.added == []


async def test_brain_non_owner_cannot_toggle_private_mode(tmp_path) -> None:
    from fear.brain.async_conversation import UserContext

    memory = FakeMemory()
    brain = _brain(tmp_path, memory)
    guest = UserContext(user_id="guest", api_key="", is_owner=False)
    result = await brain.process_command("modo privado", "Visitante", user=guest)
    assert "Modo privado ligado" not in result.reply
    assert not brain.private_mode.enabled()


async def test_brain_manual_diary_refused_in_private(tmp_path) -> None:
    memory = FakeMemory()
    brain = _brain(tmp_path, memory)
    vault = tmp_path / "vault"
    vault.mkdir()
    save_prefs(tmp_path / "desktop.json", DesktopPrefs(obsidian_vault=str(vault)))
    await brain.process_command("modo privado", "Lucas")
    result = await brain.process_command("escreve o diário de hoje", "Lucas")
    assert "Modo privado ligado" in result.reply
    assert not result.remembered
    assert not (vault / "Diário F.E.A.R.").exists()
    assert memory.added == []


# --- the Obsidian watcher ------------------------------------------------------


def test_watcher_pauses_indexing_while_private(tmp_path) -> None:
    from fear.memory.obsidian_watcher import ObsidianMarkdownHandler, ObsidianWatcher

    memory = FakeMemory()
    paused = {"on": True}
    handler = ObsidianMarkdownHandler(
        memory=memory,  # type: ignore[arg-type]
        paused=lambda: paused["on"],
    )
    note = tmp_path / "nota.md"
    note.write_text("Uma nota qualquer com texto suficiente pra indexar.", encoding="utf-8")
    handler.index_markdown_file(note)
    assert memory.added == []
    paused["on"] = False
    handler.index_markdown_file(note)
    assert len(memory.added) == 1

    # Catch-up while paused indexes nothing and records no scan, so the
    # notes are picked up once private mode is off.
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "outra.md").write_text(
        "Outra nota com texto suficiente pra indexar também.", encoding="utf-8"
    )
    state_file = tmp_path / "obsidian_state.json"
    watcher = ObsidianWatcher(
        vault_path=vault,
        memory=memory,  # type: ignore[arg-type]
        state_file=state_file,
        paused=lambda: True,
    )
    assert watcher.catch_up() == 0
    assert not state_file.exists()
