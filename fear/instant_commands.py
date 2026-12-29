"""Instant local commands: answered on the spot, no model call.

The Jarvis staple of "que horas são?", "aumenta o volume", "abre o Spotify"
should not wait for (or pay for) a model round-trip. Like reminders, briefing
and music, this routes by deterministic clear-intent patterns: the whole
utterance has to be the command, so a question *about* the topic ("como
aumento o volume no Windows?") or a longer sentence falls through to
conversation untouched.

Volume and app launching act on this machine, so the brain only lets the
machine's owner (or a single-user run) use them, exactly like music and
calendar. Volume goes through the same Windows media keys as music — no new
dependency, nothing paid. The keys step about 2% per press and the mute key
only toggles (it cannot report the current state), so an absolute level is
approximate ("volume em 50%" walks down to zero, then back up) and the reply
says so instead of pretending to be exact.

Apps come from a fixed allowlist, launched by known executable names/paths —
never a shell, never text from the utterance. Anything not on the list, not
installed, or not Windows gets a short honest reply instead of a guess.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import unicodedata
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from fear.integrations.music import VK_VOLUME_DOWN, VK_VOLUME_MUTE, VK_VOLUME_UP, press_windows_key

InstantKind = Literal[
    "time", "date", "datetime", "volume_up", "volume_down", "volume_set", "mute", "open_app"
]

# One media-key press moves the Windows volume about 2 percentage points.
_STEP_PERCENT = 2
_FULL_RANGE_PRESSES = 100 // _STEP_PERCENT
_DEFAULT_PRESSES = 5  # "aumenta o volume" ≈ +10%: noticeable, not a jump scare
_SMALL_PRESSES = 2
_BIG_PRESSES = 10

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

_NUMBER_WORDS = {
    "zero": 0,
    "dez": 10,
    "quinze": 15,
    "vinte": 20,
    "vinte e cinco": 25,
    "trinta": 30,
    "quarenta": 40,
    "cinquenta": 50,
    "sessenta": 60,
    "setenta": 70,
    "oitenta": 80,
    "noventa": 90,
    "cem": 100,
}
# Longest first, so "vinte e cinco" wins over "vinte".
_NUMBER = r"(?:\d{1,3}|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")"

# The allowlist: app id -> (spoken label with article, aliases as spoken).
# Aliases are matched accent-folded, like everything else here.
APPS: dict[str, tuple[str, tuple[str, ...]]] = {
    "spotify": ("o Spotify", ("spotify",)),
    "calculator": ("a calculadora", ("calculadora", "calc")),
    "notepad": ("o bloco de notas", ("bloco de notas", "notepad")),
    "explorer": (
        "o explorador de arquivos",
        ("explorador de arquivos", "explorador", "windows explorer"),
    ),
    "browser": ("o navegador", ("navegador", "browser")),
    "vscode": ("o VS Code", ("vs code", "vscode", "visual studio code")),
}
_ALIAS_TO_APP = {alias: app_id for app_id, (_, aliases) in APPS.items() for alias in aliases}
_APP_ALTERNATION = "|".join(
    re.escape(alias) for alias in sorted(_ALIAS_TO_APP, key=len, reverse=True)
)


@dataclass(frozen=True, slots=True)
class InstantCommand:
    """One parsed command. ``presses``/``percent`` size volume moves; ``app``
    is an allowlist id for ``open_app``. ``machine`` marks commands that act
    on this computer (owner-only); time/date answer anyone."""

    kind: InstantKind
    presses: int = 0
    percent: int | None = None
    app: str = ""

    @property
    def machine(self) -> bool:
        return self.kind not in ("time", "date", "datetime")


def _fold(text: str) -> str:
    """Lowercase without accents, so "são"/"põe" match the patterns below."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _normalize(text: str) -> str:
    """The utterance reduced to what the anchored patterns expect.

    Punctuation goes, the "fear," vocative goes, and a polite wrapper
    ("por favor", "pra mim", a leading "pode") goes — what is left must be
    exactly the command, nothing more.
    """
    folded = _fold(text)
    folded = re.sub(r"[.,!?;:]+", " ", folded)
    folded = " ".join(folded.split())
    folded = re.sub(r"^(?:ei\s+)?fear\s+", "", folded)
    folded = re.sub(r"^por favor\s+", "", folded)
    folded = re.sub(r"\s+por favor$", "", folded)
    folded = re.sub(r"\s+(?:pra|para) mim$", "", folded)
    folded = re.sub(r"^(?:pode|consegue|da pra|quero|queria)\s+", "", folded)
    return folded


