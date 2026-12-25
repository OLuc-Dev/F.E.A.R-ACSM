from __future__ import annotations

from fear.memory.personal_memory import PersonalMemory

# _scope builds the Chroma `where` filter and is pure, so it is tested directly
# without constructing PersonalMemory (which would need chromadb).


def test_scope_is_none_without_user_or_speaker() -> None:
    assert PersonalMemory._scope("", None) is None


def test_scope_by_speaker_only() -> None:
    assert PersonalMemory._scope("", "Lucas") == {"speaker": "Lucas"}


def test_scope_by_user_only() -> None:
    assert PersonalMemory._scope("u1", None) == {"user_id": "u1"}


def test_scope_by_user_and_speaker_uses_and() -> None:
    assert PersonalMemory._scope("u1", "Lucas") == {
        "$and": [{"user_id": "u1"}, {"speaker": "Lucas"}]
    }


# _owns decides delete permission purely from metadata + the caller's id, so it
# is tested directly (no chromadb) — the same reasoning as _scope above.


def test_owns_true_when_metadata_user_matches() -> None:
    assert PersonalMemory._owns({"user_id": "u1"}, "u1") is True


def test_owns_false_for_another_user() -> None:
    assert PersonalMemory._owns({"user_id": "u2"}, "u1") is False


def test_owns_false_for_unowned_memory() -> None:
    # A memory with no owner (single-user / never-claimed) is not deletable.
    assert PersonalMemory._owns({"user_id": ""}, "u1") is False
    assert PersonalMemory._owns({}, "u1") is False
    assert PersonalMemory._owns(None, "u1") is False


def test_owns_false_when_caller_has_no_id() -> None:
    # An empty caller id must never match anything (no accidental deletes).
    assert PersonalMemory._owns({"user_id": ""}, "") is False
    assert PersonalMemory._owns({"user_id": "u1"}, "") is False


# --- normalization / reranking (pure helpers, no chromadb) ------------------

from fear.memory.personal_memory import (  # noqa: E402
    PersonalMemoryResult,
    memory_score,
    normalize_memory_text,
    rerank_memories,
)

NOW = 1_800_000_000.0
DAY = 86_400.0


def _result(text: str = "fato", **overrides) -> PersonalMemoryResult:
    fields = {"text": text, "speaker": "Lucas", "source": "conversation", "timestamp": NOW}
    fields.update(overrides)
    return PersonalMemoryResult(**fields)


def test_normalize_folds_case_accents_and_punctuation() -> None:
    assert normalize_memory_text("  Gosto de CAFÉ!!  bem   forte... ") == "gosto de cafe bem forte"
    assert normalize_memory_text("gosto de cafe bem forte") == "gosto de cafe bem forte"
    assert normalize_memory_text("São Paulo — 2026!") == "sao paulo 2026"
    assert normalize_memory_text("!!!") == ""


def test_normalize_keeps_wording_and_order_significant() -> None:
    assert normalize_memory_text("cafe forte") != normalize_memory_text("forte cafe")
    assert normalize_memory_text("cafe forte") != normalize_memory_text("cafe fraco")


def test_rerank_relevance_beats_recency_and_mentions() -> None:
    close_but_old = _result("perto", distance=0.0, timestamp=NOW - 730 * DAY, mentions=1)
    far_but_fresh = _result("longe", distance=2.0, timestamp=NOW, mentions=100)

    ranked = rerank_memories([far_but_fresh, close_but_old], now=NOW)

    assert [item.text for item in ranked] == ["perto", "longe"]


def test_rerank_recency_breaks_relevance_ties() -> None:
    old = _result("antigo", distance=0.5, timestamp=NOW - 180 * DAY)
    fresh = _result("recente", distance=0.5, timestamp=NOW)

    ranked = rerank_memories([old, fresh], now=NOW)

    assert [item.text for item in ranked] == ["recente", "antigo"]


def test_rerank_mentions_reinforce_with_a_cap() -> None:
    once = _result("uma vez", distance=0.5, mentions=1)
    often = _result("varias", distance=0.5, mentions=4)
    assert [item.text for item in rerank_memories([once, often], now=NOW)] == [
        "varias",
        "uma vez",
    ]

    # Past the cap (8 mentions) reinforcement stops growing: equal scores,
    # so the stable sort keeps the incoming semantic order either way.
    eight = _result("oito", distance=0.5, mentions=8)
    thousand = _result("mil", distance=0.5, mentions=1000)
    assert memory_score(eight, NOW) == memory_score(thousand, NOW)
    assert [item.text for item in rerank_memories([eight, thousand], now=NOW)] == [
        "oito",
        "mil",
    ]
    assert [item.text for item in rerank_memories([thousand, eight], now=NOW)] == [
        "mil",
        "oito",
    ]


def test_rerank_missing_distance_is_neutral() -> None:
    no_distance = _result("sem distancia", distance=None)
    mid_distance = _result("distancia um", distance=1.0)
    assert memory_score(no_distance, NOW) == memory_score(mid_distance, NOW)

    older = _result("antigo", distance=None, timestamp=NOW - 365 * DAY)
    newer = _result("novo", distance=None, timestamp=NOW)
    assert [item.text for item in rerank_memories([older, newer], now=NOW)] == [
        "novo",
        "antigo",
    ]


def test_legacy_result_defaults() -> None:
    legacy = PersonalMemoryResult(
        text="fato antigo", speaker="Lucas", source="voice", timestamp=123.0
    )
    assert legacy.mentions == 1
    assert legacy.first_seen == 0.0


def test_result_from_legacy_metadata() -> None:
    # Stored before mentions/first_seen existed: one mention, first seen then.
    result = PersonalMemory._result_from_document(
        "fato",
        {"speaker": "Lucas", "source": "voice", "timestamp": 123.0},
        None,
        "id-1",
    )
    assert result.mentions == 1
    assert result.first_seen == 123.0


def test_result_from_consolidated_metadata() -> None:
    result = PersonalMemory._result_from_document(
        "fato",
        {
            "speaker": "Lucas",
            "source": "voice",
            "timestamp": 200.0,
            "mentions": 3,
            "first_seen": 100.0,
        },
        None,
        "id-1",
    )
    assert result.mentions == 3
    assert result.first_seen == 100.0
    # Corrupt counts degrade to a single mention instead of crashing recall.
    broken = PersonalMemory._result_from_document(
        "fato", {"timestamp": 200.0, "mentions": "muitas"}, None, "id-2"
    )
    assert broken.mentions == 1
    assert broken.first_seen == 200.0
