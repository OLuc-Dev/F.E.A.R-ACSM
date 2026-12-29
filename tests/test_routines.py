"""Named routines: parser gates, activate/deactivate/restore, owner gate,
persistence in the desktop prefs file, and brain routing.

Nothing here opens a real app or touches a real volume key: launch/press are
injected fakes through InstantLocalCommands.
"""

from __future__ import annotations

import pytest

from fear.desktop_prefs import load_prefs, save_prefs
from fear.instant_commands import InstantLocalCommands
from fear.routines import RoutineService, parse_routine_command


@pytest.mark.parametrize(
    ("text", "action", "routine"),
    [
        ("modo trabalho", "activate", "trabalho"),
        ("ativa o modo foco", "activate", "foco"),
        ("ativar modo descanso", "activate", "descanso"),
        ("entra no modo trabalho", "activate", "trabalho"),
        ("Fear, modo foco por favor", "activate", "foco"),
        ("boa noite", "activate", "descanso"),
        ("sair do modo trabalho", "deactivate", "trabalho"),
        ("desativa o modo foco", "deactivate", "foco"),
        ("sai do modo", "deactivate", ""),
        ("modo normal", "deactivate", ""),
        ("quais rotinas você tem?", "list", ""),
        ("quais modos você tem", "list", ""),
        ("que modo está ativo?", "status", ""),
        ("qual rotina está ativa", "status", ""),
    ],
)
def test_parse_routine_commands(text: str, action: str, routine: str) -> None:
    command = parse_routine_command(text)
    assert command is not None
    assert (command.action, command.routine) == (action, routine)


@pytest.mark.parametrize(
    "text",
    [
        "o modo trabalho é bom?",
        "quero focar no trabalho",
        "modo direto",  # depth mode, not a routine
        "como funciona o modo foco?",
        "ativa o modo trabalho e abre o spotify",
        "boa noite, dormiu bem?",
        "trabalho",
        "",
    ],
)
def test_ambiguous_phrases_fall_through(text: str) -> None:
    assert parse_routine_command(text) is None


def make_service(tmp_path, *, launch_ok: bool = True):
    launched: list[str] = []
    presses: list[int] = []

    def launch(app_id: str) -> bool:
        launched.append(app_id)
        return launch_ok

    instant = InstantLocalCommands(press=presses.append, launch=launch, platform="win32")
    return RoutineService(tmp_path / "desktop.json", instant=instant), launched, presses


def test_activate_trabalho_opens_apps_and_sets_modes(tmp_path) -> None:
    service, launched, _ = make_service(tmp_path)
    result = service.handle("modo trabalho", current_depth="profundo")
    assert result is not None
    assert launched == ["vscode", "browser"]
    assert result.depth_mode_changed == "direto"
    assert "modo trabalho ativado" in result.reply
    prefs = load_prefs(tmp_path / "desktop.json")
    assert prefs.active_routine == "trabalho"
    assert prefs.proactive_mode == "sussurro"
    assert prefs.routine_previous_depth_mode == "profundo"
    assert service.state() == {
        "active": "trabalho",
        "label": "o modo trabalho",
        "proactive_mode": "sussurro",
    }


def test_deactivate_restores_previous_modes(tmp_path) -> None:
    service, _, _ = make_service(tmp_path)
    assert service.set_proactive_mode("fala")
    service.handle("ativa o modo foco", current_depth="profundo")
    prefs = load_prefs(tmp_path / "desktop.json")
    assert (prefs.proactive_mode, prefs.routine_previous_proactive_mode) == (
        "silencioso",
        "fala",
    )
    result = service.handle("desativa o modo foco")
    assert result is not None
    assert result.depth_mode_changed == "profundo"
    prefs = load_prefs(tmp_path / "desktop.json")
    assert prefs.active_routine == ""
    assert prefs.proactive_mode == "fala"
    assert prefs.routine_previous_depth_mode == ""


def test_foco_lowers_volume_and_descanso_via_boa_noite(tmp_path) -> None:
    service, launched, presses = make_service(tmp_path)
    result = service.handle("modo foco")
    assert result is not None and "volume em torno de 20%" in result.reply
    assert launched == []
    assert len(presses) == 50 + 10  # walk to zero, back up to ~20%
    service.handle("sair do modo foco")
    result = service.handle("boa noite")
    assert result is not None and "modo descanso ativado" in result.reply
    assert result.depth_mode_changed == "adaptativo"


def test_switching_routines_keeps_original_restore_point(tmp_path) -> None:
    service, _, _ = make_service(tmp_path)
    service.set_proactive_mode("fala")
    service.handle("modo trabalho", current_depth="profundo")
    service.handle("modo foco", current_depth="direto")
    result = service.handle("sai do modo")
    assert result is not None and result.depth_mode_changed == "profundo"
    assert load_prefs(tmp_path / "desktop.json").proactive_mode == "fala"


