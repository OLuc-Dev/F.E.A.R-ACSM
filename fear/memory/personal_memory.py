from __future__ import annotations

import hashlib
import math
import time
import unicodedata
from dataclasses import dataclass
from typing import Any

from fear.memory.embedding import LocalEmbedding
from fear.memory.graph import MAX_GRAPH_NODES, MemoryGraph, build_memory_graph


@dataclass(slots=True)
class PersonalMemoryResult:
    """A memory retrieved from the personal memory store.

    ``timestamp`` is when the memory was last (re)stated; ``first_seen`` is when
    it was first stored and ``mentions`` how many times it was stated. Legacy
    memories stored before those fields existed read back as ``mentions=1``
    and ``first_seen=timestamp``.
    """

    text: str
    speaker: str
    source: str
    timestamp: float
    id: str = ""
    distance: float | None = None
    metadata: dict[str, Any] | None = None
    mentions: int = 1
    first_seen: float = 0.0


# Reranking weights (see ``memory_score``). Relevance dominates: a clearly
# closer memory always beats recency + reinforcement combined.
_RECENCY_HALF_LIFE_DAYS = 90.0
_SECONDS_PER_DAY = 86_400.0
_RELEVANCE_WEIGHT = 3.0
_RECENCY_WEIGHT = 0.5
_MENTIONS_WEIGHT = 0.15
_MENTIONS_LOG_CAP = 3.0  # reinforcement stops growing at 8 mentions

# Only conversational memories are consolidated. Indexed content (Obsidian
# paragraphs, reference/web material, anything unknown) is left untouched:
# deleting a duplicate there could fight the watcher that re-indexes it or
# erase provenance the index owns.
_CONSOLIDATABLE_SOURCES = frozenset(
    {
        "assistant_reply",
        "briefing",
        "calendar",
        "conversation",
        "instant",
        "manual",
        "music",
        "reminder",
        "voice",
    }
)


