"""Forget by voice ("esquece o que você sabe sobre X"): anchored parser,
the two-step confirmation, owner/source/relevance filtering, expiry, and
the brain integration on both reply paths.

Nothing here touches a real model or memory store: the service and the
brain get a fake memory that records queries, deletions and persists.
"""

from __future__ import annotations

import types

import pytest

from fear.forget_memory import ForgetMemoryService, parse_forget_command
from fear.memory.personal_memory import PersonalMemoryResult


@pytest.mark.parametrize(
    ("text", "action", "topic"),
    [
        ("esquece o que você sabe sobre meu endereço", "request", "meu endereco"),
        ("apaga da memória o que você sabe sobre o carro", "request", "o carro"),
        ("esquece que eu moro em Sumaré", "request", "eu moro em sumare"),
        ("apaga isso da memória: meu telefone", "request", "meu telefone"),
        ("apaga da memória meu telefone", "request", "meu telefone"),
        ("apaga meu endereço da memória", "request", "meu endereco"),
        ("Fear, esquece tudo o que você lembra sobre a viagem", "request", "a viagem"),
        ("quero que você esqueça o que sabe sobre meu trabalho", "request", "meu trabalho"),
        ("esquece isso", "no_topic", ""),
        ("esquece o que você sabe sobre mim", "no_topic", ""),
        ("apaga isso da memória", "no_topic", ""),
        ("esquece", "no_topic", ""),
        ("apaga essa memória", "no_topic", ""),
        ("apaga tudo", "bulk", ""),
        ("esquece tudo o que você sabe", "bulk", ""),
        ("apaga da memória tudo", "bulk", ""),
        ("confirma, apaga", "confirm", ""),
        ("cancela", "cancel", ""),
        ("não apaga", "cancel", ""),
        ("deixa pra lá", "cancel", ""),
    ],
)
def test_parse_forget_commands(text: str, action: str, topic: str) -> None:
    command = parse_forget_command(text)
    assert command is not None
    assert (command.action, command.topic) == (action, topic)


@pytest.mark.parametrize(
    "text",
    [
        "você esquece as coisas fácil?",
        "não esquece de me lembrar de comprar leite",
        "não esquece que amanhã tem reunião",
        "como faço pra apagar uma memória?",
        "esquece o guarda-chuva em casa não, hein",
        "apaga a luz da sala",
        "cancela o timer",
        "confirma o horário pra mim",
        "sim",
        "não",
        "",
    ],
)
def test_ambiguous_phrases_fall_through(text: str) -> None:
    assert parse_forget_command(text) is None


def _result(
    memory_id: str,
    text: str,
    *,
    source: str = "conversation",
    user_id: str | None = "",
    distance: float | None = 0.2,
) -> PersonalMemoryResult:
    return PersonalMemoryResult(
        text=text,
        speaker="Lucas",
        source=source,
        timestamp=1.0,
        id=memory_id,
        distance=distance,
        metadata=None if user_id is None else {"user_id": user_id, "source": source},
    )


class FakeMemory:
    """PersonalMemory stand-in: canned query hits, recorded deletions."""

    def __init__(self, hits: list[PersonalMemoryResult] | None = None) -> None:
        self.hits = hits or []
        self.by_topic: dict[str, list[PersonalMemoryResult]] = {}
        self.queries: list[tuple[str, int, str]] = []
        self.deleted: list[tuple[str, str]] = []  # (memory_id, scope) actually deleted
        self.refuse: set[str] = set()  # ids whose deletion reports False
        self.added: list[tuple[str, str, str]] = []

    def query_memories(self, query, n_results=5, filter_by_speaker=None, user_id=""):
        self.queries.append((query, n_results, user_id))
        return list(self.by_topic.get(query, self.hits))

    def forget_for_user(self, memory_id: str, user_id: str) -> bool:
        if memory_id in self.refuse:
            return False
        self.deleted.append((memory_id, user_id))
        return True

    def forget_unowned(self, memory_id: str) -> bool:
        if memory_id in self.refuse:
            return False
        self.deleted.append((memory_id, ""))
        return True

    def get_facts_about_speaker(self, speaker, n_results=10, user_id=""):
        return []

    def memories_between(self, user_id, start, end):
        return []

    def add_memory(self, text, speaker, source, user_id="") -> str:
        self.added.append((text, speaker, source))
        return f"fake-{len(self.added)}"


