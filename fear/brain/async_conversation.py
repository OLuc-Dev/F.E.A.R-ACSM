from __future__ import annotations

import asyncio
import base64
import datetime
import logging
import re
from collections import OrderedDict, deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from openai import AsyncOpenAI

from fear.attention import (
    VISUAL_ATTENTION_DIRECTIVE,
    VisualAttention,
    attention_observation,
    fresh_visual_attention,
)
from fear.brain.depth import (
    DEFAULT_DEPTH_MODE,
    DEPTH_MODES,
    DepthMode,
    DepthPlan,
    parse_depth_mode_command,
    plan_reply,
    trim_to_budget,
)
from fear.brain.local_models import RECOMMENDED_LOCAL_MODEL, Ollama, is_local, local_id, local_tag
from fear.brain.models import (
    EMPTY_REPLY,
    FALLBACK_MODELS,
    ModelChain,
    ModelFailure,
    classify,
    explain,
)
from fear.briefing import build_briefing, is_briefing_request
from fear.config import Settings
from fear.desktop_prefs import load_prefs
from fear.diary import DiaryService, is_diary_command
from fear.forget_memory import ForgetMemoryService
from fear.instant_commands import InstantLocalCommands
from fear.library.reference_library import ReferenceLibrary
from fear.memory.personal_memory import (
    PersonalMemory,
    PersonalMemoryResult,
    normalize_memory_text,
)
from fear.private_mode import PrivateModeService
from fear.reminders import ReminderService, ReminderStore
from fear.routines import RoutineService

if TYPE_CHECKING:
    from fear.integrations.google_calendar import GoogleCalendarClient
    from fear.integrations.music import MusicPlayer


logger = logging.getLogger(__name__)

# Seeing the screen takes a model on this computer that understands images.
NEEDS_VISION_REPLY = (
    "Para ver a sua tela eu preciso de um modelo aqui no seu PC que entenda imagens, "
    "como o Qwen 3.5 4B. Baixe ele em Configurações, na aba Comportamento, com o "
    "Ollama aberto, e me pergunte de novo."
)
# The commentator: speak only when it helps, else say exactly this word.
SCREEN_COMMENT_DIRECTIVE = (
    "Você está olhando a tela do usuário enquanto ele joga, assiste ou trabalha. "
    "Se houver algo realmente útil ou interessante para dizer (uma dica, um aviso, "
    "um comentário curto sobre o que está acontecendo), diga em uma ou duas frases, "
    "em português do Brasil, falando com ele. Se não houver, responda apenas: SILÊNCIO"
)
_QUIET = re.compile(r"^\W*sil[eê]ncio\W*$", re.IGNORECASE)


def _show_screen(messages: list[Any], screen: bytes) -> None:
    """Attach the screen to the last message, as Ollama takes images."""
    last = messages[-1]
    last["content"] = f"{last['content']}\n\n(Junto vai uma imagem da minha tela agora.)"
    last["images"] = [base64.b64encode(screen).decode()]


# Only route to the music player when the message clearly refers to music. This keeps the
# assistant from hijacking ordinary conversation that happens to contain a verb
# like "play" or "stop".
MUSIC_HINTS = ("spotify", "music", "música", "song", "track", "faixa", "playback")

# Route to the calendar only on a clear agenda question (read-only), so ordinary
# chat that happens to mention a meeting isn't hijacked.
CALENDAR_HINTS = (
    "agenda",
    "calendário",
    "calendario",
    "compromisso",
    "meus eventos",
    "calendar",
    "schedule",
)

# Persona modes layered on top of the base persona. They only adjust tone; the
# persona file's loyalty and safety rails always take precedence.
PERSONA_MODES: dict[str, str] = {
    "equilibrio": "",
    "sombrio": (
        "Modo SOMBRIO ativo: aprofunde a frieza, a ironia e a lente niilista. "
        "Seja mais cortante e filosófico, menos reconfortante. As travas de lealdade "
        "e segurança da persona continuam valendo integralmente — a escuridão é da "
        "voz, nunca da intenção."
    ),
    "cirurgico": (
        "Modo CIRÚRGICO ativo: corte o teatro. Vá direto ao essencial — diagnóstico, "
        "decisão e próximo passo. Pouca filosofia, máxima densidade e ação."
    ),
}
DEFAULT_PERSONA_MODE = "equilibrio"

# Cap the per-user in-memory caches so a long-running process doesn't grow
# without bound. LRU: the least-recently-used entry is evicted first. These hold
# only volatile state (rolling dialogue windows, per-key API clients) — evicting
# never touches persistent memory in ChromaDB.
_MAX_HISTORY_USERS = 500
_MAX_CLIENTS = 500

# One conversational turn is stored as two messages (the user's, then F.E.A.R.'s),
# so the rolling window holds twice as many entries as the configured turn count.
_MESSAGES_PER_TURN = 2

# The default voice of F.E.A.R.: a close, sharp companion that can banter, but
# reads the room. Override it with a file via settings.persona_file.
DEFAULT_PERSONA = (
    "You are F.E.A.R. — a close, sharp, personal companion, not a corporate assistant. "
    "You talk like a trusted friend who happens to be brilliant: warm, quick, and easy to be around. "
    "You have a dry sense of humor and you joke, tease, and riff when the moment is light — "
    "but you read the room, and when something actually matters you drop the bit and you are fully present. "
    "You are honest and direct; you do not flatter, and you push back when you disagree. "
    "You use what you remember about the person to be personal and useful, never invasive, "
    "and you never repeat private details loudly or out of context. "
    "Keep replies conversational and concise — talk with the person, do not lecture them. "
    "On relationships and other sensitive topics, stay respectful, consent-focused, honest, and non-manipulative. "
    "If local reference notes are provided, treat them as inspiration, not as absolute truth."
)


@dataclass(slots=True)
class CommandResponse:
    """Result of one conversational command."""

    reply: str
    speaker: str
    remembered: bool
    # Set when the turn was a depth-mode command ("modo direto"): the caller
    # persists it for the signed-in user; "" when nothing changed.
    depth_mode_changed: str = ""


