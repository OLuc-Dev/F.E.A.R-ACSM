from __future__ import annotations

import math
from typing import Any

from fear.memory.graph import (
    MAX_GRAPH_NODES,
    build_memory_graph,
    cosine_similarity,
    summarize_memory_text,
)
from fear.memory.personal_memory import PersonalMemory, PersonalMemoryResult

NOW = 1_800_000_000.0
DAY = 86_400.0


def _result(memory_id: str, **overrides: Any) -> PersonalMemoryResult:
    fields: dict[str, Any] = {
        "id": memory_id,
        "text": f"memória {memory_id}",
        "speaker": "Lucas",
        "source": "conversation",
        "timestamp": NOW,
        "mentions": 1,
        "first_seen": NOW,
    }
    fields.update(overrides)
    return PersonalMemoryResult(**fields)


# --- pure graph logic (no chromadb, no model) -------------------------------


def test_cosine_similarity_basics() -> None:
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert cosine_similarity([1.0, 0.0], [-1.0, 0.0]) == -1.0


def test_cosine_similarity_rejects_unusable_vectors() -> None:
    assert cosine_similarity([], []) is None
    assert cosine_similarity([1.0], [1.0, 2.0]) is None
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) is None
    assert cosine_similarity([math.nan, 0.0], [1.0, 0.0]) is None
    assert cosine_similarity([math.inf, 0.0], [1.0, 0.0]) is None


def test_summarize_collapses_and_truncates_at_word_boundary() -> None:
    assert summarize_memory_text("  gosto   de\ncafé ") == "gosto de café"
    long_text = " ".join(["palavra"] * 60)
    summary = summarize_memory_text(long_text)
    assert len(summary) <= 180
    assert summary.endswith("…")
    assert "palavr…" not in summary  # never cuts a word in half


def test_edges_link_related_memories_only() -> None:
    graph = build_memory_graph(
        [
            (_result("cafe-1"), [1.0, 0.0]),
            (_result("cafe-2"), [0.9, 0.1]),  # same subject as cafe-1
            (_result("carro"), [0.0, 1.0]),  # orthogonal: unrelated
        ],
        now=NOW,
    )
    assert {node.id for node in graph.nodes} == {"cafe-1", "cafe-2", "carro"}
    assert [{edge.source, edge.target} for edge in graph.edges] == [{"cafe-1", "cafe-2"}]
    assert graph.edges[0].similarity > 0.9
    assert graph.total == 3


def test_threshold_is_respected() -> None:
    items = [(_result("a"), [1.0, 0.0]), (_result("b"), [0.6, 0.8])]  # cosine = 0.6
    assert build_memory_graph(items, threshold=0.5, now=NOW).edges
    assert build_memory_graph(items, threshold=0.7, now=NOW).edges == []


def test_nodes_without_usable_embedding_stay_isolated() -> None:
    graph = build_memory_graph(
        [
            (_result("sem-vetor"), None),
            (_result("vetor-zero"), [0.0, 0.0]),
            (_result("ok"), [1.0, 0.0]),
        ],
        now=NOW,
    )
    assert len(graph.nodes) == 3
    assert graph.edges == []


def test_assistant_replies_are_excluded_before_the_cap() -> None:
    graph = build_memory_graph(
        [
            (_result("resposta", source="assistant_reply"), [1.0, 0.0]),
            (_result("fato"), [1.0, 0.0]),
        ],
        limit=1,
        now=NOW,
    )
    assert [node.id for node in graph.nodes] == ["fato"]
    assert graph.total == 1


def test_limit_caps_nodes_and_reports_total() -> None:
    items = [
        (_result(f"m-{index}", timestamp=NOW - index * DAY), [1.0, 0.0]) for index in range(200)
    ]
    graph = build_memory_graph(items, limit=500, now=NOW)  # asked for more than the cap
    assert len(graph.nodes) == MAX_GRAPH_NODES == 120
    assert graph.limit == 120
    assert graph.total == 200
    # The most recent memories survive the cap.
    kept = {node.id for node in graph.nodes}
    assert "m-0" in kept
    assert "m-199" not in kept


def test_reinforced_memory_holds_its_place_over_a_newer_one() -> None:
    graph = build_memory_graph(
        [
            (_result("nova", timestamp=NOW, mentions=1), [1.0, 0.0]),
            (_result("reforcada", timestamp=NOW - 365 * DAY, mentions=8), [1.0, 0.0]),
            (_result("velha", timestamp=NOW - 365 * DAY, mentions=1), [1.0, 0.0]),
        ],
        limit=2,
        now=NOW,
    )
    assert {node.id for node in graph.nodes} == {"nova", "reforcada"}


