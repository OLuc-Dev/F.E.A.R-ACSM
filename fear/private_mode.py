"""Private mode: "modo privado" — while it is on, nothing is recorded.

The Jarvis staple of an off-the-record conversation, deterministically and
locally (no model call): "modo privado" / "não grava nada" turns it on,
"desliga o modo privado" / "pode gravar de novo" turns it off, "você está
gravando?" asks. While on, the brain's single persistence gate
(``AsyncConversationalBrain._remember``) writes nothing — no conversation,
commands or replies reach memory, the nightly Obsidian diary stays unwritten,
and the vault watcher pauses indexing. The live conversation still works
from the in-RAM dialogue window, and actions the owner asks for (a reminder,
a timer, music) still happen; they just never become memories. Turning it
off records nothing retroactively.

The switch lives in the desktop preferences file (fear/desktop_prefs.py), so
it survives a restart — a private conversation must not silently start being
recorded because the app reopened. The panel polls ``GET /private-mode`` to
show the chip. Parsing anchors like the routines: the whole utterance must be
the command, so "o modo privado é bom?" falls through to conversation. It
acts on this machine's memory, so only its owner (or a single-user run)
toggles it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from fear.desktop_prefs import load_prefs, save_prefs
from fear.instant_commands import normalize_utterance

_ENABLE = re.compile(
    r"modo privado"
    r"|(?:ativa|ativar|liga|ligar|entra|entrar)(?: ai)? (?:n[oa] |[oa] )?modo privado"
    r"|nao grava (?:mais )?nada"
    r"|para de gravar"
)
_DISABLE = re.compile(
    r"(?:desliga|desligar|desativa|desativar|sai|sair|encerra|encerrar|termina|terminar)"
    r"(?: ai)? (?:d[oa] |n[oa] |[oa] )?modo privado"
    # "pode gravar de novo": the normalizer strips the leading "pode".
    r"|(?:grava|gravar) de novo"
    r"|(?:volta|voltar) a gravar"
)
_STATUS = re.compile(
    r"(?:o )?modo privado (?:esta|ta) (?:ativo|ligado)(?: agora)?"
    r"|(?:estou|to|estamos) n[oa] modo privado"
    r"|(?:voce )?(?:esta|ta) (?:me )?gravando(?: agora)?"
)


@dataclass(frozen=True, slots=True)
class PrivateModeCommand:
    action: Literal["enable", "disable", "status"]


def parse_private_mode_command(text: str) -> PrivateModeCommand | None:
    """The private-mode command in ``text``, or None when it is not exactly one."""
    normalized = normalize_utterance(text)
    if not normalized:
        return None
    if _STATUS.fullmatch(normalized):
        return PrivateModeCommand("status")
    if _DISABLE.fullmatch(normalized):
        return PrivateModeCommand("disable")
    if _ENABLE.fullmatch(normalized):
        return PrivateModeCommand("enable")
    return None


class PrivateModeService:
    """The private-mode switch; state persists in the desktop prefs file."""

    def __init__(self, prefs_path: str | Path) -> None:
        self._path = Path(prefs_path)

    def enabled(self) -> bool:
        """Whether private mode is on right now (read fresh, so a toggle by
        voice, panel or a restart is always honoured)."""
        return load_prefs(self._path).private_mode

    def set_enabled(self, enabled: bool) -> bool:
        """Flip the switch (the panel's chip); returns the state now in effect.

        Loads and saves the whole prefs dataclass, so routines and the other
        switches sharing the file are preserved untouched.
        """
        prefs = load_prefs(self._path)
        prefs.private_mode = enabled
        save_prefs(self._path, prefs)
        return prefs.private_mode

    def handle(self, text: str, *, allow_machine: bool = True) -> str | None:
        """The reply when ``text`` is a private-mode command, else None.

        Without ``allow_machine`` every command returns None, so the turn
        falls through to conversation exactly like routine commands do for a
        non-owner. The caller never persists this turn: toggling privacy must
        not itself leave a trace in memory.
        """
        command = parse_private_mode_command(text)
        if command is None or not allow_machine:
            return None
        if command.action == "status":
            if self.enabled():
                return (
                    "Modo privado ligado — não estou gravando nada "
                    "na memória nem no diário."
                )
            return "Modo privado desligado — estou gravando normalmente na memória."
        if command.action == "enable":
            if self.enabled():
                return "O modo privado já está ligado — nada está sendo gravado na memória."
            self.set_enabled(True)
            return (
                "Modo privado ligado. Daqui pra frente nada desta conversa vai "
                "pra memória nem pro diário — fica só nesta sessão. Lembretes "
                "e timers que você pedir continuam funcionando."
            )
        if not self.enabled():
            return "O modo privado já está desligado — estou gravando normalmente."
        self.set_enabled(False)
        return (
            "Modo privado desligado. Voltei a gravar na memória; o que foi "
            "dito no privado não foi gravado e não entra retroativamente."
        )