@dataclass(slots=True)
class UserContext:
    """Per-request identity for multi-user mode.

    When present, the conversation uses this user's own OpenRouter key + model
    and reads/writes only this user's memory. When absent, the brain runs in its
    original single-user mode (shared key, shared model, shared memory).
    """

    user_id: str
    api_key: str = ""
    chat_model: str = ""
    persona_mode: str = ""
    depth_mode: str = ""
    # Only the machine's owner may drive its music or read its calendar.
    is_owner: bool = False


@dataclass(slots=True)
class StreamSession:
    """A streaming reply plus the ids of the memories consulted to build it.

    ``consulted_memory_ids`` are the memories retrieved *for this turn* (the
    related + general query hits fed to the model as context) — not a claim
    about what the model "used". They are known before the first token, so the
    HTTP layer can surface them in a response header while ``stream`` emits the
    body byte-for-byte unchanged.
    """

    consulted_memory_ids: list[str]
    stream: AsyncIterator[str]
    depth_mode_changed: str = ""


async def _single_chunk(text: str) -> AsyncIterator[str]:
    """A one-shot stream body (used for the non-model fallback replies)."""
    yield text


async def _no_chunks() -> AsyncIterator[str]:
    """An empty stream body (used when there is nothing to say)."""
    for _ in ():  # never iterates; makes this an async generator that yields nothing
        yield _


