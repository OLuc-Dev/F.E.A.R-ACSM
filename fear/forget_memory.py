"""Forget by voice: "esquece o que você sabe sobre X" — with confirmation.

The privacy counterpart of private mode, deterministically and locally (no
model call): the owner names a topic, F.E.A.R. lists the few personal
memories it found about it, and only an explicit "confirma, apaga" as the
very next turn deletes exactly those. Anything else — "cancela", another
command, small talk, or letting the short window lapse — keeps everything.

Safety rails, because deletion is destructive:

- Anchored parsing like the routines/private mode: the whole utterance must
  be the command, so "você esquece as coisas fácil?" is conversation and
  "não esquece de me lembrar..." stays a reminder, never a deletion.
- "esquece isso" without a topic deletes nothing; it asks for the topic.
  There is no bulk erase: "apaga tudo" is refused, one topic at a time.
- Candidates come only from the owner's own personal memories: the query is
  scoped by user id and every hit's metadata is re-checked (an empty scope
  means the single-user run and matches only unowned memories — the raw
  query with no user filter would otherwise surface everyone's). Indexed
  content (Obsidian notes, reference material, unknown sources) is never
  proposed; only conversational memories can be forgotten this way.
- A hit must look relevant — a shared content word with the topic, or a
  close embedding distance — so an absent topic finds nothing instead of
  proposing the nearest unrelated memory. At most five are ever proposed.
- Deletion goes through the ownership-checked store methods
  (``forget_for_user`` / ``forget_unowned``) and the reply counts only the
  deletions that actually happened.
- The brain never persists this turn (and keeps it out of the rolling
  dialogue window), so the forgotten topic is not written back into memory
  or the diary by the act of forgetting it.

Only the machine's owner (or a single-user run) can forget, the same gate
as routines and private mode; anyone else's phrase is plain conversation.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from fear.instant_commands import normalize_utterance
from fear.memory.personal_memory import PersonalMemory, PersonalMemoryResult

logger = logging.getLogger(__name__)

# A proposal lives this long; confirmation must also be the next turn.
CONFIRM_WINDOW_SECONDS = 120.0
# After expiry, a late "confirma, apaga" still gets an honest "expirou"
# for a while instead of falling into conversation unexplained.
_EXPIRED_NOTICE_SECONDS = 600.0
MAX_CANDIDATES = 5
# Ask the store for a wider pool: owner/source/relevance filtering below
# drops hits, and the proposal should still fill up from what remains.
_QUERY_POOL = 20
# Chroma's default space is squared L2 over (near-)unit MiniLM vectors, so
# distance 1.1 is roughly cosine 0.45 — clearly related, not just nearest.
# A shared content word with the topic also counts as relevant on its own,
# which covers paraphrases the small embedding model scores loosely.
_MAX_DISTANCE = 1.1
_MAX_PENDING = 500

# Only conversational memories are forgettable by voice. Indexed content
# (Obsidian paragraphs, reference/web material) belongs to its index — the
# watcher would re-add a note, and erasing provenance is not this feature.
_FORGETTABLE_SOURCES = frozenset(
    {
        "assistant_reply",
        "briefing",
        "calendar",
        "conversation",
        "diary",
        "instant",
        "manual",
        "music",
        "reminder",
        "routine",
        "voice",
    }
)

# Topic words that carry no subject: a topic made only of these is no topic.
_STOPWORDS = frozenset(
    {
        "a",
        "ao",
        "as",
        "com",
        "da",
        "das",
        "de",
        "do",
        "dos",
        "e",
        "em",
        "era",
        "essa",
        "esse",
        "esta",
        "este",
        "estou",
        "eu",
        "foi",
        "isso",
        "isto",
        "me",
        "meu",
        "mim",
        "meus",
        "minha",
        "minhas",
        "na",
        "nas",
        "no",
        "nos",
        "o",
        "os",
        "para",
        "pra",
        "que",
        "se",
        "sem",
        "seu",
        "seus",
        "sobre",
        "sou",
        "sua",
        "suas",
        "te",
        "um",
        "uma",
        "voce",
    }
)

_VERB = (
    r"(?:esquece|esquecer|esqueca|apaga|apagar|apague|deleta|deletar|delete"
    r"|remove|remover|remova|tira|tirar|tire)"
)
# "quero que você esqueça..." reaches here as "que voce esqueca..." (the
# normalizer strips the leading "quero"); a plain "você esquece..." question
# never matches because every pattern below needs the forget structure.
_PREFIX = r"(?:que (?:voce|vc) )?"
_KNOWS = r"(?:(?:o )?que (?:voce |vc )?(?:sabe|lembra) sobre)"
_MEMORY = r"(?:da (?:sua )?memoria)"

_BULK = re.compile(
    rf"{_PREFIX}{_VERB} (?:tudo|todas as memorias|toda a memoria|a memoria toda"
    rf"|tudo {_MEMORY}|(?:tudo )?(?:o )?que (?:voce |vc )?(?:sabe|lembra))"
)
_TOPIC_PATTERNS = (
    # "esquece o que você sabe sobre X" / "apaga tudo o que você lembra sobre X"
    re.compile(rf"{_PREFIX}{_VERB} (?:tudo )?{_KNOWS} (?P<topic>.+)"),
    # "apaga da memória: X" / "apaga da memória o que você sabe sobre X"
    re.compile(rf"{_PREFIX}{_VERB} {_MEMORY} (?:{_KNOWS} |sobre )?(?P<topic>.+)"),
    # "esquece isso da memória: X"
    re.compile(rf"{_PREFIX}{_VERB} (?:isso|isto) {_MEMORY} (?P<topic>.+)"),
    # "apaga meu endereço da memória"
    re.compile(rf"{_PREFIX}{_VERB} (?P<topic>.+) {_MEMORY}"),
    # "esquece que eu moro em Sumaré" — the rest is the topic.
    re.compile(rf"{_PREFIX}{_VERB} que (?P<topic>.+)"),
)
_NO_TOPIC = re.compile(
    rf"{_PREFIX}{_VERB}(?: (?:isso|isto|aquilo))?(?: {_MEMORY})?"
    rf"|{_PREFIX}{_VERB} (?:essa|esta) (?:memoria|lembranca)"
    rf"|{_PREFIX}{_VERB} {_MEMORY}"
)
_CONFIRM = re.compile(
    r"confirma(?: e)? apaga|confirma|sim apaga|apaga sim|apaga mesmo"
    r"|apaga de verdade|isso apaga"
)
_CANCEL = re.compile(
    r"cancela|cancelar|nao cancela|nao apaga|nao apagar|deixa pra la|deixa quieto|mantem"
)

_VAGUE_TOPICS = frozenset({"isso", "isto", "aquilo", "nada", "essa memoria", "essa lembranca"})
_BULK_TOPICS = frozenset(
    {"tudo", "todas", "todas as memorias", "toda a memoria", "a memoria toda", "memoria toda"}
)


@dataclass(frozen=True, slots=True)
class ForgetCommand:
    action: Literal["request", "no_topic", "bulk", "confirm", "cancel"]
    topic: str = ""


def _content_words(text: str) -> set[str]:
    return {word for word in text.split() if len(word) >= 3 and word not in _STOPWORDS}


def parse_forget_command(text: str) -> ForgetCommand | None:
    """The forget command in ``text``, or None when it is not exactly one.

    Confirmation/cancellation phrases parse as such, but the service only
    acts on them while a proposal is pending — otherwise they are ordinary
    conversation ("confirma o horário pra mim" never reaches here, and a
    bare "confirma" with nothing pending falls through too).
    """
    normalized = normalize_utterance(text)
    if not normalized:
        return None
    if _CONFIRM.fullmatch(normalized):
        return ForgetCommand("confirm")
    if _CANCEL.fullmatch(normalized):
        return ForgetCommand("cancel")
    if _BULK.fullmatch(normalized):
        return ForgetCommand("bulk")
    for pattern in _TOPIC_PATTERNS:
        match = pattern.fullmatch(normalized)
        if match:
            topic = match.group("topic").strip()
            if topic in _BULK_TOPICS:
                return ForgetCommand("bulk")
            if topic in _VAGUE_TOPICS or not _content_words(topic):
                return ForgetCommand("no_topic")
            return ForgetCommand("request", topic)
    if _NO_TOPIC.fullmatch(normalized):
        return ForgetCommand("no_topic")
    return None


@dataclass(frozen=True, slots=True)
class _Pending:
    topic: str
    memory_ids: tuple[str, ...]
    scope: str
    expires_at: float


def _snippet(text: str, limit: int = 90) -> str:
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


class ForgetMemoryService:
    """Two-step forget-by-voice over the personal memory store.

    ``handle`` is synchronous (the store blocks on Chroma); the brain calls
    it in a worker thread. A lock serializes turns so a proposal and its
    confirmation can never interleave with another forget turn.
    """

    def __init__(
        self,
        memory: PersonalMemory,
        *,
        clock: Callable[[], float] = time.time,
        confirm_window: float = CONFIRM_WINDOW_SECONDS,
        max_candidates: int = MAX_CANDIDATES,
    ) -> None:
        self._memory = memory
        self._clock = clock
        self._confirm_window = confirm_window
        self._max_candidates = max(1, max_candidates)
        self._pending: dict[str, _Pending] = {}
        self._lock = threading.Lock()

    def handle(self, text: str, *, key: str, scope: str, allow: bool = True) -> str | None:
        """The reply when ``text`` is a forget turn, else None.

        ``key`` identifies the speaker/session the proposal belongs to;
        ``scope`` is the owner's user id ("" for a single-user run). Without
        ``allow`` (not the owner) everything returns None and no pending
        proposal is touched, so the turn is plain conversation.
        """
        if not allow:
            return None
        command = parse_forget_command(text)
        with self._lock:
            pending = self._pending.get(key)
            if pending is not None and pending.scope != scope:
                # Same session key, different owner scope: never confirm
                # across scopes.
                pending = None
                self._pending.pop(key, None)
            if command is not None and command.action in ("confirm", "cancel"):
                return self._resolve(key, pending, command.action)
            if command is None:
                # Moving on to anything else abandons a pending proposal:
                # confirmation has to be the immediate next turn.
                self._pending.pop(key, None)
                return None
            # A new forget request replaces any pending proposal.
            self._pending.pop(key, None)
            if command.action == "no_topic":
                return (
                    "Esquece o quê? Me fala o tema, tipo: "
                    "“esquece o que você sabe sobre meu endereço”."
                )
            if command.action == "bulk":
                return (
                    "Não apago a memória toda de uma vez. Me fala um tema, tipo: "
                    "“esquece o que você sabe sobre meu endereço”."
                )
            return self._propose(key, scope, command.topic)

    def _resolve(
        self, key: str, pending: _Pending | None, action: Literal["confirm", "cancel"]
    ) -> str | None:
        if pending is None:
            return None  # nothing pending: "confirma"/"cancela" is conversation
        self._pending.pop(key, None)
        if self._clock() > pending.expires_at:
            if self._clock() - pending.expires_at <= _EXPIRED_NOTICE_SECONDS:
                return (
                    "Esse pedido de apagar expirou e eu não apaguei nada. "
                    "Pede de novo se ainda quiser."
                )
            return None
        if action == "cancel":
            return "Cancelado — não apaguei nada."
        deleted = 0
        for memory_id in pending.memory_ids:
            try:
                if pending.scope:
                    gone = self._memory.forget_for_user(memory_id, pending.scope)
                else:
                    gone = self._memory.forget_unowned(memory_id)
            except Exception:
                logger.exception("Could not forget memory %s", memory_id)
                gone = False
            if gone:
                deleted += 1
        total = len(pending.memory_ids)
        topic = _snippet(pending.topic, 60)
        if deleted == total:
            noun = "memória" if total == 1 else "memórias"
            return f"Apaguei {total} {noun} sobre “{topic}”."
        if deleted == 0:
            return "Não apaguei nada — não encontrei mais essas memórias pra apagar."
        return (
            f"Apaguei {deleted} de {total} memórias sobre “{topic}”; o resto não consegui apagar."
        )

    def _propose(self, key: str, scope: str, topic: str) -> str:
        try:
            hits = self._memory.query_memories(topic, _QUERY_POOL, None, scope)
        except Exception:
            logger.exception("Could not search memories to forget (topic=%r)", topic)
            return "Não consegui procurar na memória agora. Tenta de novo daqui a pouco."
        candidates = self._candidates(hits, topic, scope)
        if not candidates:
            return f"Não achei nada na minha memória sobre “{_snippet(topic, 60)}” pra apagar."
        self._evict()
        self._pending[key] = _Pending(
            topic=topic,
            memory_ids=tuple(candidate.id for candidate in candidates),
            scope=scope,
            expires_at=self._clock() + self._confirm_window,
        )
        total = len(candidates)
        noun = "memória" if total == 1 else "memórias"
        listed = " ".join(
            f"{index}) “{_snippet(candidate.text)}”"
            for index, candidate in enumerate(candidates, start=1)
        )
        return (
            f"Achei {total} {noun} sobre “{_snippet(topic, 60)}”: {listed} "
            "Pra apagar de verdade, fala “confirma, apaga” agora; "
            "pra manter, fala “cancela”. Se falar outra coisa, eu cancelo o pedido."
        )

    def _candidates(
        self, hits: list[PersonalMemoryResult], topic: str, scope: str
    ) -> list[PersonalMemoryResult]:
        topic_words = _content_words(topic)
        seen: set[str] = set()
        candidates: list[PersonalMemoryResult] = []
        for hit in hits:
            if not hit.id or hit.id in seen:
                continue
            if hit.source not in _FORGETTABLE_SOURCES:
                continue
            # Ownership by metadata, re-checked here: a query with an empty
            # scope is unfiltered in the store, and no scope may ever see
            # (let alone delete) another user's memory. Missing metadata
            # means ownership cannot be proven, so it is never proposed.
            if hit.metadata is None or str(hit.metadata.get("user_id") or "") != scope:
                continue
            if not self._relevant(hit, topic_words):
                continue
            seen.add(hit.id)
            candidates.append(hit)
            if len(candidates) >= self._max_candidates:
                break
        return candidates

    @staticmethod
    def _relevant(hit: PersonalMemoryResult, topic_words: set[str]) -> bool:
        if topic_words & _content_words(normalize_utterance(hit.text)):
            return True
        return hit.distance is not None and hit.distance <= _MAX_DISTANCE

    def _evict(self) -> None:
        now = self._clock()
        expired = [key for key, item in self._pending.items() if now > item.expires_at]
        for key in expired:
            self._pending.pop(key, None)
        while len(self._pending) >= _MAX_PENDING:
            self._pending.pop(next(iter(self._pending)), None)