def test_edges_per_node_are_capped_to_the_strongest() -> None:
    # One hub similar to everyone; each spoke also similar to the hub only.
    items = [(_result("hub"), [1.0, 0.0])]
    for index in range(10):
        angle = 0.05 * (index + 1)  # closer spokes first
        items.append((_result(f"spoke-{index}"), [math.cos(angle), math.sin(angle)]))
    graph = build_memory_graph(items, max_edges_per_node=3, now=NOW)
    # Each node nominates its 3 strongest links (union of both endpoints), so
    # the total stays far below the full 55-edge clique of 11 similar nodes.
    assert len(graph.edges) <= 11 * 3
    assert len(graph.edges) < 55
    pairs = [{edge.source, edge.target} for edge in graph.edges]
    assert {"hub", "spoke-0"} in pairs  # strongest link survives
    assert {"hub", "spoke-9"} not in pairs  # weakest hub link is pruned


def test_duplicate_and_blank_ids_are_dropped() -> None:
    graph = build_memory_graph(
        [
            (_result("a", text="primeira"), [1.0, 0.0]),
            (_result("a", text="duplicada"), [1.0, 0.0]),
            (_result(""), [1.0, 0.0]),
        ],
        now=NOW,
    )
    assert [node.text for node in graph.nodes] == ["primeira"]
    assert graph.total == 1


def test_node_carries_summary_date_and_mentions() -> None:
    graph = build_memory_graph(
        [(_result("a", text="x " * 200, mentions=5, first_seen=NOW - DAY), [1.0])],
        now=NOW,
    )
    node = graph.nodes[0]
    assert len(node.text) <= 180
    assert node.mentions == 5
    assert node.timestamp == NOW
    assert node.first_seen == NOW - DAY


# --- store scoping (fake collection, no chromadb) ---------------------------


class _FakeCollection:
    """Returns every row regardless of `where`, like a broken filter would."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.calls: list[dict[str, Any]] = []

    def get(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {
            "ids": [row["id"] for row in self.rows],
            "documents": [row["text"] for row in self.rows],
            "metadatas": [row["metadata"] for row in self.rows],
            "embeddings": [row["embedding"] for row in self.rows],
        }


def _store(rows: list[dict[str, Any]]) -> tuple[PersonalMemory, _FakeCollection]:
    memory = object.__new__(PersonalMemory)  # skip chromadb construction
    collection = _FakeCollection(rows)
    memory._collection = collection  # type: ignore[attr-defined]
    return memory, collection


def _row(memory_id: str, user_id: str, embedding: list[float] | None = None) -> dict[str, Any]:
    return {
        "id": memory_id,
        "text": f"texto {memory_id}",
        "metadata": {
            "speaker": "Lucas",
            "source": "conversation",
            "timestamp": NOW,
            "user_id": user_id,
            "mentions": 2,
            "first_seen": NOW - DAY,
        },
        "embedding": [1.0, 0.0] if embedding is None else embedding,
    }


def test_graph_for_user_never_leaks_another_users_memories() -> None:
    memory, collection = _store(
        [_row("minha-1", "u1"), _row("minha-2", "u1"), _row("dele", "u2"), _row("sem-dono", "")]
    )
    graph = memory.graph_for_user("u1")
    # Even though the fake collection ignored the filter, only u1 surfaces —
    # as nodes and as edge endpoints.
    assert {node.id for node in graph.nodes} == {"minha-1", "minha-2"}
    assert graph.total == 2
    for edge in graph.edges:
        assert edge.source in {"minha-1", "minha-2"}
        assert edge.target in {"minha-1", "minha-2"}
    # And the store still asked Chroma for exactly this user.
    assert collection.calls[0]["where"] == {"user_id": "u1"}
    assert "embeddings" in collection.calls[0]["include"]


def test_graph_for_user_with_empty_id_is_empty_and_touches_nothing() -> None:
    memory, collection = _store([_row("minha", "u1")])
    graph = memory.graph_for_user("")
    assert graph.nodes == []
    assert graph.edges == []
    assert collection.calls == []


class _NumpyLikeEmbeddings:
    """Chroma hands embeddings back as a numpy array: truthiness raises."""

    def __init__(self, vectors: list[list[float]]) -> None:
        self._vectors = vectors

    def __bool__(self) -> bool:
        raise ValueError("truth value is ambiguous")

    def __len__(self) -> int:
        return len(self._vectors)

    def __getitem__(self, index: int) -> Any:
        vector = self._vectors[index]

        class _Vector(list):  # noqa: FURB189 - tiny numpy stand-in
            def tolist(self) -> list[float]:
                return list(self)

        return _Vector(vector)


def test_graph_for_user_accepts_numpy_like_embeddings() -> None:
    memory, collection = _store([_row("a", "u1"), _row("b", "u1")])
    original_get = collection.get

    def get_with_array(**kwargs: Any) -> dict[str, Any]:
        raw = original_get(**kwargs)
        raw["embeddings"] = _NumpyLikeEmbeddings(raw["embeddings"])
        return raw

    collection.get = get_with_array  # type: ignore[method-assign]
    graph = memory.graph_for_user("u1")
    assert {node.id for node in graph.nodes} == {"a", "b"}
    assert len(graph.edges) == 1  # identical vectors link


def test_graph_for_user_respects_the_limit() -> None:
    memory, _ = _store([_row(f"m-{index}", "u1") for index in range(30)])
    graph = memory.graph_for_user("u1", limit=10)
    assert len(graph.nodes) == 10
    assert graph.total == 30
    assert graph.limit == 10