def _service(memory: FakeMemory, clock=None) -> ForgetMemoryService:
    return ForgetMemoryService(memory, clock=clock or (lambda: 1000.0))  # type: ignore[arg-type]


def test_proposal_lists_candidates_and_deletes_nothing_yet() -> None:
    memory = FakeMemory(
        [
            _result("m1", "moro na rua das Flores, 123"),
            _result("m2", "meu endereço de entrega é o do trabalho"),
        ]
    )
    service = _service(memory)
    reply = service.handle("esquece o que você sabe sobre meu endereço", key="Lucas", scope="")
    assert reply is not None
    assert "Achei 2 memórias" in reply
    assert "rua das Flores" in reply and "confirma, apaga" in reply
    assert memory.deleted == []  # proposal only; confirmation still required
    # The store was queried scoped to the (single-user) owner.
    assert memory.queries == [("meu endereco", 20, "")]


def test_confirmation_deletes_only_the_proposed() -> None:
    memory = FakeMemory(
        [
            _result("m1", "meu carro é um Celta verde", user_id="owner-1"),
            _result("m2", "o carro fica na garagem da minha mãe", user_id="owner-1"),
            _result("m3", "nota do vault sobre o carro", source="obsidian", user_id="owner-1"),
        ]
    )
    service = _service(memory)
    service.handle("esquece o que você sabe sobre meu carro", key="Lucas", scope="owner-1")
    reply = service.handle("confirma, apaga", key="Lucas", scope="owner-1")
    assert reply == "Apaguei 2 memórias sobre “meu carro”."
    # Obsidian content is never proposed, so never deleted; scope is passed.
    assert memory.deleted == [("m1", "owner-1"), ("m2", "owner-1")]


def test_single_user_deletes_through_unowned_path() -> None:
    memory = FakeMemory([_result("m1", "meu telefone é 9999")])
    service = _service(memory)
    service.handle("apaga da memória meu telefone", key="Lucas", scope="")
    reply = service.handle("confirma, apaga", key="Lucas", scope="")
    assert reply is not None and "Apaguei 1 memória" in reply
    assert memory.deleted == [("m1", "")]


def test_cancellation_keeps_everything() -> None:
    for cancel in ("cancela", "não apaga", "deixa pra lá"):
        memory = FakeMemory([_result("m1", "meu telefone é 9999")])
        service = _service(memory)
        service.handle("apaga da memória meu telefone", key="Lucas", scope="")
        reply = service.handle(cancel, key="Lucas", scope="")
        assert reply == "Cancelado — não apaguei nada."
        assert memory.deleted == []


def test_no_topic_asks_and_bulk_is_refused() -> None:
    memory = FakeMemory([_result("m1", "qualquer coisa")])
    service = _service(memory)
    reply = service.handle("esquece isso", key="Lucas", scope="")
    assert reply is not None and "Esquece o quê?" in reply
    reply = service.handle("apaga tudo", key="Lucas", scope="")
    assert reply is not None and "Não apago a memória toda" in reply
    assert memory.queries == [] and memory.deleted == []


def test_no_relevant_memory_leaves_no_pending() -> None:
    memory = FakeMemory(
        [
            # Nearest hit, but far away and no shared word with the topic.
            _result("m1", "gosto de café forte de manhã", distance=1.9),
            # No distance and no shared word: cannot judge, never propose.
            _result("m2", "torço pro Corinthians", distance=None),
        ]
    )
    service = _service(memory)
    reply = service.handle("esquece o que você sabe sobre meu cachorro", key="Lucas", scope="")
    assert reply is not None and "Não achei nada" in reply
    # A stray confirmation afterwards deletes nothing and falls through.
    assert service.handle("confirma, apaga", key="Lucas", scope="") is None
    assert memory.deleted == []


