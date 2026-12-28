from __future__ import annotations

import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fear.memory.personal_memory import PersonalMemoryResult

# The graph is a map, not an export: cap the nodes so the layout stays
# readable and the pairwise similarity pass stays cheap (120² / 2 pairs).
MAX_GRAPH_NODES = 120
# Cosine similarity over the stored MiniLM embeddings. Below ~0.35 two
# memories usually share only generic wording; above it they tend to be
# about the same subject, which is what an edge should mean.
DEFAULT_SIMILARITY_THRESHOLD = 0.35
# A node keeps only its strongest links, so one hub memory cannot turn the
# whole map into a hairball.
MAX_EDGES_PER_NODE = 4
_SUMMARY_LIMIT = 180
_RECENCY_HALF_LIFE_DAYS = 90.0
_SECONDS_PER_DAY = 86_400.0
_MENTIONS_LOG_CAP = 3.0  # reinforcement stops growing at 8 mentions


@dataclass(frozen=True, slots=True)
class MemoryGraphNode:
    """One memory as a graph node (summary text, never the raw embedding)."""

    id: str
    text: str
    source: str
    timestamp: float
    first_seen: float
    mentions: int


@dataclass(frozen=True, slots=True)
class MemoryGraphEdge:
    """A related-subject link between two nodes, by embedding similarity."""

    source: str
    target: str
    similarity: float


@dataclass(frozen=True, slots=True)
class MemoryGraph:
    """Nodes + edges for one user, plus how many memories were eligible."""

    nodes: list[MemoryGraphNode]
    edges: list[MemoryGraphEdge]
    total: int
    limit: int


def summarize_memory_text(text: str, limit: int = _SUMMARY_LIMIT) -> str:
    """Collapse whitespace and truncate at a word boundary for node labels."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    cut = collapsed[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,.;:")
    return f"{cut or collapsed[: limit - 1]}…"


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float | None:
    """Cosine similarity, or None for unusable vectors (empty, mismatched,
    non-finite, or zero) — such memories simply stay unlinked nodes."""
    if not left or len(left) != len(right):
        return None
    dot = 0.0
    left_norm = 0.0
    right_norm = 0.0
    for a, b in zip(left, right, strict=True):
        if not (math.isfinite(a) and math.isfinite(b)):
            return None
        dot += a * b
        left_norm += a * a
        right_norm += b * b
    if left_norm <= 0.0 or right_norm <= 0.0:
        return None
    return dot / (math.sqrt(left_norm) * math.sqrt(right_norm))


def _selection_score(result: PersonalMemoryResult, now: float) -> float:
    """Rank memories for the node cap: recent and/or reinforced wins.

    Recency decays with a ~90-day half-life (same as recall reranking);
    mentions reinforce logarithmically with a cap, so a fact repeated often
    can hold its place on the map even when it is not the newest.
    """
    if result.timestamp > 0:
        age_days = max(now - result.timestamp, 0.0) / _SECONDS_PER_DAY
        recency = 0.5 ** (age_days / _RECENCY_HALF_LIFE_DAYS)
    else:
        recency = 0.0
    reinforcement = min(math.log2(max(result.mentions, 1)), _MENTIONS_LOG_CAP)
    return recency + 0.35 * reinforcement


def build_memory_graph(
    items: Sequence[tuple[PersonalMemoryResult, Sequence[float] | None]],
    *,
    limit: int = MAX_GRAPH_NODES,
    threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    max_edges_per_node: int = MAX_EDGES_PER_NODE,
    now: float | None = None,
) -> MemoryGraph:
    """Build the graph from one user's memories and their stored embeddings.

    Pure and deterministic: no model call, no new embedding — the vectors the
    store already keeps are compared pairwise. F.E.A.R.'s own replies
    (``assistant_reply``) are excluded, mirroring the memory inspector, and
    they never eat slots in the node cap. Callers are responsible for only
    passing the requesting user's memories; this function never widens scope.
    """
    capped_limit = max(0, min(limit, MAX_GRAPH_NODES))
    moment = time.time() if now is None else now

    # Dedupe by id (first copy wins) and drop blank ids / own replies before
    # counting, so `total` is the honest eligible count.
    seen: set[str] = set()
    eligible: list[tuple[PersonalMemoryResult, Sequence[float] | None]] = []
    for result, embedding in items:
        if not result.id or result.id in seen or result.source == "assistant_reply":
            continue
        seen.add(result.id)
        eligible.append((result, embedding))

    ranked = sorted(
        eligible,
        key=lambda item: (_selection_score(item[0], moment), item[0].timestamp, item[0].id),
        reverse=True,
    )
    selected = ranked[:capped_limit]

    nodes = [
        MemoryGraphNode(
            id=result.id,
            text=summarize_memory_text(result.text),
            source=result.source,
            timestamp=result.timestamp,
            first_seen=result.first_seen or result.timestamp,
            mentions=max(result.mentions, 1),
        )
        for result, _ in selected
    ]

    # Candidate edges above the threshold, then keep each node's strongest
    # links (union of both endpoints' top lists) under a global cap.
    candidates: list[MemoryGraphEdge] = []
    for index, (left, left_embedding) in enumerate(selected):
        if left_embedding is None:
            continue
        for right, right_embedding in selected[index + 1 :]:
            if right_embedding is None:
                continue
            similarity = cosine_similarity(left_embedding, right_embedding)
            if similarity is not None and similarity >= threshold:
                candidates.append(
                    MemoryGraphEdge(
                        source=left.id,
                        target=right.id,
                        similarity=round(min(similarity, 1.0), 4),
                    )
                )

    per_node: dict[str, list[MemoryGraphEdge]] = {}
    for edge in candidates:
        per_node.setdefault(edge.source, []).append(edge)
        per_node.setdefault(edge.target, []).append(edge)
    kept: set[tuple[str, str]] = set()
    for links in per_node.values():
        strongest = sorted(links, key=lambda edge: (-edge.similarity, edge.source, edge.target))[
            : max(0, max_edges_per_node)
        ]
        kept.update((edge.source, edge.target) for edge in strongest)

    edges = sorted(
        (edge for edge in candidates if (edge.source, edge.target) in kept),
        key=lambda edge: (-edge.similarity, edge.source, edge.target),
    )[: capped_limit * 3]

    return MemoryGraph(nodes=nodes, edges=edges, total=len(eligible), limit=capped_limit)
