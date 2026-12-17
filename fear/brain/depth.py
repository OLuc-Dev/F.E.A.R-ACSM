"""How deep a reply should go, decided before the model starts talking.

F.E.A.R.'s persona asks for concise replies, but a prompt request is not a
limit: local models happily monologue over "que dia é hoje?". This module is
the hard side of that promise. Every turn is classified (a short factual
question, ordinary conversation, something complex, or an explicit request
for detail), the user's depth mode (direto / adaptativo / profundo) bends
that classification, and the result is a budget: a directive for the prompt,
a token ceiling for the provider call, and a sentence ceiling enforced after
generation as a safety net. Spoken replies get a smaller budget than written
ones — nobody wants to listen to a paragraph.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

DepthMode = Literal["direto", "adaptativo", "profundo"]
Depth = Literal["factual", "conversa", "complexa", "detalhe"]

DEPTH_MODES: tuple[DepthMode, ...] = ("direto", "adaptativo", "profundo")
DEFAULT_DEPTH_MODE: DepthMode = "adaptativo"

DEPTH_MODE_LABEL: dict[str, str] = {
    "direto": "direto",
    "adaptativo": "adaptativo",
    "profundo": "profundo",
}


@dataclass(frozen=True, slots=True)
class ReplyBudget:
    """The hard limits for one reply."""

    max_tokens: int
    # None: no sentence ceiling (explicit detail may run long).
    max_sentences: int | None
    directive: str


@dataclass(frozen=True, slots=True)
class DepthPlan:
    """What one turn asks of the model."""

    depth: Depth
    mode: DepthMode
    spoken: bool
    budget: ReplyBudget
    # "Explica melhor": expand the previous reply instead of answering anew.
    expand: bool = False


def _fold(text: str) -> str:
    """Lowercase without accents, so "explica aí" and "explica ai" match alike."""
    folded = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in folded if not unicodedata.combining(ch))


# Explicit depth-mode commands. Deliberately narrow: "seja direto nisso" is a
# request about one answer, not a standing mode, so only phrasings that name
# the mode (or clearly ask to keep answering that way) switch it.
_MODE_COMMANDS: tuple[tuple[DepthMode, re.Pattern[str]], ...] = (
    (
        "direto",
        re.compile(
            r"\b(modo direto|respostas? (mais )?curtas?|fala (mais )?curto|"
            r"seja (mais )?(breve|direto) (sempre|daqui pra frente|a partir de agora)|"
            r"para de falar (tanto|muito))\b"
        ),
    ),
    (
        "profundo",
        re.compile(
            r"\b(modo profundo|respostas? (mais )?(detalhadas?|profundas?|complexas?)|"
            r"seja (mais )?(detalhado|profundo|complexo) (sempre|daqui pra frente|"
            r"a partir de agora))\b"
        ),
    ),
    (
        "adaptativo",
        re.compile(
            r"\b(modo adaptativo|adapta (a |o )?(profundidade|tamanho)|"
            r"responde conforme a pergunta)\b"
        ),
    ),
)


def parse_depth_mode_command(text: str) -> DepthMode | None:
    """The depth mode a command asks to switch to, or None when it isn't one."""
    folded = _fold(text.strip())
    if len(folded) > 120:  # a long message mentioning a mode is not a command
        return None
    if re.match(r"\W*(me )?(explica|explique|o que e|como funciona|qual e)\b", folded):
        return None  # asking about a mode, not switching to it
    for mode, pattern in _MODE_COMMANDS:
        if pattern.search(folded):
            return mode
    return None


_EXPAND = re.compile(
    r"^\W*(explica|explique|detalha|detalhe|aprofunda|aprofunde|continua|continue|"
    r"desenvolve|desenvolva|expande|expanda)\b.*\b(melhor|mais|isso|ai|aí)?\W*$|"
    r"^\W*(e ai|e aí|como assim|por que|porque|por quê)\W*$",
    re.IGNORECASE,
)


def is_expand_request(text: str) -> bool:
    """A short follow-up asking for more of the previous answer."""
    folded = _fold(text.strip())
    if not folded or len(folded) > 60:
        return False
    return bool(_EXPAND.match(folded))


_DETAIL_HINTS = (
    "em detalhes",
    "detalhadamente",
    "passo a passo",
    "analise completa",
    "análise completa",
    "aprofunda",
    "aprofunde",
    "explica tudo",
    "explique tudo",
    "in detail",
    "step by step",
    "deep dive",
)

_COMPLEX_HINTS = (
    "arquitetura",
    "compare",
    "comparar",
    "diferenca entre",
    "diferença entre",
    "pros e contras",
    "prós e contras",
    "vantagens e desvantagens",
    "estrategia",
    "estratégia",
    "implemente",
    "implementa",
    "refatora",
    "refatore",
    "debug",
    "stack trace",
    "traceback",
    "como funciona",
    "por que",
    "porque",
    "why does",
    "how does",
    "explain why",
)

_FACTUAL_STARTS = (
    "que dia",
    "que horas",
    "quantas horas",
    "quanto e",
    "quanto é",
    "quanto custa",
    "qual e",
    "qual é",
    "quais sao",
    "quais são",
    "quem e",
    "quem é",
    "quem foi",
    "onde fica",
    "onde esta",
    "onde está",
    "quando e",
    "quando é",
    "quando foi",
    "what day",
    "what time",
    "how much",
    "who is",
    "where is",
    "when is",
)

_GREETINGS = (
    "oi",
    "ola",
    "olá",
    "eae",
    "e ai",
    "e aí",
    "bom dia",
    "boa tarde",
    "boa noite",
    "tudo bem",
    "como voce esta",
    "como você está",
    "valeu",
    "obrigado",
    "obrigada",
    "tchau",
    "hello",
    "hi",
    "thanks",
)