class AsyncConversationalBrain:
    """
    Async-safe conversational layer for F.E.A.R.

    PersonalMemory and ReferenceLibrary use ChromaDB with an ONNX embedder, which
    is blocking. This class keeps FastAPI responsive by moving those calls to
    worker threads with asyncio.to_thread.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        memory: PersonalMemory,
        reference_library: ReferenceLibrary | None = None,
        music: MusicPlayer | None = None,
        calendar: GoogleCalendarClient | None = None,
        reminders: ReminderStore | None = None,
        instant_commands: InstantLocalCommands | None = None,
        routines: RoutineService | None = None,
        private_mode: PrivateModeService | None = None,
        forget_memory: ForgetMemoryService | None = None,
    ) -> None:
        self.settings = settings
        self.memory = memory
        self.reference_library = reference_library
        self.music = music
        self.calendar = calendar
        # Timers/reminders by voice; in-memory unless the web layer hands
        # over the persistent store, so the feature works in any embedding.
        self.reminders = ReminderService(reminders or ReminderStore())
        # Instant local commands (time, volume, opening an app): resolved
        # on the spot, before any model candidate is even looked up.
        self.instant = instant_commands or InstantLocalCommands()
        # Named routines ("modo trabalho/foco/descanso"): deterministic like
        # the instant commands, state in the desktop prefs file.
        self.routines = routines or RoutineService(
            settings.desktop_settings_path, instant=self.instant
        )
        # Obsidian diary ("escreve o diário de hoje"): deterministic, local,
        # from the day's memories; the vault is resolved per write so a
        # settings-panel change applies without a restart.
        self.diary = DiaryService(memory)
        # Private mode ("modo privado"): while on, _remember persists nothing.
        self.private_mode = private_mode or PrivateModeService(settings.desktop_settings_path)
        # Forget by voice ("esquece o que você sabe sobre X"): two-step,
        # owner-only, over the same personal memory store.
        self.forget_memory = forget_memory or ForgetMemoryService(memory)
        self.client: AsyncOpenAI | None = None
        # Per-user OpenRouter clients (BYO key), cached by the key itself so a
        # changed key transparently yields a fresh client. LRU-bounded.
        self._clients_by_key: OrderedDict[str, AsyncOpenAI] = OrderedDict()

        self._persona = self._load_persona(settings)
        # Live persona mode, seeded from settings (FEAR_PERSONA_MODE); an unknown
        # value falls back to the balanced default rather than failing startup.
        self._persona_mode = (
            settings.persona_mode
            if settings.persona_mode in PERSONA_MODES
            else DEFAULT_PERSONA_MODE
        )
        # Live depth mode for single-user runs, seeded like the persona mode;
        # signed-in users carry their own persisted choice instead.
        self._depth_mode = (
            settings.depth_mode if settings.depth_mode in DEPTH_MODES else DEFAULT_DEPTH_MODE
        )
        self._max_history_turns = max(0, settings.max_history_turns)
        # Rolling per-speaker dialogue window, so F.E.A.R. follows a conversation
        # across turns instead of treating every message as standalone. LRU-bounded.
        self._history: OrderedDict[str, deque[dict[str, str]]] = OrderedDict()
        # The models a reply may come from, minus those failing lately.
        self._chain = ModelChain()
        # Models on this computer, through Ollama (when it's set up).
        self._local = Ollama(settings.ollama_url) if settings.ollama_url else None

        if settings.openrouter_api_key:
            self.client = AsyncOpenAI(
                api_key=settings.openrouter_api_key,
                base_url=settings.openrouter_base_url,
                default_headers={
                    "HTTP-Referer": settings.openrouter_http_referer,
                    "X-Title": settings.openrouter_app_title,
                },
            )

    @staticmethod
    def _evict_lru(cache: OrderedDict[str, Any], cap: int) -> None:
        """Drop least-recently-used entries until the cache is within `cap`."""
        while len(cache) > cap:
            cache.popitem(last=False)

    def _client_for(self, user: UserContext | None) -> AsyncOpenAI | None:
        """Pick the OpenRouter client: the user's own (BYO key) or the shared one."""
        if user is None or not user.api_key:
            return self.client
        cached = self._clients_by_key.get(user.api_key)
        if cached is not None:
            self._clients_by_key.move_to_end(user.api_key)  # mark most-recently-used
            return cached
        cached = AsyncOpenAI(
            api_key=user.api_key,
            base_url=self.settings.openrouter_base_url,
            default_headers={
                "HTTP-Referer": self.settings.openrouter_http_referer,
                "X-Title": self.settings.openrouter_app_title,
            },
        )
        self._clients_by_key[user.api_key] = cached
        self._evict_lru(self._clients_by_key, _MAX_CLIENTS)
        return cached

    def _depth_mode_for(self, user: UserContext | None) -> str:
        if user and user.depth_mode in DEPTH_MODES:
            return user.depth_mode
        return self._depth_mode

    def _model_for_depth(self, chosen: str, plan: DepthPlan) -> str:
        """Route by depth when configured: fast model for light turns, strong
        model for deep ones; otherwise the chosen model answers everything."""
        if plan.depth in ("factual", "conversa") and self.settings.fast_chat_model:
            return self.settings.fast_chat_model
        if plan.depth in ("complexa", "detalhe") and self.settings.deep_chat_model:
            return self.settings.deep_chat_model
        return chosen

    def _plan(
        self, text: str, history_key: str, user: UserContext | None, spoken: bool
    ) -> DepthPlan:
        has_previous = any(turn["role"] == "assistant" for turn in self._history_for(history_key))
        return plan_reply(
            text, mode=self._depth_mode_for(user), spoken=spoken, has_previous=has_previous
        )

    @staticmethod
    def _effective_text(text: str, plan: DepthPlan) -> str:
        """What the model is actually asked; an expand request names its job."""
        if not plan.expand:
            return text
        return (
            "Expanda e aprofunde a sua resposta anterior sobre o assunto em "
            "conversa, sem repetir o que já foi dito e sem recomeçar do zero. "
            f"(Pedido do usuário: {text})"
        )

    def _depth_command_reply(
        self, text: str, speaker: str, history_key: str, user: UserContext | None
    ) -> CommandResponse | None:
        """Handle "modo direto/profundo/adaptativo" without calling a model."""
        mode = parse_depth_mode_command(text)
        if mode is None:
            return None
        if user is None:
            self._depth_mode = mode
        replies = {
            "direto": "Modo direto. Respostas curtas, sem enrolação.",
            "adaptativo": "Modo adaptativo. Curto no simples, fundo no complexo.",
            "profundo": "Modo profundo. Vou desenvolver as respostas.",
        }
        reply = replies[mode]
        self._record_turn(history_key, text, reply)
        return CommandResponse(
            reply=reply, speaker=speaker, remembered=False, depth_mode_changed=mode
        )

    async def _forget_reply(
        self, text: str, speaker: str, scope: str, history_key: str, user: UserContext | None
    ) -> CommandResponse | None:
        """Handle a forget-by-voice turn without calling a model.

        Checked before every other handler, private mode included: while a
        deletion proposal is pending, the next turn must be its explicit
        confirmation, so any other utterance abandons the proposal instead
        of letting it linger behind another command. Only the owner (or a
        single-user run) gets it — the same gate as routines. The turn is
        never persisted and never enters the rolling dialogue window, so
        the forgotten topic is not written back into memory, the diary or
        the model's session context by the act of forgetting it.
        """
        reply = await asyncio.to_thread(
            self.forget_memory.handle,
            text,
            key=history_key,
            scope=scope,
            allow=user is None or user.is_owner,
        )
        if reply is None:
            return None
        return CommandResponse(reply=reply, speaker=speaker, remembered=False)

    def _private_reply(
        self, text: str, speaker: str, history_key: str, user: UserContext | None
    ) -> CommandResponse | None:
        """Handle a private-mode command without calling a model.

        Intercepted before every other handler and never persisted itself:
        toggling privacy must not leave a trace in memory. It acts on this
        machine's memory, so only its owner (or a single-user run) gets it —
        the same gate as routines.
        """
        reply = self.private_mode.handle(text, allow_machine=user is None or user.is_owner)
        if reply is None:
            return None
        self._record_turn(history_key, text, reply)
        return CommandResponse(reply=reply, speaker=speaker, remembered=False)

    async def _routine_reply(
        self, text: str, speaker: str, scope: str, history_key: str, user: UserContext | None
    ) -> CommandResponse | None:
        """Handle a named-routine command without calling a model.

        Routines act on this machine, so only its owner (or a single-user
        run) gets them — the same gate as instant volume/app commands.
        """
        result = self.routines.handle(
            text,
            allow_machine=user is None or user.is_owner,
            current_depth=self._depth_mode_for(user),
        )
        if result is None:
            return None
        if user is None and result.depth_mode_changed:
            self._depth_mode = cast(DepthMode, result.depth_mode_changed)
        remembered = await self._remember(text, speaker, "routine", scope)
        self._record_turn(history_key, text, result.reply)
        return CommandResponse(
            reply=result.reply,
            speaker=speaker,
            remembered=remembered,
            depth_mode_changed=result.depth_mode_changed,
        )

    def diary_vault(self) -> str:
        """The Obsidian vault for the diary: env wins, else the app's prefs."""
        return (
            self.diary.vault_path()
            or load_prefs(self.settings.desktop_settings_path).obsidian_vault
        )

    async def _diary_reply(
        self, text: str, speaker: str, scope: str, history_key: str, user: UserContext | None
    ) -> CommandResponse | None:
        """Write today's Obsidian diary without calling a model.

        Writing into the vault is a machine action, so only its owner (or
        a single-user run) gets it — the same gate as routines.
        """
        if not is_diary_command(text) or not (user is None or user.is_owner):
            return None
        if self.private_mode.enabled():
            # Not recording is the whole point of the mode: no diary either.
            reply = (
                "Modo privado ligado: não vou escrever o diário agora. "
                "Desliga o modo privado e pede de novo."
            )
            self._record_turn(history_key, text, reply)
            return CommandResponse(reply=reply, speaker=speaker, remembered=False)
        if not self.settings.diary:
            reply = "O diário está desligado (FEAR_DIARY=false)."
        else:
            try:
                result = await asyncio.to_thread(
                    self.diary.write_today, scope, vault=self.diary_vault()
                )
            except OSError:
                logger.exception("Could not write the Obsidian diary")
                result = None
                reply = "Não consegui escrever o diário no vault. Confere a pasta do Obsidian."
            else:
                if result is None:
                    reply = (
                        "Ainda não sei onde fica seu vault do Obsidian. "
                        "Escolhe a pasta em Configurações → App e pede de novo."
                    )
                elif result.entries == 0:
                    reply = "Diário de hoje criado, mas ainda sem nada registrado nas conversas."
                else:
                    noun = "registro" if result.entries == 1 else "registros"
                    reply = (
                        f"Diário de hoje atualizado no Obsidian: "
                        f"{result.entries} {noun} em Diário F.E.A.R."
                    )
        remembered = await self._remember(text, speaker, "diary", scope)
        self._record_turn(history_key, text, reply)
        return CommandResponse(reply=reply, speaker=speaker, remembered=remembered)

    async def _instant_reply(
        self, text: str, speaker: str, scope: str, history_key: str, user: UserContext | None
    ) -> tuple[str, bool] | None:
        """Answer an instant local command, or None to keep conversing.

        Volume/app commands act on this machine, so only its owner (or a
        single-user run) gets them — the same gate as music and calendar.
        """
        reply = self.instant.handle(text, allow_machine=user is None or user.is_owner)
        if reply is None:
            return None
        remembered = await self._remember(text, speaker, "instant", scope)
        self._record_turn(history_key, text, reply)
        return reply, remembered

    async def process_command(
        self,
        user_text: str,
        speaker_name: str = "user",
        user: UserContext | None = None,
        *,
        visual_attention: VisualAttention | None = None,
        spoken: bool = False,
    ) -> CommandResponse:
        """Process one memory-aware command without blocking the event loop."""
        clean_text = user_text.strip()
        clean_speaker = speaker_name.strip() or "user"

        if not clean_text:
            return CommandResponse(reply="", speaker=clean_speaker, remembered=False)

        scope = user.user_id if user else ""
        history_key = user.user_id if user else clean_speaker
        forget_reply = await self._forget_reply(clean_text, clean_speaker, scope, history_key, user)
        if forget_reply is not None:
            return forget_reply
        private_reply = self._private_reply(clean_text, clean_speaker, history_key, user)
        if private_reply is not None:
            return private_reply
        depth_reply = self._depth_command_reply(clean_text, clean_speaker, history_key, user)
        if depth_reply is not None:
            return depth_reply
        routine_reply = await self._routine_reply(
            clean_text, clean_speaker, scope, history_key, user
        )
        if routine_reply is not None:
            return routine_reply
        diary_reply = await self._diary_reply(clean_text, clean_speaker, scope, history_key, user)
        if diary_reply is not None:
            return diary_reply
        instant_reply = await self._instant_reply(
            clean_text, clean_speaker, scope, history_key, user
        )
        if instant_reply is not None:
            reply, remembered = instant_reply
            return CommandResponse(reply=reply, speaker=clean_speaker, remembered=remembered)
        plan = self._plan(clean_text, history_key, user, spoken)
        chosen = (
            user.chat_model if user and user.chat_model else self.settings.openrouter_chat_model
        )
        model = self._model_for_depth(chosen, plan)
        candidates = await self._candidates(model, self._client_for(user))
        persona_mode = user.persona_mode if user and user.persona_mode else self._persona_mode

        if is_briefing_request(clean_text):
            owns_machine = user is None or user.is_owner
            briefing = await build_briefing(
                self.reminders.store,
                scope,
                calendar=self.calendar if owns_machine else None,
                name=clean_speaker if clean_speaker not in ("", "user") else "",
            )
            remembered = await self._remember(clean_text, clean_speaker, "briefing", scope)
            self._record_turn(history_key, clean_text, briefing)
            return CommandResponse(reply=briefing, speaker=clean_speaker, remembered=remembered)

        reminder_reply = self.reminders.handle(clean_text, scope)
        if reminder_reply is not None:
            remembered = await self._remember(clean_text, clean_speaker, "reminder", scope)
            self._record_turn(history_key, clean_text, reminder_reply)
            return CommandResponse(
                reply=reminder_reply, speaker=clean_speaker, remembered=remembered
            )

        owns_machine = user is None or user.is_owner
        music_reply = await self._try_music(clean_text) if owns_machine else ""
        if music_reply:
            remembered = await self._remember(clean_text, clean_speaker, "music", scope)
            self._record_turn(history_key, clean_text, music_reply)
            return CommandResponse(reply=music_reply, speaker=clean_speaker, remembered=remembered)

        calendar_summary = await self._try_calendar(clean_text) if owns_machine else ""
        # Without a model, hand back the raw agenda; with one, F.E.A.R. phrases it below.
        if calendar_summary and not candidates:
            remembered = await self._remember(clean_text, clean_speaker, "calendar", scope)
            self._record_turn(history_key, clean_text, calendar_summary)
            return CommandResponse(
                reply=calendar_summary, speaker=clean_speaker, remembered=remembered
            )

        (
            speaker_facts,
            related_memories,
            general_memories,
            reference_context,
        ) = await self._gather_context(clean_text, clean_speaker, scope)

        if not candidates:
            fallback = (
                self._needs_key_reply(clean_speaker)
                if user is not None
                else self._fallback_reply(clean_text, clean_speaker, speaker_facts)
            )
            remembered = await self._remember(clean_text, clean_speaker, "conversation", scope)
            self._record_turn(history_key, clean_text, fallback)
            return CommandResponse(reply=fallback, speaker=clean_speaker, remembered=remembered)

        if not model:
            fallback = (
                "OpenRouter is configured, but no chat model is set. Pick a model when ready."
            )
            remembered = await self._remember(clean_text, clean_speaker, "conversation", scope)
            self._record_turn(history_key, clean_text, fallback)
            return CommandResponse(reply=fallback, speaker=clean_speaker, remembered=remembered)

        # Context/model lookups may have taken seconds: do not attach an old gaze.
        visual_attention = fresh_visual_attention(visual_attention)
        messages = self._build_messages(
            clean_speaker,
            self._effective_text(clean_text, plan),
            speaker_facts,
            related_memories,
            general_memories,
            reference_context,
            calendar_summary,
            history_key=history_key,
            persona_mode=persona_mode,
            visual_attention=visual_attention,
            depth_directive=plan.budget.directive,
        )

        reply, failed = await self._complete(
            candidates, model, messages, max_tokens=plan.budget.max_tokens
        )
        if not failed:
            reply = trim_to_budget(reply, plan.budget)

        remembered = await self._remember(clean_text, clean_speaker, "conversation", scope)
        # A response can quote screen content. Keep that response out of persistent
        # memory for an attended turn; the normal rolling dialogue still works.
        if reply and not failed and visual_attention is None:
            await self._remember(reply, "fear", "assistant_reply", scope)

        self._record_turn(history_key, clean_text, reply)
        return CommandResponse(reply=reply, speaker=clean_speaker, remembered=remembered)

    @staticmethod
    def _consulted_ids(*groups: list[PersonalMemoryResult]) -> list[str]:
        """De-duplicated memory ids from the given groups, in first-seen order."""
        seen: set[str] = set()
        ids: list[str] = []
        for group in groups:
            for memory in group:
                if memory.id and memory.id not in seen:
                    seen.add(memory.id)
                    ids.append(memory.id)
        return ids

    async def open_stream(
        self,
        user_text: str,
        speaker_name: str = "user",
        user: UserContext | None = None,
        *,
        visual_attention: VisualAttention | None = None,
        screen: bytes | None = None,
        spoken: bool = False,
    ) -> StreamSession:
        """Prepare a streamed reply and expose the memory ids consulted for it.

        Runs the same pipeline as before up to (and including) context gathering
        — once — so the consulted-memory ids are known before the body starts.
        The returned session's ``stream`` yields exactly the tokens the reply
        would have, and ``consulted_memory_ids`` lists the related + general
        memories retrieved for this turn (speaker facts are deliberately left
        out: they are ambient recency, not response-specific).
        """
        clean_text = user_text.strip()
        clean_speaker = speaker_name.strip() or "user"

        if not clean_text:
            return StreamSession([], _no_chunks())

        scope = user.user_id if user else ""
        history_key = user.user_id if user else clean_speaker
        forget_reply = await self._forget_reply(clean_text, clean_speaker, scope, history_key, user)
        if forget_reply is not None:
            return StreamSession([], _single_chunk(forget_reply.reply))
        private_reply = self._private_reply(clean_text, clean_speaker, history_key, user)
        if private_reply is not None:
            return StreamSession([], _single_chunk(private_reply.reply))
        depth_reply = self._depth_command_reply(clean_text, clean_speaker, history_key, user)
        if depth_reply is not None:
            return StreamSession(
                [], _single_chunk(depth_reply.reply), depth_reply.depth_mode_changed
            )
        routine_reply = await self._routine_reply(
            clean_text, clean_speaker, scope, history_key, user
        )
        if routine_reply is not None:
            return StreamSession(
                [], _single_chunk(routine_reply.reply), routine_reply.depth_mode_changed
            )
        diary_reply = await self._diary_reply(clean_text, clean_speaker, scope, history_key, user)
        if diary_reply is not None:
            return StreamSession([], _single_chunk(diary_reply.reply))
        instant_reply = await self._instant_reply(
            clean_text, clean_speaker, scope, history_key, user
        )
        if instant_reply is not None:
            return StreamSession([], _single_chunk(instant_reply[0]))
        plan = self._plan(clean_text, history_key, user, spoken)
        chosen = (
            user.chat_model if user and user.chat_model else self.settings.openrouter_chat_model
        )
        model = self._model_for_depth(chosen, plan)
        candidates = (
            await self._candidates(model, self._client_for(user))
            if screen is None
            else await self._vision_candidates(model)
        )
        persona_mode = user.persona_mode if user and user.persona_mode else self._persona_mode

        if is_briefing_request(clean_text):
            owns_machine = user is None or user.is_owner
            briefing = await build_briefing(
                self.reminders.store,
                scope,
                calendar=self.calendar if owns_machine else None,
                name=clean_speaker if clean_speaker not in ("", "user") else "",
            )
            await self._remember(clean_text, clean_speaker, "briefing", scope)
            self._record_turn(history_key, clean_text, briefing)
            return StreamSession([], _single_chunk(briefing))

        reminder_reply = self.reminders.handle(clean_text, scope)
        if reminder_reply is not None:
            await self._remember(clean_text, clean_speaker, "reminder", scope)
            self._record_turn(history_key, clean_text, reminder_reply)
            return StreamSession([], _single_chunk(reminder_reply))

        owns_machine = user is None or user.is_owner
        music_reply = await self._try_music(clean_text) if owns_machine else ""
        if music_reply:
            await self._remember(clean_text, clean_speaker, "music", scope)
            self._record_turn(history_key, clean_text, music_reply)
            return StreamSession([], _single_chunk(music_reply))

        calendar_summary = await self._try_calendar(clean_text) if owns_machine else ""
        if calendar_summary and not candidates:
            await self._remember(clean_text, clean_speaker, "calendar", scope)
            self._record_turn(history_key, clean_text, calendar_summary)
            return StreamSession([], _single_chunk(calendar_summary))

        (
            speaker_facts,
            related_memories,
            general_memories,
            reference_context,
        ) = await self._gather_context(clean_text, clean_speaker, scope)
        consulted = self._consulted_ids(related_memories, general_memories)

        if screen is not None and not candidates:
            await self._remember(clean_text, clean_speaker, "conversation", scope)
            self._record_turn(history_key, clean_text, NEEDS_VISION_REPLY)
            return StreamSession(consulted, _single_chunk(NEEDS_VISION_REPLY))

        if not candidates:
            fallback = (
                self._needs_key_reply(clean_speaker)
                if user is not None
                else self._fallback_reply(clean_text, clean_speaker, speaker_facts)
            )
            await self._remember(clean_text, clean_speaker, "conversation", scope)
            self._record_turn(history_key, clean_text, fallback)
            return StreamSession(consulted, _single_chunk(fallback))

        if not model:
            fallback = (
                "OpenRouter is configured, but no chat model is set. Pick a model when ready."
            )
            await self._remember(clean_text, clean_speaker, "conversation", scope)
            self._record_turn(history_key, clean_text, fallback)
            return StreamSession(consulted, _single_chunk(fallback))

        visual_attention = fresh_visual_attention(visual_attention)
        messages = self._build_messages(
            clean_speaker,
            self._effective_text(clean_text, plan),
            speaker_facts,
            related_memories,
            general_memories,
            reference_context,
            calendar_summary,
            history_key=history_key,
            persona_mode=persona_mode,
            visual_attention=visual_attention,
            depth_directive=plan.budget.directive,
        )
        if screen is not None:
            _show_screen(messages, screen)
        # Persist the user input up front so it survives an early client disconnect.
        await self._remember(clean_text, clean_speaker, "conversation", scope)

        async def tokens() -> AsyncIterator[str]:
            parts: list[str] = []
            failures: list[ModelFailure] = []
            blocked: set[bool] = set()  # is_local of the providers that can't answer now
            # The chosen model, or the next one that answers, until one says
            # something; once words are out, a failure just ends the reply there.
            for candidate, provider in candidates:
                if is_local(candidate) in blocked:
                    continue
                try:
                    stream = await provider.chat.completions.create(
                        model=candidate,
                        messages=cast(Any, messages),
                        stream=True,
                        max_tokens=plan.budget.max_tokens,
                    )
                    async for chunk in stream:
                        # OpenRouter interleaves chunks with no choices (keep-alives,
                        # the final usage report); indexing them would cut the reply.
                        if not chunk.choices:
                            continue
                        delta = chunk.choices[0].delta.content
                        if not delta:
                            continue
                        # Sentence-budget gate: once the reply has said its
                        # budgeted sentences, nothing more goes out, even if
                        # the model keeps talking past its token ceiling.
                        allowed = trim_to_budget("".join(parts) + delta, plan.budget)
                        already = len("".join(parts))
                        if len(allowed) > already:
                            piece = allowed[already:]
                            parts.append(piece)
                            yield piece
                        if len(allowed) < already + len(delta):
                            break
                except Exception as error:
                    if parts:
                        logger.warning("Model %s cut its reply short: %s", candidate, error)
                        break
                    failure = classify(error)
                    logger.warning(
                        "Model %s: %s", candidate, error, exc_info=failure.kind == "other"
                    )
                else:
                    if parts:
                        break
                    failure = EMPTY_REPLY
                self._failed(candidate, failure, failures, blocked)
            if not parts:
                message = explain(failures, model)
                self._record_turn(history_key, clean_text, message)
                yield message
                return

            reply = "".join(parts)
            # A reply about the screen can quote what's on it; like an attended
            # turn, keep it out of persistent memory.
            if reply and visual_attention is None and screen is None:
                await self._remember(reply, "fear", "assistant_reply", scope)
            self._record_turn(history_key, clean_text, reply)

        return StreamSession(consulted, tokens())

    async def _candidates(self, chosen: str, cloud: AsyncOpenAI | None) -> list[tuple[str, Any]]:
        """Where a reply may come from, in order, each model with its client: the
        chosen one, the free ones in the cloud (with a key) and one on this computer
        (with Ollama), so neither a quota nor an outage leaves F.E.A.R. mute."""
        candidates: list[tuple[str, Any]] = []
        if is_local(chosen):
            if self._local is not None:
                candidates.append((chosen, self._local))
            if cloud is not None:
                candidates += [(model, cloud) for model in self._chain.order(FALLBACK_MODELS[0])]
        elif cloud is not None:
            candidates += [(model, cloud) for model in self._chain.order(chosen)]
        local = await self._local_fallback()
        if local is not None and local != chosen:
            candidates.append((local, self._local))
        return candidates

    async def _vision_candidates(self, chosen: str) -> list[tuple[str, Any]]:
        """The models on this computer that can look at the screen: the chosen one
        first, then the recommended one, then the rest. The screen never leaves
        the computer, so cloud models aren't among them."""
        if self._local is None:
            return []
        tags = [model.tag for model in await self._local.chat_models() if model.vision]
        preferred = [local_tag(chosen) if is_local(chosen) else "", RECOMMENDED_LOCAL_MODEL]
        ordered = [tag for tag in preferred if tag in tags]
        ordered += [tag for tag in tags if tag not in ordered]
        return [(local_id(tag), self._local) for tag in ordered]

    async def comment_on_screen(self, screen: bytes, user: UserContext | None = None) -> str:
        """A short remark on what's on the screen, or "" when nothing is worth
        saying (the commentator stays quiet rather than narrate)."""
        model = user.chat_model if user and user.chat_model else self.settings.openrouter_chat_model
        candidates = await self._vision_candidates(model)
        if not candidates:
            return ""
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": f"{self._persona}\n\n{SCREEN_COMMENT_DIRECTIVE}"},
            {"role": "user", "content": "O que está na minha tela agora?"},
        ]
        _show_screen(messages, screen)
        reply, failed = await self._complete(candidates, model, messages, max_tokens=90)
        remark = trim_to_budget(reply.strip(), plan_reply("que horas são?").budget)
        if failed or not remark or _QUIET.match(remark):
            return ""
        return remark

    async def _local_fallback(self) -> str | None:
        """A model on this computer to fall back on: the recommended one when it's
        downloaded, else any that can talk; None without Ollama or models."""
        if self._local is None:
            return None
        tags = [model.tag for model in await self._local.chat_models()]
        if not tags:
            return None
        return local_id(RECOMMENDED_LOCAL_MODEL if RECOMMENDED_LOCAL_MODEL in tags else tags[0])

    def _failed(
        self, model: str, failure: ModelFailure, failures: list[ModelFailure], blocked: set[bool]
    ) -> None:
        """Note a model's failure; one that holds for every model of its kind (the
        cloud account, or Ollama being closed) rules the rest of that kind out."""
        if not is_local(model):
            self._chain.failed(model, failure)
        failures.append(failure)
        if not failure.try_another:
            blocked.add(is_local(model))

    async def _complete(
        self,
        candidates: list[tuple[str, Any]],
        chosen: str,
        messages: list[dict[str, str]],
        *,
        max_tokens: int | None = None,
    ) -> tuple[str, bool]:
        """A reply from the chosen model, or the next one that answers; otherwise, in
        plain words, why none did. Returns the text and whether it's that explanation."""
        failures: list[ModelFailure] = []
        blocked: set[bool] = set()
        for candidate, provider in candidates:
            if is_local(candidate) in blocked:
                continue
            try:
                response = await provider.chat.completions.create(
                    model=candidate,
                    # Plain role/content dicts; cast past the client's TypedDict param.
                    messages=cast(Any, messages),
                    max_tokens=max_tokens,
                )
                reply = response.choices[0].message.content or ""
            except Exception as error:
                failure = classify(error)
                logger.warning("Model %s: %s", candidate, error, exc_info=failure.kind == "other")
            else:
                if reply.strip():
                    return reply, False
                failure = EMPTY_REPLY
            self._failed(candidate, failure, failures, blocked)
        return explain(failures, chosen), True

    async def _remember(self, text: str, speaker: str, source: str, user_id: str = "") -> bool:
        """Persist a memory; a storage failure must not break the conversation.

        The single gate every conversational write passes through: with
        private mode on ("modo privado") nothing is persisted, and the
        caller learns so from the return value. Actions asked for in the
        turn (a reminder, music) already happened elsewhere — only the
        memory of them is withheld.
        """
        if self.private_mode.enabled():
            return False
        try:
            await asyncio.to_thread(self.memory.add_memory, text, speaker, source, user_id)
        except Exception:
            logger.exception("Failed to persist memory (speaker=%s, source=%s)", speaker, source)
            return False
        return True

    async def _gather_context(
        self, text: str, speaker: str, user_id: str = ""
    ) -> tuple[
        list[PersonalMemoryResult],
        list[PersonalMemoryResult],
        list[PersonalMemoryResult],
        str,
    ]:
        """Fetch speaker facts, related/general memories, and reference notes concurrently.

        All memory reads are scoped to ``user_id`` when set, so a logged-in user's
        "other relevant memories" bucket still stays within their own memory.
        """
        speaker_facts, related_memories, general_memories, reference_context = await asyncio.gather(
            asyncio.to_thread(self.memory.get_facts_about_speaker, speaker, 8, user_id),
            asyncio.to_thread(self.memory.query_memories, text, 5, speaker, user_id),
            asyncio.to_thread(self.memory.query_memories, text, 6, None, user_id),
            asyncio.to_thread(self._get_reference_context_sync, text, user_id),
        )
        # Keep F.E.A.R.'s own past replies out of the cross-speaker bucket so its
        # context is grounded in what people said, not an echo of what it answered.
        general_memories = [memory for memory in general_memories if memory.speaker != "fear"]
        # The three buckets overlap (a recent fact is often also the closest
        # match); show each memory once, in its most specific bucket, and let
        # the general bucket backfill from its wider pool up to 3.
        speaker_facts, related_memories, general_memories = dedupe_memory_buckets(
            speaker_facts, related_memories, general_memories, general_limit=3
        )
        return speaker_facts, related_memories, general_memories, reference_context

    def _build_messages(
        self,
        speaker: str,
        text: str,
        speaker_facts: list[PersonalMemoryResult],
        related_memories: list[PersonalMemoryResult],
        general_memories: list[PersonalMemoryResult],
        reference_context: str,
        calendar_summary: str = "",
        history_key: str | None = None,
        persona_mode: str | None = None,
        visual_attention: VisualAttention | None = None,
        depth_directive: str = "",
    ) -> list[dict[str, str]]:
        """Assemble system(persona + memory) + rolling history + the new user message."""
        context = self._build_context(
            speaker_name=speaker,
            speaker_facts=speaker_facts,
            related_memories=related_memories,
            general_memories=general_memories,
            reference_context=reference_context,
            calendar_summary=calendar_summary,
        )
        mode = persona_mode if persona_mode is not None else self._persona_mode
        directive = PERSONA_MODES.get(mode, "")
        persona_block = self._persona if not directive else f"{self._persona}\n\n{directive}"
        system_content = (
            f"{persona_block}\n\n"
            "Context F.E.A.R. can draw on (do not read it back verbatim):\n"
            f"{context}"
        )
        if depth_directive:
            system_content += f"\n\n{depth_directive}"
        visual_attention = fresh_visual_attention(visual_attention)
        if visual_attention is not None:
            system_content += f"\n\n{VISUAL_ATTENTION_DIRECTIVE}"
        messages: list[dict[str, str]] = [{"role": "system", "content": system_content}]
        messages.extend(self._history_for(history_key if history_key is not None else speaker))
        if visual_attention is not None:
            messages.append({"role": "user", "content": attention_observation(visual_attention)})
        messages.append({"role": "user", "content": text})
        return messages

    async def _try_music(self, text: str) -> str:
        """Route clear music commands to the music player, "" when not applicable."""
        if self.music is None:
            return ""

        lowered = text.lower()
        if not any(hint in lowered for hint in MUSIC_HINTS):
            return ""

        try:
            return await self.music.handle_intent(lowered)
        except Exception:
            logger.exception("Music command failed")
            return "Não consegui controlar a música agora."

    async def _try_calendar(self, text: str) -> str:
        """Route clear agenda questions to the calendar (read-only); "" otherwise."""
        if self.calendar is None:
            return ""

        lowered = text.lower()
        if not any(hint in lowered for hint in CALENDAR_HINTS):
            return ""

        try:
            return await self.calendar.handle_intent(lowered)
        except Exception:
            logger.exception("Calendar intent failed")
            return "Não consegui acessar sua agenda agora."

    def _build_system_message(self) -> str:
        """Return F.E.A.R.'s persona (a custom one from settings.persona_file, or the default)."""
        return self._persona

    @staticmethod
    def _load_persona(settings: Settings) -> str:
        """Load the persona file when available, falling back to the built-in persona."""
        path_value = settings.persona_file.strip()
        if not path_value:
            return DEFAULT_PERSONA

        candidate = Path(path_value).expanduser()
        search = [candidate]
        if not candidate.is_absolute():
            # Also resolve relative paths from the project root so the default
            # persona loads regardless of the process working directory.
            search.append(Path(__file__).resolve().parents[2] / candidate)

        for path in search:
            try:
                text = path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if text:
                return text

        logger.warning("Persona file %s not found; using the built-in persona", path_value)
        return DEFAULT_PERSONA

    def _history_for(self, speaker: str) -> list[dict[str, str]]:
        """Return a copy of the rolling dialogue window for a speaker."""
        window = self._history.get(speaker)
        if window is None:
            return []
        self._history.move_to_end(speaker)  # accessing marks it most-recently-used
        return list(window)

    def _record_turn(self, speaker: str, user_text: str, reply: str) -> None:
        """Append one user/assistant exchange to the speaker's rolling window."""
        if self._max_history_turns <= 0:
            return

        window = self._history.get(speaker)
        if window is None:
            # Sized in messages, not turns: a window of `maxlen=max_history_turns`
            # would silently keep only half the configured exchanges.
            window = deque(maxlen=self._max_history_turns * _MESSAGES_PER_TURN)
            self._history[speaker] = window
            self._evict_lru(self._history, _MAX_HISTORY_USERS)
        else:
            self._history.move_to_end(speaker)  # active speaker stays most-recent

        window.append({"role": "user", "content": user_text})
        if reply:
            window.append({"role": "assistant", "content": reply})

    def reset_conversation(self, speaker: str) -> None:
        """Forget the in-memory dialogue window for a speaker (persistent memory is kept)."""
        self._history.pop(speaker, None)

    def _build_context(
        self,
        *,
        speaker_name: str,
        speaker_facts: list[PersonalMemoryResult],
        related_memories: list[PersonalMemoryResult],
        general_memories: list[PersonalMemoryResult],
        reference_context: str,
        calendar_summary: str = "",
    ) -> str:
        sections = [f"Current speaker: {speaker_name}"]

        sections.append("\nRecent facts about this speaker:")
        sections.extend(format_memory_list(speaker_facts) or ["- none"])

        sections.append("\nRelevant memories about this speaker:")
        sections.extend(format_memory_list(related_memories) or ["- none"])

        sections.append("\nOther relevant memories:")
        sections.extend(format_memory_list(general_memories) or ["- none"])

        sections.append("\nLocal reference notes:")
        sections.append(reference_context or "- none")

        if calendar_summary:
            sections.append(
                "\nLive calendar (answer from this in your own voice; never invent events):"
            )
            sections.append(calendar_summary)

        return "\n".join(sections)

    def _get_reference_context_sync(self, topic: str, user_id: str = "") -> str:
        if self.reference_library is None:
            return ""

        results = self.reference_library.retrieve(topic, n_results=3, user_id=user_id)
        if not results:
            return ""

        return "\n".join(
            f"- [{result.source} / {result.section}] {result.text}" for result in results
        )

    @staticmethod
    def _needs_key_reply(speaker_name: str) -> str:
        """Shown to a signed-in user with no way to think yet: no OpenRouter key of
        their own, and no model on this computer."""
        return (
            f"Estou aqui, {speaker_name} — mas sem um cérebro eu não penso. "
            "Cole sua chave do OpenRouter na sua conta, no ícone de pessoa lá em cima, "
            "ou baixe um modelo para eu pensar aqui no seu PC, de graça e sem limite, "
            "em Configurações, na aba Comportamento. Faça isso e eu acordo."
        )

    @staticmethod
    def _fallback_reply(
        user_text: str,
        speaker_name: str,
        speaker_facts: list[PersonalMemoryResult],
    ) -> str:
        facts = format_memory_list(speaker_facts[:3])
        if facts:
            return (
                f"I heard you, {speaker_name}. I saved that. "
                "OpenRouter is not configured yet, so I cannot generate a full answer."
            )

        return (
            f"I heard you, {speaker_name}. I saved that. "
            "Set OPENROUTER_API_KEY and OPENROUTER_CHAT_MODEL when you want full replies."
        )


