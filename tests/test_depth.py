"""Adaptive reply depth: classification, budgets, mode commands, trimming."""

from __future__ import annotations

import pytest

from fear.brain.depth import (
    classify_depth,
    is_expand_request,
    parse_depth_mode_command,
    plan_reply,
    trim_to_budget,
)


@pytest.mark.parametrize(
    ("text", "depth"),
    [
        ("Que dia é hoje?", "factual"),
        ("Que horas são?", "factual"),
        ("Quanto é 17 vezes 6?", "factual"),
        ("Quem foi Alan Turing?", "factual"),
        ("Oi, tudo bem?", "conversa"),
        ("O que você achou do jogo ontem?", "conversa"),
        (
            "Por que o céu muda de cor no pôr do sol e como isso se relaciona com a atmosfera?",
            "complexa",
        ),
        ("Compare a arquitetura de microsserviços com a de um monolito modular", "complexa"),
        ("Explica em detalhes, passo a passo, como funciona um compilador", "detalhe"),
        ("Me dá uma análise completa disso", "detalhe"),
    ],
)
def test_classify_depth(text: str, depth: str) -> None:
    assert classify_depth(text) == depth


def test_long_or_multi_question_turn_is_complex() -> None:
    assert classify_depth(" ".join(["palavra"] * 60)) == "complexa"
    assert classify_depth("Isso? E aquilo? E o outro?") == "complexa"


def test_factual_budget_is_a_hard_short_ceiling() -> None:
    plan = plan_reply("Que dia é hoje?")
    assert plan.depth == "factual"
    assert plan.budget.max_sentences == 2
    assert plan.budget.max_tokens <= 90
    assert "FACTUAL" in plan.budget.directive


def test_spoken_reply_is_shorter_than_written() -> None:
    written = plan_reply("O que você achou do jogo ontem?")
    spoken = plan_reply("O que você achou do jogo ontem?", spoken=True)
    assert spoken.budget.max_tokens < written.budget.max_tokens
    assert spoken.budget.max_sentences < written.budget.max_sentences
    assert "FALADA" in spoken.budget.directive


def test_direct_mode_caps_complex_but_not_explicit_detail() -> None:
    complex_plan = plan_reply(
        "Compare a arquitetura de microsserviços com a de um monolito modular",
        mode="direto",
    )
    assert complex_plan.budget.max_sentences == 3
    detail = plan_reply("Explica em detalhes como funciona um compilador", mode="direto")
    assert detail.depth == "detalhe"
    assert detail.budget.max_sentences is None


def test_deep_mode_lifts_conversation_and_factual() -> None:
    assert plan_reply("Que dia é hoje?", mode="profundo").depth == "conversa"
    plan = plan_reply("O que você achou do jogo ontem?", mode="profundo")
    assert plan.budget.max_tokens >= 800


def test_unknown_mode_falls_back_to_adaptive() -> None:
    assert plan_reply("Oi", mode="caotico").mode == "adaptativo"


@pytest.mark.parametrize(
    ("text", "mode"),
    [
        ("modo direto", "direto"),
        ("F.E.A.R., modo direto por favor", "direto"),
        ("para de falar tanto", "direto"),
        ("quero respostas mais curtas", "direto"),
        ("modo profundo", "profundo"),
        ("quero respostas mais detalhadas", "profundo"),
        ("modo adaptativo", "adaptativo"),
        ("responde conforme a pergunta", "adaptativo"),
    ],
)
def test_parse_depth_mode_command(text: str, mode: str) -> None:
    assert parse_depth_mode_command(text) == mode


@pytest.mark.parametrize(
    "text",
    [
        "seja direto nisso aqui",
        "me explica o modo direto de um carro",
        "que dia é hoje?",
        "",
    ],
)
def test_one_off_requests_do_not_switch_the_mode(text: str) -> None:
    assert parse_depth_mode_command(text) is None


@pytest.mark.parametrize(
    "text",
    ["explica melhor", "continua", "detalha isso", "como assim?", "e aí?"],
)
def test_expand_requests(text: str) -> None:
    assert is_expand_request(text)
    plan = plan_reply(text, has_previous=True)
    assert plan.expand
    assert plan.depth == "detalhe"


def test_expand_needs_a_previous_reply() -> None:
    plan = plan_reply("explica melhor", has_previous=False)
    assert not plan.expand


def test_trim_cuts_at_sentence_boundary() -> None:
    budget = plan_reply("Que dia é hoje?").budget
    text = "Hoje é quinta. Amanhã é sexta. Depois vem sábado. E então domingo."
    assert trim_to_budget(text, budget) == "Hoje é quinta. Amanhã é sexta."


def test_trim_leaves_short_code_and_list_replies_alone() -> None:
    budget = plan_reply("Que dia é hoje?").budget
    assert trim_to_budget("Hoje é quinta.", budget) == "Hoje é quinta."
    code = "Olha:\n```py\nprint(1)\nprint(2)\n```\nPronto. Fim. Extra."
    assert trim_to_budget(code, budget) == code
    listing = "- um. Dois.\n- três. Quatro.\n- cinco. Seis."
    assert trim_to_budget(listing, budget) == listing


def test_trim_never_cuts_detail_replies() -> None:
    budget = plan_reply("Explica em detalhes como funciona um compilador").budget
    text = " ".join(f"Frase {i}." for i in range(30))
    assert trim_to_budget(text, budget) == text