# Shared with fear/routines.py, whose commands anchor exactly like these.
normalize_utterance = _normalize


_TIME = re.compile(
    r"(?:que|quantas) horas (?:que )?(?:sao|e)(?: agora)?"
    r"|agora (?:que|quantas) horas (?:sao|e)"
    r"|me (?:fala|diz|passa) (?:as|que) horas(?: (?:sao|e))?"
    r"|(?:voce )?sabe que horas (?:sao|e)"
)
_DATE = re.compile(
    r"que dia (?:da semana )?(?:e|eh) hoje(?: mesmo)?"
    r"|hoje (?:e|eh) que dia"
    r"|qual (?:e )?(?:a )?data (?:de )?hoje"
    r"|me (?:fala|diz) (?:a data|que dia (?:e|eh) hoje)"
)
_DATETIME = re.compile(
    r"que dia (?:e|eh) hoje e que horas (?:sao|e)"
    r"|que horas (?:sao|e) e que dia (?:e|eh) hoje"
)
_AMOUNT = r"(?:\s+(um pouco|pouquinho|muito|bastante|mais))?"
_VOLUME_UP = re.compile(
    rf"(?:aumenta|aumentar|sobe|subir|eleva|elevar)(?: ai)?(?: mais)? (?:o )?(?:volume|som){_AMOUNT}"
    r"|mais (?:volume|som)"
    r"|(?:o )?volume (?:pra|para) cima"
)
_VOLUME_DOWN = re.compile(
    rf"(?:diminui|diminuir|abaixa|abaixar|baixa|baixar|reduz|reduzir)(?: ai)?"
    rf"(?: mais)? (?:o )?(?:volume|som){_AMOUNT}"
    r"|menos (?:volume|som)"
    r"|(?:o )?volume (?:pra|para) baixo"
)
_MUTE = re.compile(
    r"mudo"
    r"|(?:deixa|deixar|coloca|colocar|poe|por) (?:o (?:som|volume) )?no mudo"
    r"|(?:muta|mutar|silencia|silenciar)(?: (?:o )?(?:som|volume|pc|computador))?"
)
_UNMUTE = re.compile(
    r"(?:tira|tirar|remove|remover) (?:o )?mudo"
    r"|(?:tira|tirar) do mudo"
    r"|(?:desmuta|desmutar)(?: (?:o )?(?:som|volume|pc|computador))?"
    r"|(?:volta|voltar|retorna|retornar) o som"
    r"|(?:desativa|desativar) o mudo"
)
_VOLUME_SET = re.compile(
    rf"(?:(?:coloca|colocar|poe|por|deixa|deixar|ajusta|ajustar|muda|mudar) )?"
    rf"(?:o )?volume (?:em|no|na|pra|para) ({_NUMBER})(?:\s*(?:%|por cento))?"
)
_VOLUME_EXTREME = re.compile(
    r"(?:(?:coloca|colocar|poe|por|deixa|deixar) )?(?:o )?volume no (maximo|minimo)"
)
_OPEN_APP = re.compile(rf"(?:abre|abrir|inicia|iniciar)(?: ai)? (?:o |a )?({_APP_ALTERNATION})")