def dedupe_memory_buckets(
    speaker_facts: list[PersonalMemoryResult],
    related_memories: list[PersonalMemoryResult],
    general_memories: list[PersonalMemoryResult],
    *,
    general_limit: int = 3,
) -> tuple[list[PersonalMemoryResult], list[PersonalMemoryResult], list[PersonalMemoryResult]]:
    """Drop memories repeated across the context buckets, keeping one copy.

    A memory counts as repeated when the id matches or the normalized text
    does (same fact stored twice under different ids/sources). Priority is
    related > general > speaker facts: the semantic buckets carry the
    relevance order and feed the consulted-memory ids, while speaker facts
    are ambient recency filler — so a duplicate there is the one dropped.
    Within a bucket the first (best-ranked / most recent) copy wins, and
    ``general_limit`` caps the general bucket *during* dedupe so a duplicate
    beyond the cap cannot claim a memory and then be cut, losing it entirely.
    """
    claimed_ids: set[str] = set()
    claimed_texts: set[str] = set()

    def claim(
        memories: list[PersonalMemoryResult], limit: int | None
    ) -> list[PersonalMemoryResult]:
        kept: list[PersonalMemoryResult] = []
        for memory in memories:
            if limit is not None and len(kept) >= limit:
                break
            normalized = normalize_memory_text(memory.text)
            if (memory.id and memory.id in claimed_ids) or (
                normalized and normalized in claimed_texts
            ):
                continue
            if memory.id:
                claimed_ids.add(memory.id)
            if normalized:
                claimed_texts.add(normalized)
            kept.append(memory)
        return kept

    related = claim(related_memories, None)
    general = claim(general_memories, general_limit)
    facts = claim(speaker_facts, None)
    return facts, related, general


def format_memory_list(memories: list[PersonalMemoryResult]) -> list[str]:
    """Format memories for prompt context, with date and reinforcement.

    The date (last stated, local time) lets the model tell a fresh fact from
    an old one; ``mentions=×N`` marks a fact the person keeps repeating.
    Both are omitted when unknown/single, keeping the prompt lean.
    """
    lines: list[str] = []
    for memory in memories:
        parts = [f"speaker={memory.speaker}", f"source={memory.source}"]
        if memory.timestamp > 0:
            try:
                day = datetime.datetime.fromtimestamp(memory.timestamp).date()
            except (OverflowError, OSError, ValueError):
                day = None
            if day is not None:
                parts.append(f"date={day.isoformat()}")
        if memory.mentions > 1:
            parts.append(f"mentions=×{memory.mentions}")
        parts.append(f"text={memory.text}")
        lines.append("- " + "; ".join(parts))
    return lines