def test_lexical_match_counts_even_when_embedding_is_far() -> None:
    memory = FakeMemory([_result("m1", "meu cachorro se chama Rex", distance=1.9)])
    service = _service(memory)
    reply = service.handle("esquece o que você sabe sobre meu cachorro", key="Lucas", scope="")
    assert reply is not None and "Achei 1 memória" in reply and "Rex" in reply


def test_other_users_and_unprovable_memories_are_never_proposed() -> None:
    memory = FakeMemory(
        [
            _result("mine", "meu endereço é rua A"),
            _result("theirs", "meu endereço é rua B", user_id="someone-else"),
            _result("unknown", "meu endereço é rua C", user_id=None),
        ]
    )
    service = _service(memory)
    reply = service.handle("esquece o que você sabe sobre meu endereço", key="Lucas", scope="")
    assert reply is not None and "Achei 1 memória" in reply
    assert "rua B" not in reply and "rua C" not in reply  # not even revealed
    service.handle("confirma, apaga", key="Lucas", scope="")
    assert memory.deleted == [("mine", "")]


def test_at_most_five_candidates() -> None:
    memory = FakeMemory([_result(f"m{i}", f"fato {i} sobre o carro") for i in range(9)])
    service = _service(memory)
    reply = service.handle("esquece o que você sabe sobre o carro", key="Lucas", scope="")
    assert reply is not None and "Achei 5 memórias" in reply
    service.handle("confirma, apaga", key="Lucas", scope="")
    assert [memory_id for memory_id, _ in memory.deleted] == [f"m{i}" for i in range(5)]


def test_expired_confirmation_deletes_nothing() -> None:
    now = {"t": 1000.0}
    memory = FakeMemory([_result("m1", "meu telefone é 9999")])
    service = _service(memory, clock=lambda: now["t"])
    service.handle("apaga da memória meu telefone", key="Lucas", scope="")
    now["t"] += 121  # past the two-minute window
    reply = service.handle("confirma, apaga", key="Lucas", scope="")
    assert reply is not None and "expirou" in reply
    assert memory.deleted == []


def test_intervening_turn_abandons_the_proposal() -> None:
    memory = FakeMemory([_result("m1", "meu telefone é 9999")])
    service = _service(memory)
    service.handle("apaga da memória meu telefone", key="Lucas", scope="")
    assert service.handle("que horas são?", key="Lucas", scope="") is None
    assert service.handle("confirma, apaga", key="Lucas", scope="") is None
    assert memory.deleted == []


def test_new_request_replaces_the_pending_one() -> None:
    memory = FakeMemory()
    memory.by_topic = {
        "meu telefone": [_result("tel", "meu telefone é 9999")],
        "meu carro": [_result("car", "meu carro é um Celta")],
    }
    service = _service(memory)
    service.handle("apaga da memória meu telefone", key="Lucas", scope="")
    service.handle("esquece o que você sabe sobre meu carro", key="Lucas", scope="")
    service.handle("confirma, apaga", key="Lucas", scope="")
    assert memory.deleted == [("car", "")]  # only the latest proposal


def test_pending_is_per_speaker_and_scope() -> None:
    memory = FakeMemory([_result("m1", "meu telefone é 9999")])
    service = _service(memory)
    service.handle("apaga da memória meu telefone", key="Lucas", scope="")
    # Another speaker confirming deletes nothing (and falls through).
    assert service.handle("confirma, apaga", key="Outra", scope="") is None
    assert memory.deleted == []
    # The owner's own confirmation still works.
    assert service.handle("confirma, apaga", key="Lucas", scope="") is not None
    assert memory.deleted == [("m1", "")]


def test_partial_deletion_is_reported_honestly() -> None:
    memory = FakeMemory([_result("m1", "meu carro é um Celta"), _result("m2", "o carro é verde")])
    memory.refuse = {"m2"}  # already gone / ownership changed at delete time
    service = _service(memory)
    service.handle("esquece o que você sabe sobre meu carro", key="Lucas", scope="")
    reply = service.handle("confirma, apaga", key="Lucas", scope="")
    assert reply is not None and "Apaguei 1 de 2" in reply
    assert memory.deleted == [("m1", "")]