def classify_depth(text: str) -> Depth:
    """The depth a question asks for, before the user's mode bends it."""
    folded = _fold(text.strip())
    words = folded.split()
    if any(hint in folded for hint in _DETAIL_HINTS):
        return "detalhe"
    if "```" in text or len(words) > 45 or folded.count("?") >= 3:
        return "complexa"
    if any(hint in folded for hint in _COMPLEX_HINTS) and len(words) > 4:
        return "complexa"
    if any(hint in folded for hint in ("voce achou", "voce acha", "sua opiniao", "voce pensa")):
        return "conversa"
    if folded.startswith(_FACTUAL_STARTS) and len(words) <= 14:
        return "factual"
    if any(folded.startswith(greeting) for greeting in _GREETINGS) and len(words) <= 8:
        return "conversa"
    if len(words) <= 10 and folded.endswith("?"):
        return "factual"
    return "conversa"


# (max_tokens, max_sentences) per depth, written; spoken replies shrink below.
_BASE_BUDGET: dict[Depth, tuple[int, int | None]] = {
    "factual": (90, 2),
    "conversa": (240, 4),
    "complexa": (750, 14),
    "detalhe": (1500, None),
}

_DIRECTIVE: dict[Depth, str] = {
    "factual": (
        "Profundidade desta resposta: FACTUAL. Responda só o que foi perguntado, "
        "em no máximo {sentences} frase(s) curta(s), sem preâmbulo, sem repetir a "
        "pergunta e sem oferecer desdobramentos que não foram pedidos."
    ),
    "conversa": (
        "Profundidade desta resposta: CONVERSA. Fale como numa conversa de verdade: "
        "no máximo {sentences} frases, direto ao ponto, sem discurso. Se a pessoa "
        "quiser mais, ela pede."
    ),
    "complexa": (
        "Profundidade desta resposta: COMPLEXA. A pergunta merece desenvolvimento: "
        "responda a fundo, com a estrutura que o assunto pedir, mas sem enrolação "
        "nem repetição. Comece pela resposta, depois o raciocínio."
    ),
    "detalhe": (
        "Profundidade desta resposta: DETALHE. Foi pedido aprofundamento: desenvolva "
        "por completo, passo a passo quando fizer sentido, sem cortar o essencial. "
        "Ainda assim, nada de repetir o que já foi dito."
    ),
}


def _budget(depth: Depth, mode: DepthMode, spoken: bool) -> ReplyBudget:
    max_tokens, max_sentences = _BASE_BUDGET[depth]
    if mode == "direto" and depth != "detalhe":
        # Direct mode caps everything except an explicit request for detail.
        max_tokens = min(max_tokens, 140)
        max_sentences = min(max_sentences or 3, 3)
    if mode == "profundo" and depth in ("conversa", "complexa"):
        max_tokens = max(max_tokens, 800)
        max_sentences = None if depth == "complexa" else max(max_sentences or 6, 6)
    if spoken:
        # A spoken reply is heard, not skimmed: roughly 40% shorter, and the
        # sentence ceiling is what the ear actually feels.
        max_tokens = max(60, int(max_tokens * 0.6))
        if max_sentences is not None:
            max_sentences = max(1, max_sentences - 1)
    directive = _DIRECTIVE[depth].format(sentences=max_sentences or "algumas")
    if mode == "direto":
        directive += " Modo DIRETO ativo: o usuário quer respostas curtas sempre."
    elif mode == "profundo":
        directive += " Modo PROFUNDO ativo: o usuário quer profundidade sempre."
    if spoken:
        directive += " Esta resposta será FALADA em voz alta: frases curtas, sem listas longas."
    return ReplyBudget(max_tokens=max_tokens, max_sentences=max_sentences, directive=directive)


def plan_reply(
    text: str,
    *,
    mode: str = DEFAULT_DEPTH_MODE,
    spoken: bool = False,
    has_previous: bool = False,
) -> DepthPlan:
    """Classify one turn and budget its reply under the user's depth mode."""
    depth_mode: DepthMode = mode if mode in DEPTH_MODES else DEFAULT_DEPTH_MODE  # type: ignore[assignment]
    expand = has_previous and is_expand_request(text)
    if expand:
        depth: Depth = "detalhe"
    else:
        depth = classify_depth(text)
        if depth_mode == "profundo" and depth == "factual":
            depth = "conversa"
    return DepthPlan(
        depth=depth,
        mode=depth_mode,
        spoken=spoken,
        budget=_budget(depth, depth_mode, spoken),
        expand=expand,
    )


# A sentence ends where the next one visibly begins (capital, digit, quote)
# or the text ends — so "Dr. Silva" and "3.5" don't count as sentences.
_SENTENCE_END = re.compile(r"[.!?…]+(?=\s+[A-ZÁÉÍÓÚÂÊÔÃÕÇ0-9\"'“(]|\s*$)")


def trim_to_budget(text: str, budget: ReplyBudget) -> str:
    """Cut a reply at a sentence boundary when it overruns its sentence budget.

    The provider token ceiling is the first line of defence; this is the net
    under it for models that ignore ceilings. Replies carrying code or lists
    are left alone — cutting those mid-structure breaks more than it saves —
    and a reply already inside the budget is returned untouched.
    """
    if budget.max_sentences is None or not text.strip():
        return text
    if "```" in text or re.search(r"(?m)^\s*(?:[-*•]|\d+[.)])\s", text):
        return text
    ends = [match.end() for match in _SENTENCE_END.finditer(text)]
    if len(ends) <= budget.max_sentences:
        return text
    cut = text[: ends[budget.max_sentences - 1]].strip()
    return cut or text