def normalize_memory_text(text: str) -> str:
    """Fold text for exact-duplicate comparison: case, accents and punctuation
    are dropped and whitespace collapsed, so "Gosto de CAFÉ!!" and
    "gosto de cafe" compare equal. Word order and wording still matter."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    folded = "".join(char for char in decomposed if not unicodedata.combining(char))
    spaced = "".join(char if char.isalnum() else " " for char in folded)
    return " ".join(spaced.split())


def memory_score(result: PersonalMemoryResult, now: float | None = None) -> float:
    """Rank one memory: semantic relevance, then recency, then reinforcement.

    ``distance`` is Chroma's (smaller is closer); a missing distance counts as
    neutral (0.5 relevance). Recency decays with a ~90-day half-life over the
    last-stated ``timestamp``. ``mentions`` reinforces logarithmically with a
    cap, so a fact repeated a hundred times cannot drown out a closer match.
    """
    if result.distance is None:
        relevance = 0.5
    else:
        relevance = 1.0 / (1.0 + max(result.distance, 0.0))
    moment = time.time() if now is None else now
    if result.timestamp > 0:
        age_days = max(moment - result.timestamp, 0.0) / _SECONDS_PER_DAY
        recency = 0.5 ** (age_days / _RECENCY_HALF_LIFE_DAYS)
    else:
        recency = 0.0
    mentions = max(result.mentions, 1)
    reinforcement = min(math.log2(mentions), _MENTIONS_LOG_CAP)
    return (
        _RELEVANCE_WEIGHT * relevance + _RECENCY_WEIGHT * recency + _MENTIONS_WEIGHT * reinforcement
    )


def rerank_memories(
    results: list[PersonalMemoryResult], now: float | None = None
) -> list[PersonalMemoryResult]:
    """Order memories by ``memory_score``, best first.

    The sort is stable: equal scores keep the incoming (semantic) order, so
    the outcome is deterministic for a given candidate pool.
    """
    moment = time.time() if now is None else now
    return sorted(results, key=lambda item: memory_score(item, moment), reverse=True)


def _mentions_from_metadata(metadata: dict[str, Any]) -> int:
    """Stored mention count; legacy/invalid metadata counts as one mention."""
    try:
        return max(int(metadata.get("mentions", 1)), 1)
    except (TypeError, ValueError):
        return 1


def _first_seen_from_metadata(metadata: dict[str, Any], timestamp: float) -> float:
    """Stored first-seen time; legacy memories fall back to their timestamp."""
    try:
        first_seen = float(metadata.get("first_seen", 0.0) or 0.0)
    except (TypeError, ValueError):
        first_seen = 0.0
    return first_seen if first_seen > 0 else timestamp


class PersonalMemory:
    """
    Persistent personal memory backed by ChromaDB.

    Stores important statements with speaker, timestamp, and source metadata.
    Sources can be voice, obsidian, web, manual, or another local integration.
    """

    def __init__(
        self,
        *,
        path: str = "data/chroma",
        collection_name: str = "personal_memory",
        embedding: LocalEmbedding | None = None,
    ) -> None:
        import chromadb

        self.path = path
        self.collection_name = collection_name
        # Share one embedder across stores when provided; otherwise make our own.
        self.embedding = embedding or LocalEmbedding()

        self._client = chromadb.PersistentClient(
            path=self.path,
            # Chroma phones home with usage events by default; memory stays local.
            settings=chromadb.config.Settings(anonymized_telemetry=False),
        )
        self._collection = self._client.get_or_create_collection(name=self.collection_name)

    def add_memory(self, text: str, speaker: str, source: str, user_id: str = "") -> str:
        """Store one memory (deduped by content) and return its id.

        When ``user_id`` is set the memory belongs to that user: it is stored
        under a user-scoped id and only surfaces in that user's queries. An empty
        ``user_id`` keeps the original single-user behaviour (and id shape).
        """
        clean_text = text.strip()
        if not clean_text:
            raise ValueError("text cannot be empty")

        now = time.time()
        # Content-addressed id: re-saying the same thing updates that entry in
        # place instead of piling up duplicates that later crowd out real recall.
        # The user prefix keeps two people who say the same thing separate.
        digest = hashlib.sha1(clean_text.encode("utf-8")).hexdigest()[:16]
        prefix = f"{user_id}-" if user_id else ""
        memory_id = f"{prefix}{speaker}-{source}-{digest}"
        # A re-say reinforces the memory instead of resetting its origin:
        # keep when it was first heard and count the repetition.
        mentions = 1
        first_seen = now
        existing = self._collection.get(ids=[memory_id], include=["metadatas"])
        existing_metadatas = existing.get("metadatas") or []
        if existing_metadatas:
            old = dict(existing_metadatas[0] or {})
            mentions = _mentions_from_metadata(old) + 1
            try:
                old_timestamp = float(old.get("timestamp", 0.0) or 0.0)
            except (TypeError, ValueError):
                old_timestamp = 0.0
            first_seen = _first_seen_from_metadata(old, old_timestamp) or now
        metadata = {
            "speaker": speaker,
            "source": source,
            "timestamp": now,
            "user_id": user_id,
            "mentions": mentions,
            "first_seen": first_seen,
        }

        self._collection.upsert(
            ids=[memory_id],
            documents=[clean_text],
            embeddings=[self.embedding.embed(clean_text)],
            metadatas=[metadata],
        )

        return memory_id

    @staticmethod
    def _scope(user_id: str, speaker: str | None) -> dict[str, Any] | None:
        """Build a Chroma ``where`` filter from an optional user id + speaker.

        Chroma wants a single condition or an explicit ``$and`` of several, so
        this returns None (no filter), one condition, or the ``$and`` of both.
        """
        conditions: list[dict[str, Any]] = []
        if user_id:
            conditions.append({"user_id": user_id})
        if speaker:
            conditions.append({"speaker": speaker})
        if not conditions:
            return None
        if len(conditions) == 1:
            return conditions[0]
        return {"$and": conditions}

    def forget(self, memory_id: str) -> bool:
        """Delete a single memory by id; returns False for a blank id.

        Low-level and unconditional — it does not check ownership. Callers that
        act on a user's behalf must go through ``forget_for_user``.
        """
        if not memory_id:
            return False
        self._collection.delete(ids=[memory_id])
        return True

    @staticmethod
    def _owns(metadata: dict[str, Any] | None, user_id: str) -> bool:
        """Whether a memory with this metadata belongs to ``user_id``.

        Ownership is decided by ``metadata.user_id`` — never by the id's shape —
        so a memory claimed after accounts existed (its id keeps the old,
        prefix-less form) still counts as the user's. An empty caller id, or a
        memory with no owner, never matches (nothing to delete safely).
        """
        if not user_id or metadata is None:
            return False
        return metadata.get("user_id") == user_id

    def forget_for_user(self, memory_id: str, user_id: str) -> bool:
        """Delete a memory only if it belongs to ``user_id``; return whether it did.

        Looks the memory up and checks ownership by metadata, so:
        - a user's own memory (normal or claimed) is deleted -> True;
        - another user's memory, an unowned one, or a missing id -> False,
          and nothing is deleted.

        This is the safe entry point for the ``/memory/forget`` endpoint: a user
        can only ever forget their own memories, regardless of id shape.
        """
        if not memory_id or not user_id:
            return False
        raw = self._collection.get(ids=[memory_id], include=["metadatas"])
        metadatas = raw.get("metadatas") or []
        if not metadatas:
            return False  # no such memory
        if not self._owns(metadatas[0], user_id):
            return False  # not the owner (or unowned) — never delete
        return self.forget(memory_id)

    def forget_unowned(self, memory_id: str) -> bool:
        """Delete a memory only if it has no owner; return whether it did.

        The single-user counterpart of ``forget_for_user`` (which refuses an
        empty caller id): a memory with any ``metadata.user_id`` belongs to
        a signed-in user and is never deleted here, and a missing id or
        missing metadata deletes nothing. Ownership is re-checked at delete
        time, so a memory claimed after it was proposed survives.
        """
        if not memory_id:
            return False
        raw = self._collection.get(ids=[memory_id], include=["metadatas"])
        metadatas = raw.get("metadatas") or []
        if not metadatas or metadatas[0] is None:
            return False  # no such memory, or ownership cannot be proven
        if str(metadatas[0].get("user_id") or ""):
            return False  # owned by a signed-in user — never delete
        return self.forget(memory_id)

    def claim_unowned(self, user_id: str) -> int:
        """Attach every un-owned memory (no user_id) to a user; return the count.

        A one-time migration for memories created before accounts existed, so a
        user can keep the history F.E.A.R. already had for them.
        """
        if not user_id:
            return 0

        raw = self._collection.get(include=["metadatas"])
        ids = raw.get("ids", []) or []
        metadatas = raw.get("metadatas", []) or []

        claim_ids: list[str] = []
        claim_metadatas: list[dict[str, Any]] = []
        for index, memory_id in enumerate(ids):
            metadata = dict(metadatas[index] or {}) if index < len(metadatas) else {}
            if not metadata.get("user_id"):
                metadata["user_id"] = user_id
                claim_ids.append(str(memory_id))
                claim_metadatas.append(metadata)

        if claim_ids:
            self._collection.update(ids=claim_ids, metadatas=claim_metadatas)
        return len(claim_ids)

    def query_memories(
        self,
        query: str,
        n_results: int = 5,
        filter_by_speaker: str | None = None,
        user_id: str = "",
    ) -> list[PersonalMemoryResult]:
        """Search memories by semantic similarity, optionally scoped to a user.

        Fetches a wider semantic pool (up to 4x, capped at 50) and reranks it
        by relevance + recency + reinforcement, so a recent or often-repeated
        fact can outrank a marginally closer but stale one. Chroma tolerates a
        pool larger than the collection (it just returns what exists).
        """
        if not query.strip() or n_results <= 0:
            return []

        pool = min(n_results * 4, 50)
        raw = self._collection.query(
            query_embeddings=[self.embedding.embed(query)],
            n_results=pool,
            where=self._scope(user_id, filter_by_speaker),
        )

        return rerank_memories(self._format_results(raw))[:n_results]

    def get_facts_about_speaker(
        self, speaker: str, n_results: int = 10, user_id: str = ""
    ) -> list[PersonalMemoryResult]:
        """Return the most recent memories from a speaker, optionally scoped to a user."""
        return self._recent(self._scope(user_id, speaker), n_results)

    def recent_for_user(
        self, user_id: str, n_results: int = 20, include_assistant_replies: bool = True
    ) -> list[PersonalMemoryResult]:
        """Return all of a user's memories (any speaker), newest first.

        Powers the memory inspector, where a signed-in user should see everything
        they've told F.E.A.R. regardless of the speaker label on each entry.

        When ``include_assistant_replies`` is False, F.E.A.R.'s own replies
        (``source="assistant_reply"``) are dropped *before* the limit is applied,
        so they never crowd useful memories out of the returned window.
        """
        exclude = None if include_assistant_replies else {"assistant_reply"}
        return self._recent(self._scope(user_id, None), n_results, exclude_sources=exclude)

    def graph_for_user(self, user_id: str, limit: int = MAX_GRAPH_NODES) -> MemoryGraph:
        """The visual memory graph for one user: nodes + related-subject edges.

        Reads the embeddings already stored in Chroma (no model call, no new
        vectors) and links memories whose cosine similarity clears the graph
        threshold. Scoped twice over: the Chroma ``where`` asks only for this
        user's memories, and every row's metadata is re-checked in Python, so
        another user's (or an unowned) memory can never surface as a node or
        an edge endpoint. An empty ``user_id`` gets an empty graph.
        """
        capped = max(0, min(limit, MAX_GRAPH_NODES))
        if not user_id or capped == 0:
            return MemoryGraph(nodes=[], edges=[], total=0, limit=capped)

        raw = self._collection.get(
            where={"user_id": user_id},
            include=["documents", "metadatas", "embeddings"],
        )
        documents = raw.get("documents", []) or []
        metadatas = raw.get("metadatas", []) or []
        # Chroma returns embeddings as a numpy array: `or []` would raise on
        # its ambiguous truth value, so check for None explicitly.
        embeddings = raw.get("embeddings")
        if embeddings is None:
            embeddings = []
        ids = raw.get("ids", []) or []

        items: list[tuple[PersonalMemoryResult, list[float] | None]] = []
        for index, document in enumerate(documents):
            metadata = metadatas[index] if index < len(metadatas) else {}
            if not self._owns(metadata, user_id):
                continue  # belt and braces: never trust the filter alone
            memory_id = str(ids[index]) if index < len(ids) else ""
            embedding: list[float] | None = None
            if index < len(embeddings) and embeddings[index] is not None:
                try:
                    # Chroma may hand back numpy arrays; normalize to floats.
                    vector = embeddings[index]
                    if hasattr(vector, "tolist"):
                        vector = vector.tolist()
                    embedding = [float(value) for value in vector]
                except (TypeError, ValueError):
                    embedding = None
            result = self._result_from_document(str(document), metadata, None, memory_id)
            items.append((result, embedding))

        return build_memory_graph(items, limit=capped)

    def memories_between(
        self, user_id: str, start: float, end: float
    ) -> list[PersonalMemoryResult]:
        """One owner's memories stated in ``[start, end)``, oldest first.

        Powers the Obsidian diary (fear/diary.py). Scoped like the graph:
        the Chroma ``where`` asks only for this user's memories and every
        row's metadata is re-checked in Python. An empty ``user_id`` means
        the single-user run and matches only unowned memories — never a
        signed-in user's.
        """
        if end <= start:
            return []
        raw = self._collection.get(
            where={"user_id": user_id} if user_id else None,
            include=["documents", "metadatas"],
        )
        documents = raw.get("documents", []) or []
        metadatas = raw.get("metadatas", []) or []
        ids = raw.get("ids", []) or []
        results: list[PersonalMemoryResult] = []
        for index, document in enumerate(documents):
            metadata = metadatas[index] if index < len(metadatas) else {}
            if str((metadata or {}).get("user_id") or "") != user_id:
                continue  # belt and braces: never trust the filter alone
            memory_id = str(ids[index]) if index < len(ids) else ""
            result = self._result_from_document(str(document), metadata, None, memory_id)
            if start <= result.timestamp < end:
                results.append(result)
        results.sort(key=lambda item: item.timestamp)
        return results

    def _recent(
        self,
        where: dict[str, Any] | None,
        n_results: int,
        exclude_sources: set[str] | None = None,
    ) -> list[PersonalMemoryResult]:
        # Fetch the matching memories, then sort by timestamp and take the
        # newest. Applying a Chroma `limit` before sorting would return an
        # arbitrary subset rather than the most recent facts.
        raw = self._collection.get(where=where, include=["documents", "metadatas"])

        documents = raw.get("documents", []) or []
        metadatas = raw.get("metadatas", []) or []
        ids = raw.get("ids", []) or []
        results: list[PersonalMemoryResult] = []

        for index, document in enumerate(documents):
            metadata = metadatas[index] if index < len(metadatas) else {}
            memory_id = str(ids[index]) if index < len(ids) else ""
            results.append(self._result_from_document(str(document), metadata, None, memory_id))

        # Drop excluded sources before the limit, so they don't eat the window.
        if exclude_sources:
            results = [item for item in results if item.source not in exclude_sources]

        results.sort(key=lambda item: item.timestamp, reverse=True)
        return results[:n_results]

    def consolidate(self, user_id: str = "") -> dict[str, int]:
        """Merge exact duplicates (after normalization) within one owner scope.

        Only conversational sources are touched (see
        ``_CONSOLIDATABLE_SOURCES``); indexed Obsidian/reference content and
        unknown sources are never deleted. Memories are grouped by speaker +
        normalized text, so nothing ever merges across users or speakers, and
        an empty ``user_id`` only considers unowned (single-user) memories —
        never a signed-in user's. This is hygiene, not forgetting: only
        normalized-identical duplicates merge, nothing is dropped for age or
        low relevance.

        The survivor is the most-mentioned (then most recent) copy; it keeps
        its own text/source, sums the mentions, and spans the group's
        first_seen..timestamp. Returns ``{"groups": ..., "removed": ...}``.
        A full scan, so call it opportunistically — not on the per-turn path.
        """
        raw = self._collection.get(include=["documents", "metadatas"])
        documents = raw.get("documents", []) or []
        metadatas = raw.get("metadatas", []) or []
        ids = raw.get("ids", []) or []

        groups: dict[tuple[str, str], list[PersonalMemoryResult]] = {}
        for index, document in enumerate(documents):
            metadata = dict(metadatas[index] or {}) if index < len(metadatas) else {}
            if str(metadata.get("user_id") or "") != user_id:
                continue  # another owner's (or an owned) memory: never touch
            if str(metadata.get("source", "unknown")) not in _CONSOLIDATABLE_SOURCES:
                continue
            normalized = normalize_memory_text(str(document))
            if not normalized:
                continue
            memory_id = str(ids[index]) if index < len(ids) else ""
            if not memory_id:
                continue
            result = self._result_from_document(str(document), metadata, None, memory_id)
            groups.setdefault((result.speaker, normalized), []).append(result)

        merged_groups = 0
        removed = 0
        for members in groups.values():
            if len(members) < 2:
                continue
            # Most-mentioned, then most recent, then id: deterministic winner.
            winner = max(members, key=lambda item: (item.mentions, item.timestamp, item.id))
            losers = [item for item in members if item.id != winner.id]
            metadata = dict(winner.metadata or {})
            metadata.update(
                {
                    "speaker": winner.speaker,
                    "source": winner.source,
                    "user_id": user_id,
                    "mentions": sum(item.mentions for item in members),
                    "first_seen": min(
                        (
                            value
                            for item in members
                            if (value := item.first_seen or item.timestamp) > 0
                        ),
                        default=max(item.timestamp for item in members),
                    ),
                    "timestamp": max(item.timestamp for item in members),
                }
            )
            # Update the survivor before deleting, so a failure mid-merge
            # cannot lose the combined count/origin.
            self._collection.update(ids=[winner.id], metadatas=[metadata])
            self._collection.delete(ids=[item.id for item in losers])
            merged_groups += 1
            removed += len(losers)

        return {"groups": merged_groups, "removed": removed}

    def _format_results(self, raw: dict[str, Any]) -> list[PersonalMemoryResult]:
        documents = raw.get("documents", [[]])[0] or []
        metadatas = raw.get("metadatas", [[]])[0] or []
        distances = raw.get("distances", [[]])[0] or []
        ids = raw.get("ids", [[]])[0] or []

        results: list[PersonalMemoryResult] = []
        for index, document in enumerate(documents):
            metadata = metadatas[index] if index < len(metadatas) else {}
            distance = distances[index] if index < len(distances) else None
            memory_id = str(ids[index]) if index < len(ids) else ""
            results.append(self._result_from_document(str(document), metadata, distance, memory_id))

        return results

    @staticmethod
    def _result_from_document(
        document: str,
        metadata: dict[str, Any] | None,
        distance: float | None,
        memory_id: str = "",
    ) -> PersonalMemoryResult:
        metadata = metadata or {}
        try:
            timestamp = float(metadata.get("timestamp", 0.0) or 0.0)
        except (TypeError, ValueError):
            timestamp = 0.0
        return PersonalMemoryResult(
            text=document,
            speaker=str(metadata.get("speaker", "unknown")),
            source=str(metadata.get("source", "unknown")),
            timestamp=timestamp,
            id=memory_id,
            distance=distance,
            metadata=metadata,
            mentions=_mentions_from_metadata(metadata),
            first_seen=_first_seen_from_metadata(metadata, timestamp),
        )


if __name__ == "__main__":
    memory = PersonalMemory()
    memory.add_memory("I like calm desktop assistants.", speaker="user", source="voice")
    for item in memory.query_memories("assistant preferences", filter_by_speaker="user"):
        print(item.speaker, item.source, item.text)
