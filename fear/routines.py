"""Named routines: "modo trabalho", "modo foco", "boa noite" — one phrase,
the whole environment set, deterministically and locally (no model call).

A routine is a small bundle over mechanisms that already exist: opening
allowlisted apps and setting the volume (fear/instant_commands.py), the
reply depth mode (fear/brain/depth.py), and the panel's proactive mode
(silencioso/sussurro/fala, lib/gaze.ts). Activating one remembers the depth
and proactive modes in effect, so leaving it ("sair do modo trabalho")
restores exactly those. The state lives in the desktop preferences file
(fear/desktop_prefs.py), so an active routine survives a restart; the panel
polls ``GET /routines`` to follow the proactive mode and show the chip.

Parsing anchors like the instant commands: the whole utterance must be the
command, so "o modo trabalho é bom?" or "quero focar no trabalho" fall
through to conversation untouched. Routines act on this machine, so the
brain only lets the machine's owner (or a single-user run) use them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from fear.brain.depth import DEFAULT_DEPTH_MODE, DEPTH_MODES
from fear.desktop_prefs import load_prefs, save_prefs
from fear.instant_commands import APPS, InstantLocalCommands, normalize_utterance

ProactiveMode = Literal["silencioso", "sussurro", "fala"]
PROACTIVE_MODES: tuple[ProactiveMode, ...] = ("silencioso", "sussurro", "fala")
DEFAULT_PROACTIVE_MODE: ProactiveMode = "sussurro"

_PROACTIVE_LABEL = {"silencioso": "silenciosos", "sussurro": "em sussurro", "fala": "falando"}


@dataclass(frozen=True, slots=True)
class Routine:
    """One named bundle. ``apps`` are instant-command allowlist ids;
    ``volume_percent`` None leaves the volume alone."""

    id: str
    label: str  # spoken, with article: "o modo trabalho"
    summary: str  # one short line for the listing reply
    apps: tuple[str, ...] = ()
    proactive: ProactiveMode = DEFAULT_PROACTIVE_MODE
    depth: str = "direto"
    volume_percent: int | None = None


ROUTINES: dict[str, Routine] = {
    "trabalho": Routine(
        id="trabalho",
        label="o modo trabalho",
        summary="abre o VS Code e o navegador, avisos em sussurro, respostas diretas",
        apps=("vscode", "browser"),
        proactive="sussurro",
        depth="direto",
    ),
    "foco": Routine(
        id="foco",
        label="o modo foco",
        summary="avisos silenciosos, volume baixo, respostas diretas",
        proactive="silencioso",
        depth="direto",
        volume_percent=20,
    ),
    "descanso": Routine(
        id="descanso",
        label="o modo descanso",
        summary="avisos silenciosos e volume baixo",
        proactive="silencioso",
        depth="adaptativo",
        volume_percent=20,
    ),
}

# Spoken names (accent-folded, like the instant commands) -> routine id.
_ALIASES = {
    "trabalho": "trabalho",
    "foco": "foco",
    "descanso": "descanso",
    "boa noite": "descanso",
}
_NAME = r"(trabalho|foco|descanso|boa noite)"

_ACTIVATE = re.compile(
    rf"(?:modo|rotina) {_NAME}"
    rf"|(?:ativa|ativar|liga|ligar|entra|entrar)(?: ai)? (?:n[oa] |[oa] )?(?:modo |rotina )?{_NAME}"
    r"|boa noite"
)
_DEACTIVATE = re.compile(
    rf"(?:sai|sair|desativa|desativar|encerra|encerrar|termina|terminar|desliga|desligar)"
    rf"(?: ai)? (?:d[oa] |n[oa] |[oa] )?(?:modo |rotina )?{_NAME}"
    r"|(?:sai|sair) do modo"
    r"|(?:desativa|desativar|encerra|encerrar) (?:o |a )?(?:modo|rotina)"
    r"|modo normal"
)
_LIST = re.compile(
    r"quais (?:sao )?(?:as |os )?(?:rotinas|modos)(?: que)?(?: voce)?(?: tem| existem)?"
    r"|(?:lista|listar|me fala|me diz) (?:as |os )?(?:rotinas|modos)"
    r"|que (?:rotinas|modos) voce tem"
)
_STATUS = re.compile(
    r"(?:que|qual) (?:modo|rotina) (?:esta|ta) (?:ativo|ativa|ligado|ligada)(?: agora)?"
    r"|(?:estou|to|estamos) em (?:que|qual) (?:modo|rotina)"
)


@dataclass(frozen=True, slots=True)
class RoutineCommand:
    action: Literal["activate", "deactivate", "list", "status"]
    routine: str = ""  # routine id; "" on deactivate means "whichever is on"


def parse_routine_command(text: str) -> RoutineCommand | None:
    """The routine command in ``text``, or None when it is not exactly one."""
    normalized = normalize_utterance(text)
    if not normalized:
        return None
    if _LIST.fullmatch(normalized):
        return RoutineCommand("list")
    if _STATUS.fullmatch(normalized):
        return RoutineCommand("status")
    match = _DEACTIVATE.fullmatch(normalized)
    if match:
        name = match.group(1)
        return RoutineCommand("deactivate", _ALIASES[name] if name else "")
    match = _ACTIVATE.fullmatch(normalized)
    if match:
        name = next((g for g in match.groups() if g), "boa noite")
        return RoutineCommand("activate", _ALIASES[name])
    return None


@dataclass(frozen=True, slots=True)
class RoutineResult:
    reply: str
    # Depth mode the caller must persist for the signed-in user ("" = none),
    # exactly like a depth-mode command.
    depth_mode_changed: str = ""


class RoutineService:
    """Executes routine commands; state persists in the desktop prefs file."""

    def __init__(
        self,
        prefs_path: str | Path,
        instant: InstantLocalCommands | None = None,
    ) -> None:
        self._path = Path(prefs_path)
        self._instant = instant or InstantLocalCommands()

    # -- state the panel polls -------------------------------------------------

    def state(self) -> dict[str, str]:
        """Active routine + proactive mode, for ``GET /routines``."""
        prefs = load_prefs(self._path)
        routine = ROUTINES.get(prefs.active_routine)
        return {
            "active": routine.id if routine else "",
            "label": routine.label if routine else "",
            "proactive_mode": (
                prefs.proactive_mode
                if prefs.proactive_mode in PROACTIVE_MODES
                else DEFAULT_PROACTIVE_MODE
            ),
        }

    def set_proactive_mode(self, mode: str) -> bool:
        """Record the panel's manual proactive choice, so a routine captures
        (and later restores) the mode actually in effect."""
        if mode not in PROACTIVE_MODES:
            return False
        prefs = load_prefs(self._path)
        prefs.proactive_mode = mode
        save_prefs(self._path, prefs)
        return True

    # -- commands ---------------------------------------------------------------

    def handle(
        self, text: str, *, allow_machine: bool = True, current_depth: str = ""
    ) -> RoutineResult | None:
        """The reply when ``text`` is a routine command, else None.

        Without ``allow_machine`` every routine command returns None, so the
        turn falls through to conversation exactly like volume/app commands
        do for a non-owner.
        """
        command = parse_routine_command(text)
        if command is None or not allow_machine:
            return None
        if command.action == "list":
            lines = "; ".join(f"{r.label}: {r.summary}" for r in ROUTINES.values())
            return RoutineResult(f"Tenho três rotinas — {lines}. É só falar o nome.")
        if command.action == "status":
            active = ROUTINES.get(load_prefs(self._path).active_routine)
            if active is None:
                return RoutineResult("Nenhuma rotina ativa agora.")
            return RoutineResult(f"Está ativo {active.label}.")
        if command.action == "activate":
            return self._activate(ROUTINES[command.routine], current_depth)
        return self._deactivate(command.routine)

    def _activate(self, routine: Routine, current_depth: str) -> RoutineResult:
        prefs = load_prefs(self._path)
        if prefs.active_routine == routine.id:
            return RoutineResult(f"{routine.label.capitalize()} já está ativo.")
        if not prefs.active_routine:
            # Remember what to restore; switching routines keeps the original.
            prefs.routine_previous_depth_mode = (
                current_depth if current_depth in DEPTH_MODES else DEFAULT_DEPTH_MODE
            )
            prefs.routine_previous_proactive_mode = (
                prefs.proactive_mode
                if prefs.proactive_mode in PROACTIVE_MODES
                else DEFAULT_PROACTIVE_MODE
            )
        prefs.active_routine = routine.id
        prefs.proactive_mode = routine.proactive
        save_prefs(self._path, prefs)

        done: list[str] = []
        failed: list[str] = []
        for app_id in routine.apps:
            (done if self._instant.open_app(app_id) else failed).append(APPS[app_id][0])
        if routine.volume_percent is not None:
            if self._instant.set_volume_percent(routine.volume_percent):
                done.append(f"volume em torno de {routine.volume_percent}%")
            else:
                failed.append("o volume (só controlo no Windows)")
        parts = [f"{routine.label.capitalize()} ativado."]
        if done:
            parts.append(f"Feito: {', '.join(done)}.")
        if failed:
            parts.append(f"Não consegui: {', '.join(failed)}.")
        parts.append(
            f"Avisos {_PROACTIVE_LABEL[routine.proactive]}, respostas no modo {routine.depth}."
        )
        return RoutineResult(" ".join(parts), depth_mode_changed=routine.depth)

    def _deactivate(self, routine_id: str) -> RoutineResult:
        prefs = load_prefs(self._path)
        active = ROUTINES.get(prefs.active_routine)
        if active is None:
            return RoutineResult("Nenhuma rotina ativa para desativar.")
        if routine_id and routine_id != active.id:
            return RoutineResult(
                f"Quem está ativo é {active.label}, não {ROUTINES[routine_id].label}."
            )
        depth = (
            prefs.routine_previous_depth_mode
            if prefs.routine_previous_depth_mode in DEPTH_MODES
            else DEFAULT_DEPTH_MODE
        )
        proactive = (
            prefs.routine_previous_proactive_mode
            if prefs.routine_previous_proactive_mode in PROACTIVE_MODES
            else DEFAULT_PROACTIVE_MODE
        )
        prefs.active_routine = ""
        prefs.proactive_mode = proactive
        prefs.routine_previous_depth_mode = ""
        prefs.routine_previous_proactive_mode = ""
        save_prefs(self._path, prefs)
        return RoutineResult(
            f"{active.label.capitalize()} desativado. "
            f"Voltei aos avisos {_PROACTIVE_LABEL[proactive]} e às respostas no modo {depth}.",
            depth_mode_changed=depth,
        )