def test_already_active_and_wrong_deactivate(tmp_path) -> None:
    service, launched, _ = make_service(tmp_path)
    service.handle("modo trabalho")
    again = service.handle("modo trabalho")
    assert again is not None and "já está ativo" in again.reply
    assert launched == ["vscode", "browser"]  # not relaunched
    wrong = service.handle("sair do modo foco")
    assert wrong is not None and "modo trabalho" in wrong.reply
    assert load_prefs(tmp_path / "desktop.json").active_routine == "trabalho"


def test_list_status_and_nothing_to_deactivate(tmp_path) -> None:
    service, _, _ = make_service(tmp_path)
    listing = service.handle("quais rotinas você tem?")
    assert listing is not None
    for name in ("trabalho", "foco", "descanso"):
        assert name in listing.reply
    status = service.handle("que modo está ativo?")
    assert status is not None and "Nenhuma rotina ativa" in status.reply
    off = service.handle("desativa o modo foco")
    assert off is not None and "Nenhuma rotina ativa" in off.reply
    service.handle("modo foco")
    status = service.handle("que modo está ativo?")
    assert status is not None and "modo foco" in status.reply


def test_owner_gate_blocks_everything(tmp_path) -> None:
    service, launched, presses = make_service(tmp_path)
    for text in ("modo trabalho", "quais rotinas você tem?", "que modo está ativo?"):
        assert service.handle(text, allow_machine=False) is None
    assert launched == [] and presses == []
    assert load_prefs(tmp_path / "desktop.json").active_routine == ""


def test_failed_app_and_volume_are_reported_honestly(tmp_path) -> None:
    service, _, _ = make_service(tmp_path, launch_ok=False)
    result = service.handle("modo trabalho")
    assert result is not None and "Não consegui" in result.reply
    # Off Windows there is no volume key: the reply says so, routine still on.
    instant = InstantLocalCommands(launch=lambda app: True, platform="linux")
    linux = RoutineService(tmp_path / "linux.json", instant=instant)
    result = linux.handle("modo foco")
    assert result is not None and "só controlo no Windows" in result.reply
    assert load_prefs(tmp_path / "linux.json").active_routine == "foco"


def test_state_survives_restart_and_prefs_round_trip(tmp_path) -> None:
    service, _, _ = make_service(tmp_path)
    service.handle("modo foco", current_depth="profundo")
    restarted, _, _ = make_service(tmp_path)
    assert restarted.state()["active"] == "foco"
    # Saving unrelated prefs (the settings panel) keeps the routine fields.
    prefs = load_prefs(tmp_path / "desktop.json")
    prefs.claps = True
    save_prefs(tmp_path / "desktop.json", prefs)
    assert load_prefs(tmp_path / "desktop.json").active_routine == "foco"
    result = restarted.handle("sair do modo foco")
    assert result is not None and result.depth_mode_changed == "profundo"


def test_invalid_proactive_mode_rejected(tmp_path) -> None:
    service, _, _ = make_service(tmp_path)
    assert not service.set_proactive_mode("gritando")
    assert service.state()["proactive_mode"] == "sussurro"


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
async def test_brain_routes_routine_without_a_model(tmp_path, streaming: bool) -> None:
    from fear.brain.async_conversation import AsyncConversationalBrain
    from fear.config import Settings

    launched: list[str] = []
    brain = AsyncConversationalBrain(
        settings=Settings(
            openrouter_api_key="",
            ollama_url="",
            desktop_settings_path=str(tmp_path / "desktop.json"),
        ),
        memory=FakeMemory(),  # type: ignore[arg-type]
        instant_commands=InstantLocalCommands(
            press=lambda key: None,
            launch=lambda app: launched.append(app) or True,
            platform="win32",
        ),
    )
    if streaming:
        session = await brain.open_stream("modo trabalho", "Lucas")
        reply = "".join([chunk async for chunk in session.stream])
        assert session.depth_mode_changed == "direto"
    else:
        result = await brain.process_command("modo trabalho", "Lucas")
        reply = result.reply
        assert result.depth_mode_changed == "direto"
    assert "modo trabalho ativado" in reply
    assert launched == ["vscode", "browser"]
    # Leaving restores the depth mode from before the routine (adaptativo).
    result = await brain.process_command("sair do modo trabalho", "Lucas")
    assert result.depth_mode_changed == "adaptativo"


async def test_brain_non_owner_cannot_run_routines(tmp_path) -> None:
    from fear.brain.async_conversation import AsyncConversationalBrain, UserContext
    from fear.config import Settings

    launched: list[str] = []
    brain = AsyncConversationalBrain(
        settings=Settings(
            openrouter_api_key="",
            ollama_url="",
            desktop_settings_path=str(tmp_path / "desktop.json"),
        ),
        memory=FakeMemory(),  # type: ignore[arg-type]
        instant_commands=InstantLocalCommands(
            press=lambda key: None,
            launch=lambda app: launched.append(app) or True,
            platform="win32",
        ),
    )
    guest = UserContext(user_id="guest", api_key="", is_owner=False)
    result = await brain.process_command("modo trabalho", "Visitante", user=guest)
    assert "ativado" not in result.reply
    assert launched == []
    assert load_prefs(tmp_path / "desktop.json").active_routine == ""