def test_non_owner_falls_through_and_cannot_confirm() -> None:
    memory = FakeMemory([_result("m1", "meu telefone é 9999")])
    service = _service(memory)
    assert (
        service.handle("apaga da memória meu telefone", key="Visitante", scope="guest", allow=False)
        is None
    )
    assert memory.queries == []
    # Even with the owner's proposal pending, a non-owner turn neither
    # confirms nor cancels it.
    service.handle("apaga da memória meu telefone", key="Lucas", scope="")
    assert service.handle("confirma, apaga", key="Lucas", scope="", allow=False) is None
    assert memory.deleted == []
    assert service.handle("confirma, apaga", key="Lucas", scope="") is not None
    assert memory.deleted == [("m1", "")]


# --- the brain ---------------------------------------------------------------


class FakeClient:
    """Minimal AsyncOpenAI stand-in: fixed reply, streamable."""

    def __init__(self, reply: str = "resposta") -> None:
        async def create(*, model, messages, stream=False, max_tokens=None):
            if stream:

                async def gen():
                    yield types.SimpleNamespace(
                        choices=[types.SimpleNamespace(delta=types.SimpleNamespace(content=reply))]
                    )

                return gen()
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=reply))]
            )

        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=create))


def _brain(tmp_path, memory: FakeMemory):
    from fear.brain.async_conversation import AsyncConversationalBrain
    from fear.config import Settings

    brain = AsyncConversationalBrain(
        settings=Settings(
            openrouter_api_key="",
            ollama_url="",
            desktop_settings_path=str(tmp_path / "desktop.json"),
        ),
        memory=memory,  # type: ignore[arg-type]
    )
    brain.client = FakeClient()  # type: ignore[assignment]
    return brain


@pytest.mark.parametrize("streaming", [False, True])
async def test_brain_forget_flow_persists_nothing(tmp_path, streaming: bool) -> None:
    memory = FakeMemory([_result("m1", "meu endereço é rua das Flores, 123")])
    brain = _brain(tmp_path, memory)

    async def say(text: str) -> str:
        if streaming:
            session = await brain.open_stream(text, "Lucas")
            return "".join([chunk async for chunk in session.stream])
        result = await brain.process_command(text, "Lucas")
        assert not result.remembered  # the forget turn is never persisted
        return result.reply

    reply = await say("esquece o que você sabe sobre meu endereço")
    assert "Achei 1 memória" in reply and "confirma, apaga" in reply
    assert memory.deleted == [] and memory.added == []

    reply = await say("confirma, apaga")
    assert "Apaguei 1 memória" in reply
    assert memory.deleted == [("m1", "")]
    # Neither the request (with the topic) nor the replies were persisted,
    # so the diary — built from persisted memories — never sees them either.
    assert memory.added == []
    # And the topic stays out of the rolling dialogue window.
    assert brain._history_for("Lucas") == []


async def test_brain_reminder_phrase_is_not_a_forget(tmp_path) -> None:
    memory = FakeMemory([_result("m1", "comprar leite")])
    brain = _brain(tmp_path, memory)
    result = await brain.process_command("não esquece de me lembrar de comprar leite", "Lucas")
    assert "Apaguei" not in result.reply and "Achei" not in result.reply
    assert memory.deleted == []


async def test_brain_other_command_abandons_proposal(tmp_path) -> None:
    memory = FakeMemory([_result("m1", "meu telefone é 9999")])
    brain = _brain(tmp_path, memory)
    await brain.process_command("apaga da memória meu telefone", "Lucas")
    result = await brain.process_command("que horas são?", "Lucas")
    assert "Agora" in result.reply  # instant command still answered
    result = await brain.process_command("confirma, apaga", "Lucas")
    assert "Apaguei" not in result.reply  # proposal was abandoned
    assert memory.deleted == []


async def test_brain_non_owner_cannot_forget(tmp_path) -> None:
    from fear.brain.async_conversation import UserContext

    memory = FakeMemory([_result("m1", "meu telefone é 9999", user_id="guest")])
    brain = _brain(tmp_path, memory)
    guest = UserContext(user_id="guest", api_key="", is_owner=False)
    result = await brain.process_command(
        "esquece o que você sabe sobre meu telefone", "Visitante", user=guest
    )
    assert "Achei" not in result.reply
    assert memory.deleted == []
