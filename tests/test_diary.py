"""Obsidian diary: command parsing, note rendering, managed-block updates
that preserve the owner's own writing, the nightly gate, and the watcher
skipping the diary so it never feeds back into memory."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from fear.diary import DiaryService, build_diary_block, diary_path, is_diary_command
from fear.memory.obsidian_watcher import ObsidianMarkdownHandler, is_fear_diary
from fear.memory.personal_memory import PersonalMemoryResult

TZ = timezone(timedelta(hours=-3))
DAY = datetime(2026, 12, 30, 22, 0, tzinfo=TZ)  # a Wednesday


def _item(text: str, source: str, hour: int, minute: int = 0) -> PersonalMemoryResult:
    moment = DAY.replace(hour=hour, minute=minute)
    return PersonalMemoryResult(
        text=text, speaker="Lucas", source=source, timestamp=moment.timestamp()
    )


class FakeMemory:
    def __init__(self, items: list[PersonalMemoryResult]) -> None:
        self.items = items
        self.calls: list[tuple[str, float, float]] = []

    def memories_between(
        self, user_id: str, start: float, end: float
    ) -> list[PersonalMemoryResult]:
        self.calls.append((user_id, start, end))
        return [i for i in self.items if start <= i.timestamp < end]


@pytest.mark.parametrize(
    "text",
    [
        "escreve o diário de hoje",
        "atualiza meu diário",
        "gera o diário no Obsidian",
        "Fear, escreve o diário por favor",
        "pode salvar o diário do dia pra mim",
        "diário de hoje",
    ],
)
def test_diary_commands(text: str) -> None:
    assert is_diary_command(text)


@pytest.mark.parametrize(
    "text",
    [
        "o que é um diário?",
        "escreve um poema sobre o diário",
        "meu diário está no Obsidian",
        "quero escrever no meu diário amanhã",
    ],
)
def test_non_diary_sentences_fall_through(text: str) -> None:
    assert not is_diary_command(text)


def test_block_groups_by_kind_and_skips_machine_sources() -> None:
    block = build_diary_block(
        [
            _item("me lembra de treinar", "reminder", 18),
            _item("hoje fechei a venda do carro", "conversation", 10, 30),
            _item("resposta do F.E.A.R.", "assistant_reply", 10, 31),
            _item("nota indexada do vault", "obsidian", 9),
            _item("que horas são", "instant", 8),
            _item("pausa a música", "music", 20),
        ],
        DAY,
    )
    assert "- **10:30** — hoje fechei a venda do carro" in block
    assert "## Lembretes que você pediu" in block
    assert "- **18:00** — me lembra de treinar" in block
    assert "## Também rolou" in block
    assert "resposta do F.E.A.R." not in block
    assert "nota indexada" not in block
    assert "que horas" not in block


def test_write_today_creates_note_and_is_idempotent(tmp_path: Path) -> None:
    memory = FakeMemory([_item("treinei costas hoje", "conversation", 19)])
    service = DiaryService(memory)  # type: ignore[arg-type]
    result = service.write_today("u1", now=DAY, vault=tmp_path)
    assert result is not None and result.changed and result.entries == 1
    assert result.path == diary_path(tmp_path, DAY)
    note = result.path.read_text(encoding="utf-8")
    assert "fear_diary: true" in note
    assert "# Diário — 30/12/2026 — quarta-feira" in note
    assert "treinei costas hoje" in note
    # The day window asked of memory is exactly the local day.
    _user, start, end = memory.calls[0]
    assert end - start == 24 * 3600

    again = service.write_today("u1", now=DAY, vault=tmp_path)
    assert again is not None and not again.changed


def test_update_preserves_owner_writing_outside_the_block(tmp_path: Path) -> None:
    memory = FakeMemory([_item("primeira coisa", "conversation", 9)])
    service = DiaryService(memory)  # type: ignore[arg-type]
    result = service.write_today("u1", now=DAY, vault=tmp_path)
    assert result is not None
    with result.path.open("a", encoding="utf-8") as handle:
        handle.write("\n## Minhas notas\n\nNão apagar isto.\n")

    memory.items.append(_item("segunda coisa", "conversation", 21))
    updated = service.write_today("u1", now=DAY, vault=tmp_path)
    assert updated is not None and updated.changed and updated.entries == 2
    note = result.path.read_text(encoding="utf-8")
    assert "segunda coisa" in note
    assert "Não apagar isto." in note


def test_no_vault_no_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OBSIDIAN_VAULT_PATH", raising=False)
    service = DiaryService(FakeMemory([]))  # type: ignore[arg-type]
    assert service.write_today("u1", now=DAY) is None


def test_nightly_gate(tmp_path: Path) -> None:
    service = DiaryService(FakeMemory([]))  # type: ignore[arg-type]
    afternoon = DAY.replace(hour=15)
    assert service.maybe_write_tonight("u1", now=afternoon, vault=tmp_path) is None
    night = service.maybe_write_tonight("u1", now=DAY, vault=tmp_path)
    assert night is not None and night.entries == 0
    assert "Nada registrado" in night.path.read_text(encoding="utf-8")


def test_watcher_skips_the_diary(tmp_path: Path) -> None:
    assert is_fear_diary("---\nfear_diary: true\ndate: 2026-12-30\n---\n\n# Diário\n")
    assert not is_fear_diary("---\ntags: [diario]\n---\n\n# Nota comum\n")
    assert not is_fear_diary("# Sem frontmatter, fear_diary: true no texto\n")

    added: list[str] = []

    class Memory:
        def add_memory(self, text: str, **_kwargs: object) -> None:
            added.append(text)

    handler = ObsidianMarkdownHandler(memory=Memory())  # type: ignore[arg-type]
    diary = tmp_path / "2026-12-30.md"
    diary.write_text(
        "---\nfear_diary: true\n---\n\n## O que você me contou hoje\n\n"
        "- **19:00** — treinei costas hoje e foi um treino bem pesado\n",
        encoding="utf-8",
    )
    handler.index_markdown_file(diary)
    assert added == []