def _presses_for(amount: str | None) -> int:
    if amount in ("um pouco", "pouquinho"):
        return _SMALL_PRESSES
    if amount in ("muito", "bastante"):
        return _BIG_PRESSES
    return _DEFAULT_PRESSES


def parse_instant_command(text: str) -> InstantCommand | None:
    """The instant command in ``text``, or None when it is not exactly one.

    Anchored on purpose: extra words ("que horas são em Tóquio?", "abre o
    Spotify e toca uma música") mean conversation, and the model keeps them.
    """
    normalized = _normalize(text)
    if not normalized:
        return None
    if _DATETIME.fullmatch(normalized):
        return InstantCommand("datetime")
    if _TIME.fullmatch(normalized):
        return InstantCommand("time")
    if _DATE.fullmatch(normalized):
        return InstantCommand("date")
    match = _VOLUME_SET.fullmatch(normalized)
    if match:
        token = match.group(1)
        percent = _NUMBER_WORDS[token] if token in _NUMBER_WORDS else int(token)
        return InstantCommand("volume_set", percent=min(percent, 100))
    match = _VOLUME_EXTREME.fullmatch(normalized)
    if match:
        return InstantCommand("volume_set", percent=100 if match.group(1) == "maximo" else 0)
    match = _VOLUME_UP.fullmatch(normalized)
    if match:
        return InstantCommand("volume_up", presses=_presses_for(match.group(1)))
    match = _VOLUME_DOWN.fullmatch(normalized)
    if match:
        return InstantCommand("volume_down", presses=_presses_for(match.group(1)))
    if _MUTE.fullmatch(normalized) or _UNMUTE.fullmatch(normalized):
        # One key, both directions: it toggles, and cannot report its state.
        return InstantCommand("mute")
    match = _OPEN_APP.fullmatch(normalized)
    if match:
        return InstantCommand("open_app", app=_ALIAS_TO_APP[match.group(1)])
    return None


def _clock(moment: datetime) -> str:
    """ "10h04", or "10h" on the hour — how the time is said out loud."""
    if moment.minute == 0:
        return f"{moment.hour}h"
    return f"{moment.hour}h{moment.minute:02d}"


def _time_reply(now: datetime) -> str:
    verb = "é" if now.hour == 1 and now.minute == 0 else "são"
    return f"Agora {verb} {_clock(now)}."


def _date_reply(now: datetime) -> str:
    return (
        f"Hoje é {_WEEKDAYS[now.weekday()]}, {now.day} de {_MONTHS[now.month - 1]} de {now.year}."
    )


def _launch_windows_app(app_id: str) -> bool:
    """Launch one allowlisted app on Windows; False when it is not here."""
    if app_id == "spotify":
        appdata = os.getenv("APPDATA", "")
        exe = Path(appdata) / "Spotify" / "Spotify.exe" if appdata else None
        if exe is not None and exe.is_file():
            subprocess.Popen([str(exe)])
            return True
        # The Store install registers the spotify: protocol instead.
        try:
            os.startfile("spotify:")  # type: ignore[attr-defined]
        except OSError:
            return False
        return True
    if app_id == "vscode":
        roots = [
            (os.getenv("LOCALAPPDATA", ""), ("Programs", "Microsoft VS Code", "Code.exe")),
            (os.getenv("ProgramFiles", ""), ("Microsoft VS Code", "Code.exe")),
        ]
        candidates = [Path(root, *parts) for root, parts in roots if root]
        for exe in candidates:
            if exe.is_file():
                subprocess.Popen([str(exe)])
                return True
        found = shutil.which("code.exe")
        if found:
            subprocess.Popen([found])
            return True
        return False
    exe_name = {"calculator": "calc.exe", "notepad": "notepad.exe", "explorer": "explorer.exe"}[
        app_id
    ]
    found = shutil.which(exe_name)
    if not found:
        return False
    subprocess.Popen([found])
    return True


