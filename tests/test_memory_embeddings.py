"""Memory embedding lifecycle, semantic search, and backfill tests."""

from datetime import datetime, timezone
import hashlib
import unittest
from unittest.mock import patch

from sqlalchemy import select

from app.core.dependencies import get_default_user_id
from app.db.database import SessionLocal
from app.db.models.memory import Memory
from app.db.models.memory_embedding import MemoryEmbedding
from app.db.models.notification import NotificationOutbox
from app.db.models.user import User
from app.schemas.memory import MemoryUpdate, SemanticMemorySearchRequest
from app.services.embedding_service import EmbeddingServiceError
from app.services.memory_embedding_backfill_service import MemoryEmbeddingBackfillService
from app.services.memory_service import MemoryService
from app.tools.memory import semantic_search_memories


UTC = timezone.utc


class FakeEmbeddingService:
    model = "text-embedding-3-small"
    dimensions = 2
    batch_size = 10

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[list[str]] = []

    @staticmethod
    def content_hash(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    def embed_text(self, text: str) -> list[float]:
        return self.embed_texts([text])[0]

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if self.fail:
            raise EmbeddingServiceError("mocked OpenAI outage")
        self.calls.append(list(texts))
        return [[1.0, 0.0] if "car" in text.lower() else [0.0, 1.0] for text in texts]


class MemoryEmbeddingTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.session = SessionLocal()
        self.user_id = get_default_user_id(self.session)
        self.embedding_service = FakeEmbeddingService()
        self.service = MemoryService(self.session, self.embedding_service)
        self.memory_ids: list[int] = []

    def tearDown(self) -> None:
        for memory_id in self.memory_ids:
            self.service.delete_memory(self.user_id, memory_id)
        self.session.execute(
            NotificationOutbox.__table__.delete().where(
                NotificationOutbox.user_id == self.user_id
            )
        )
        self.session.commit()
        self.session.close()

    def _create(
        self,
        text: str,
        memory_type: str = "note",
        occurred_at: datetime | None = None,
    ) -> Memory:
        memory = self.service.create_memory(self.user_id, text, memory_type, occurred_at)
        self.memory_ids.append(memory.id)
        return memory

    def _embedding(self, memory_id: int) -> MemoryEmbedding | None:
        return self.session.scalar(
            select(MemoryEmbedding).where(MemoryEmbedding.memory_id == memory_id)
        )

    def test_create_persists_embedding_after_memory_commit(self) -> None:
        memory = self._create("car service appointment")

        embedding = self._embedding(memory.id)

        self.assertIsNotNone(embedding)
        assert embedding is not None
        self.assertEqual(embedding.user_id, self.user_id)
        self.assertEqual(embedding.embedding, [1.0, 0.0])
        self.assertEqual(embedding.content_hash, self.embedding_service.content_hash(memory.text))

    def test_embedding_failure_does_not_lose_memory(self) -> None:
        failing_service = FakeEmbeddingService(fail=True)
        service = MemoryService(self.session, failing_service)

        memory = service.create_memory(self.user_id, "car memory", "note")
        self.memory_ids.append(memory.id)

        self.assertIsNotNone(service.get_memory(self.user_id, memory.id))
        self.assertIsNone(self._embedding(memory.id))

    def test_text_update_regenerates_but_date_only_update_does_not(self) -> None:
        memory = self._create("car service appointment")
        self.assertEqual(len(self.embedding_service.calls), 1)

        self.service.update_memory(
            self.user_id,
            memory.id,
            MemoryUpdate(occurred_at=datetime(2026, 1, 1, tzinfo=UTC)),
        )
        self.assertEqual(len(self.embedding_service.calls), 1)

        self.service.update_memory(
            self.user_id, memory.id, MemoryUpdate(text="wine making plan")
        )
        self.assertEqual(len(self.embedding_service.calls), 2)
        embedding = self._embedding(memory.id)
        assert embedding is not None
        self.assertEqual(embedding.embedding, [0.0, 1.0])

    def test_delete_removes_embedding(self) -> None:
        memory = self._create("car insurance")
        self.assertTrue(self.service.delete_memory(self.user_id, memory.id))
        self.memory_ids.remove(memory.id)

        self.assertIsNone(self._embedding(memory.id))

    def test_backfill_is_idempotent_and_skips_current_vectors(self) -> None:
        failing_service = FakeEmbeddingService(fail=True)
        source_service = MemoryService(self.session, failing_service)
        first = source_service.create_memory(self.user_id, "car history", "note")
        second = source_service.create_memory(self.user_id, "wine history", "note")
        self.memory_ids.extend([first.id, second.id])

        stats = MemoryEmbeddingBackfillService(
            self.session, self.embedding_service
        ).run(batch_size=2)
        repeat = MemoryEmbeddingBackfillService(
            self.session, self.embedding_service
        ).run(batch_size=2)

        self.assertEqual(stats.embedded, 2)
        self.assertEqual(stats.failed, 0)
        self.assertEqual(repeat.embedded, 0)
        self.assertEqual(repeat.skipped_current, 2)
        self.assertEqual(
            len(self.session.scalars(select(MemoryEmbedding)).all()),
            2,
        )

    def test_semantic_search_applies_filters_limit_threshold_and_owner(self) -> None:
        car = self._create(
            "car inspection completed",
            "event",
            datetime(2026, 1, 2, tzinfo=UTC),
        )
        self._create(
            "wine fermentation notes",
            "idea",
            datetime(2026, 1, 3, tzinfo=UTC),
        )
        other_user = User()
        self.session.add(other_user)
        self.session.commit()
        other_service = MemoryService(self.session, self.embedding_service)
        private = other_service.create_memory(other_user.id, "car private", "event")

        results = self.service.semantic_search_memories(
            self.user_id,
            SemanticMemorySearchRequest(
                query="car",
                memory_type="event",
                occurred_from=datetime(2026, 1, 1, tzinfo=UTC),
                occurred_to=datetime(2026, 1, 31, tzinfo=UTC),
                limit=1,
                min_similarity=0.9,
            ),
            [1.0, 0.0],
            model=self.embedding_service.model,
            dimensions=self.embedding_service.dimensions,
        )

        self.assertEqual([result.memory.id for result in results], [car.id])
        self.assertEqual(results[0].similarity, 1.0)
        self.assertNotEqual(results[0].memory.id, private.id)
        other_service.delete_memory(other_user.id, private.id)
        self.session.execute(
            NotificationOutbox.__table__.delete().where(
                NotificationOutbox.user_id == other_user.id
            )
        )
        self.session.delete(other_user)
        self.session.commit()

    def test_semantic_tool_returns_similarity_and_respects_request_user(self) -> None:
        memory = self._create("car maintenance", "event")
        with patch("app.tools.memory.EmbeddingService", return_value=self.embedding_service):
            with patch("app.tools.memory.get_request_user_id", return_value=self.user_id):
                result = semantic_search_memories("car", limit=1)

        self.assertEqual(result["count"], 1)
        item = result["memories"][0]
        self.assertEqual(item["memory_id"], memory.id)
        self.assertEqual(item["similarity"], 1.0)