def launch_app(app_id: str, platform: str = sys.platform) -> bool:
    """Open one allowlisted app; False when it cannot be opened here.

    Fixed executables only — nothing from the utterance reaches a shell.
    The browser and VS Code also work off Windows; the rest are Windows apps.
    """
    if app_id == "browser":
        return bool(webbrowser.open("about:blank"))
    if app_id == "vscode" and platform != "win32":
        found = shutil.which("code")
        if not found:
            return False
        subprocess.Popen([found])
        return True
    if platform != "win32":
        return False
    return _launch_windows_app(app_id)


class InstantLocalCommands:
    """Executes parsed commands; press/launch/clock are injectable for tests."""

    def __init__(
        self,
        press: Callable[[int], None] | None = None,
        launch: Callable[[str], bool] | None = None,
        *,
        platform: str = sys.platform,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._platform = platform
        if press is None and platform == "win32":
            press = press_windows_key
        self._press = press
        self._launch = launch if launch is not None else (lambda app: launch_app(app, platform))
        self._clock = clock or (lambda: datetime.now().astimezone())

    def handle(self, text: str, *, allow_machine: bool = True) -> str | None:
        """The spoken reply when ``text`` is an instant command, else None.

        Machine commands without ``allow_machine`` also return None, so the
        turn falls through to conversation exactly like music/calendar do
        for a non-owner.
        """
        command = parse_instant_command(text)
        if command is None or (command.machine and not allow_machine):
            return None
        if command.kind == "time":
            return _time_reply(self._clock())
        if command.kind == "date":
            return _date_reply(self._clock())
        if command.kind == "datetime":
            now = self._clock()
            return f"{_date_reply(now)} {_time_reply(now)}"
        if command.kind == "open_app":
            return self._open_app(command.app)
        return self._volume(command)

    def open_app(self, app_id: str) -> bool:
        """Open one allowlisted app (routines reuse the same allowlist)."""
        try:
            return bool(self._launch(app_id))
        except Exception:
            return False

    def set_volume_percent(self, percent: int) -> bool:
        """Walk the volume to about ``percent``; False off Windows."""
        if self._press is None:
            return False
        try:
            for _ in range(_FULL_RANGE_PRESSES):
                self._press(VK_VOLUME_DOWN)
            for _ in range(round(min(max(percent, 0), 100) / _STEP_PERCENT)):
                self._press(VK_VOLUME_UP)
        except Exception:
            return False
        return True

    def _volume(self, command: InstantCommand) -> str:
        if self._press is None:
            return "Controle de volume só funciona no Windows por aqui."
        try:
            if command.kind == "mute":
                self._press(VK_VOLUME_MUTE)
                # The key toggles and reports nothing; say exactly that.
                return "Mudo alternado."
            if command.percent is not None:
                # Walk to zero, then back up: each press is about 2%.
                for _ in range(_FULL_RANGE_PRESSES):
                    self._press(VK_VOLUME_DOWN)
                for _ in range(round(command.percent / _STEP_PERCENT)):
                    self._press(VK_VOLUME_UP)
                if command.percent == 100:
                    return "Volume no máximo."
                if command.percent == 0:
                    return "Volume no mínimo."
                return f"Volume em torno de {command.percent}%."
            key = VK_VOLUME_UP if command.kind == "volume_up" else VK_VOLUME_DOWN
            for _ in range(command.presses):
                self._press(key)
        except Exception:
            return "Não consegui mexer no volume agora."
        return "Volume aumentado." if command.kind == "volume_up" else "Volume diminuído."

    def _open_app(self, app_id: str) -> str:
        label = APPS[app_id][0]
        try:
            opened = self._launch(app_id)
        except Exception:
            opened = False
        if opened:
            return f"Abrindo {label}."
        if self._platform != "win32" and app_id not in ("browser", "vscode"):
            return f"Só consigo abrir {label} no Windows."
        return f"Não encontrei {label} neste PC."
