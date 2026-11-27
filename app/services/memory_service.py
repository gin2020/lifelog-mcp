"""Сервисный слой для работы с записями памяти."""

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import re
from uuid import uuid4

from sqlalchemy import cast, delete, func, literal, literal_column, select
from sqlalchemy.orm import Session

from app.db.models.memory import Memory
from app.db.models.memory_embedding import MemoryEmbedding
from app.schemas.memory import (
    MemorySearchRequest,
    MemoryTimelineRequest,
    MemoryUpdate,
    SemanticMemorySearchRequest,
)
from app.services.embedding_service import EmbeddingService
from app.services.notification_outbox_service import NotificationOutboxService


logger = logging.getLogger(__name__)

# Keep the regconfig a SQL constant, rather than a bound value, so PostgreSQL
# can match the query expression to the identically configured GIN index.
_FTS_CONFIG = literal_column("'simple'::regconfig")


@dataclass(frozen=True)
class MemorySearchResult:
    """A memory together with its relevance score, when a search has one."""

    memory: Memory
    relevance: float | None = None


@dataclass(frozen=True)
class SemanticMemorySearchResult:
    """A memory and its cosine-similarity score."""

    memory: Memory
    similarity: float


class MemoryService:
    """Provide ORM-backed operations for :class:`Memory` records."""

    def __init__(
        self,
        session: Session,
        embedding_service: EmbeddingService | None = None,
    ) -> None:
        """Initialize the service with an active SQLAlchemy session."""
        self._session = session
        self._embedding_service = embedding_service

    def create_memory(
        self,
        user_id: int,
        text: str,
        memory_type: str,
        occurred_at: datetime | None = None,
    ) -> Memory:
        """Create and persist a new memory."""
        logger.info(
            "MemoryService.create_memory started: user_id=%s text_length=%s memory_type=%r",
            user_id,
            len(text),
            memory_type,
        )
        try:
            now = datetime.now(timezone.utc)
            memory = Memory(
                user_id=user_id,
                uuid=uuid4(),
                created_at=now,
                updated_at=now,
                occurred_at=occurred_at,
                text=text,
                memory_type=memory_type,
            )
            logger.info("MemoryService.create_memory ORM object created")
            self._session.add(memory)
            logger.info("MemoryService.create_memory session.add completed")
            self._session.flush()
            NotificationOutboxService(self._session).enqueue_created(
                user_id=user_id,
                aggregate_type="memory",
                aggregate_id=memory.id,
                event_type="memory.created",
            )
            self._session.commit()
            logger.info(
                "MemoryService.create_memory session.commit completed: memory_id=%s",
                memory.id,
            )
            self._session.refresh(memory)
            logger.info(
                "MemoryService.create_memory session.refresh completed: memory_id=%s",
                memory.id,
            )
            self._try_refresh_embedding(memory)
            return memory
        except Exception:
            logger.exception("MemoryService.create_memory failed")
            try:
                self._session.rollback()
                logger.info("MemoryService.create_memory session.rollback completed")
            except Exception:
                logger.exception("MemoryService.create_memory session.rollback failed")
            raise

    def get_memory(
        self,
        user_id: int,
        memory_id: int,
    ) -> Memory | None:
        """Return a memory by its primary key, if it exists."""
        statement = select(Memory).where(
            Memory.id == memory_id,
            Memory.user_id == user_id,
        )
        return self._session.scalar(statement)

    def list_memories(
        self,
        user_id: int,
    ) -> list[Memory]:
        """Return all memories ordered by creation time."""
        statement = (
            select(Memory)
            .where(Memory.user_id == user_id)
            .order_by(Memory.created_at, Memory.id)
        )
        return list(self._session.scalars(statement))

    def search_memories(
        self,
        user_id: int,
        request: MemorySearchRequest,
    ) -> list[MemorySearchResult]:
        """Search owned memories by text and return the most relevant first.

        PostgreSQL uses its indexed full-text search expression.  The small
        SQLite fallback exists solely for the isolated test suite; production
        PostgreSQL queries never interpolate user input into SQL.
        """
        if self._session.bind is not None and self._session.bind.dialect.name == "postgresql":
            return self._postgresql_search(user_id, request)
        return self._portable_search(user_id, request)

    def memory_timeline(
        self,
        user_id: int,
        request: MemoryTimelineRequest,
    ) -> list[Memory]:
        """Return owned memories in chronological event-time order."""
        statement = select(Memory).where(
            Memory.user_id == user_id,
            Memory.occurred_at.is_not(None),
        )
        statement = self._apply_filters(
            statement,
            memory_type=request.memory_type,
            occurred_from=request.occurred_from,
            occurred_to=request.occurred_to,
        )
        statement = statement.order_by(Memory.occurred_at.asc(), Memory.id.asc()).limit(
            request.limit
        )
        return list(self._session.scalars(statement))

    def semantic_search_memories(
        self,
        user_id: int,
        request: SemanticMemorySearchRequest,
        query_embedding: list[float],
        *,
        model: str,
        dimensions: int,
    ) -> list[SemanticMemorySearchResult]:
        """Find owned memories nearest to a pre-generated query embedding."""
        if len(query_embedding) != dimensions:
            raise ValueError("query embedding dimensions do not match configuration")
        if self._session.bind is not None and self._session.bind.dialect.name == "postgresql":
            return self._postgresql_semantic_search(
                user_id, request, query_embedding, model=model, dimensions=dimensions
            )
        return self._portable_semantic_search(
            user_id, request, query_embedding, model=model, dimensions=dimensions
        )

    def delete_memory(
        self,
        user_id: int,
        memory_id: int,
    ) -> bool:
        """Delete a memory and return whether it existed."""
        memory = self.get_memory(user_id, memory_id)
        if memory is None:
            return False

        try:
            self._session.execute(
                delete(MemoryEmbedding).where(
                    MemoryEmbedding.memory_id == memory.id,
                    MemoryEmbedding.user_id == user_id,
                )
            )
            self._session.delete(memory)
            NotificationOutboxService(self._session).enqueue_deleted(
                user_id=user_id,
                aggregate_type="memory",
                aggregate_id=memory_id,
                event_type="memory.deleted",
            )
            self._session.commit()
            return True
        except Exception:
            self._session.rollback()
            raise

    def update_memory(
        self,
        user_id: int,
        memory_id: int,
        changes: MemoryUpdate,
    ) -> Memory | None:
        """Update one owned memory and return it, if it exists."""
        memory = self.get_memory(user_id, memory_id)
        if memory is None:
            return None

        text_changed = "text" in changes.model_fields_set
        if changes.text is not None:
            memory.text = changes.text
        if changes.memory_type is not None:
            memory.memory_type = changes.memory_type
        if "occurred_at" in changes.model_fields_set:
            memory.occurred_at = changes.occurred_at
        memory.updated_at = datetime.now(timezone.utc)

        try:
            NotificationOutboxService(self._session).enqueue_updated(
                user_id=user_id,
                aggregate_type="memory",
                aggregate_id=memory.id,
                event_type="memory.updated",
            )
            self._session.commit()
            self._session.refresh(memory)
            if text_changed:
                self._try_refresh_embedding(memory)
            return memory
        except Exception:
            self._session.rollback()
            raise

    def _postgresql_search(
        self,
        user_id: int,
        request: MemorySearchRequest,
    ) -> list[MemorySearchResult]:
        """Run an indexed PostgreSQL FTS query with bound parameters."""
        vector = func.to_tsvector(_FTS_CONFIG, func.coalesce(Memory.text, ""))
        tsquery = func.websearch_to_tsquery(_FTS_CONFIG, request.query)
        relevance = func.ts_rank_cd(vector, tsquery).label("relevance")
        statement = select(Memory, relevance).where(
            Memory.user_id == user_id,
            vector.op("@@")(tsquery),
        )
        statement = self._apply_filters(
            statement,
            memory_type=request.memory_type,
            occurred_from=request.occurred_from,
            occurred_to=request.occurred_to,
        )
        statement = statement.order_by(
            relevance.desc(),
            Memory.occurred_at.desc().nullslast(),
            Memory.created_at.desc().nullslast(),
            Memory.id.desc(),
        ).limit(request.limit)
        return [
            MemorySearchResult(memory=memory, relevance=float(rank))
            for memory, rank in self._session.execute(statement)
        ]

    def _postgresql_semantic_search(
        self,
        user_id: int,
        request: SemanticMemorySearchRequest,
        query_embedding: list[float],
        *,
        model: str,
        dimensions: int,
    ) -> list[SemanticMemorySearchResult]:
        """Use pgvector cosine distance for exact semantic ranking."""
        from pgvector.sqlalchemy import Vector

        vector = cast(MemoryEmbedding.embedding, Vector())
        distance = vector.cosine_distance(query_embedding)
        similarity = (literal(1.0) - distance).label("similarity")
        statement = select(Memory, similarity).join(
            MemoryEmbedding, MemoryEmbedding.memory_id == Memory.id
        ).where(
            Memory.user_id == user_id,
            MemoryEmbedding.user_id == user_id,
            MemoryEmbedding.model == model,
            MemoryEmbedding.dimensions == dimensions,
        )
        statement = self._apply_filters(
            statement,
            memory_type=request.memory_type,
            occurred_from=request.occurred_from,
            occurred_to=request.occurred_to,
        )
        if request.min_similarity is not None:
            statement = statement.where((literal(1.0) - distance) >= request.min_similarity)
        statement = statement.order_by(
            similarity.desc(),
            Memory.occurred_at.desc().nullslast(),
            Memory.created_at.desc().nullslast(),
            Memory.id.desc(),
        ).limit(request.limit)
        return [
            SemanticMemorySearchResult(memory=memory, similarity=float(score))
            for memory, score in self._session.execute(statement)
        ]

    def _portable_search(
        self,
        user_id: int,
        request: MemorySearchRequest,
    ) -> list[MemorySearchResult]:
        """Deterministic non-PostgreSQL fallback used by local SQLite tests."""
        statement = select(Memory).where(Memory.user_id == user_id)
        statement = self._apply_filters(
            statement,
            memory_type=request.memory_type,
            occurred_from=request.occurred_from,
            occurred_to=request.occurred_to,
        )
        terms = re.findall(r"\w+", request.query.lower(), flags=re.UNICODE)
        results: list[MemorySearchResult] = []
        for memory in self._session.scalars(statement):
            text = memory.text.lower()
            score = sum(text.count(term) for term in terms)
            if score:
                results.append(MemorySearchResult(memory=memory, relevance=float(score)))
        results.sort(
            key=lambda result: (
                -(result.relevance or 0),
                -self._timestamp(result.memory.occurred_at),
                -self._timestamp(result.memory.created_at),
                -result.memory.id,
            ),
        )
        return results[: request.limit]

    def _portable_semantic_search(
        self,
        user_id: int,
        request: SemanticMemorySearchRequest,
        query_embedding: list[float],
        *,
        model: str,
        dimensions: int,
    ) -> list[SemanticMemorySearchResult]:
        """SQLite-only exact cosine fallback for isolated unit tests."""
        statement = select(Memory, MemoryEmbedding.embedding).join(
            MemoryEmbedding, MemoryEmbedding.memory_id == Memory.id
        ).where(
            Memory.user_id == user_id,
            MemoryEmbedding.user_id == user_id,
            MemoryEmbedding.model == model,
            MemoryEmbedding.dimensions == dimensions,
        )
        statement = self._apply_filters(
            statement,
            memory_type=request.memory_type,
            occurred_from=request.occurred_from,
            occurred_to=request.occurred_to,
        )
        results: list[SemanticMemorySearchResult] = []
        for memory, vector in self._session.execute(statement):
            similarity = self._cosine_similarity(query_embedding, vector)
            if request.min_similarity is None or similarity >= request.min_similarity:
                results.append(SemanticMemorySearchResult(memory=memory, similarity=similarity))
        results.sort(
            key=lambda result: (
                -result.similarity,
                -self._timestamp(result.memory.occurred_at),
                -self._timestamp(result.memory.created_at),
                -result.memory.id,
            )
        )
        return results[: request.limit]

    def embedding_is_current(self, memory: Memory, *, model: str, content_hash: str) -> bool:
        """Check whether a memory already has the current model/text vector."""
        embedding = self._session.scalar(
            select(MemoryEmbedding).where(
                MemoryEmbedding.memory_id == memory.id,
                MemoryEmbedding.model == model,
            )
        )
        return (
            embedding is not None
            and embedding.user_id == memory.user_id
            and embedding.dimensions == self._get_embedding_service().dimensions
            and embedding.content_hash == content_hash
        )

    def upsert_embedding(
        self,
        memory: Memory,
        vector: list[float],
        *,
        model: str,
        dimensions: int,
        content_hash: str,
        commit: bool = True,
    ) -> MemoryEmbedding:
        """Create or replace one model-specific embedding without touching text."""
        if len(vector) != dimensions:
            raise ValueError("embedding dimensions do not match configured dimensions")
        embedding = self._session.scalar(
            select(MemoryEmbedding).where(
                MemoryEmbedding.memory_id == memory.id,
                MemoryEmbedding.model == model,
            )
        )
        if embedding is None:
            embedding = MemoryEmbedding(
                memory_id=memory.id,
                user_id=memory.user_id,
                model=model,
                dimensions=dimensions,
                embedding=vector,
                content_hash=content_hash,
            )
            self._session.add(embedding)
        else:
            embedding.user_id = memory.user_id
            embedding.dimensions = dimensions
            embedding.embedding = vector
            embedding.content_hash = content_hash
        if commit:
            self._session.commit()
            self._session.refresh(embedding)
        return embedding

    def _try_refresh_embedding(self, memory: Memory) -> None:
        """Best-effort post-commit indexing: memory durability always wins."""
        try:
            service = self._get_embedding_service()
            content_hash = service.content_hash(memory.text)
            if self.embedding_is_current(memory, model=service.model, content_hash=content_hash):
                return
            vector = service.embed_text(memory.text)
            self.upsert_embedding(
                memory,
                vector,
                model=service.model,
                dimensions=service.dimensions,
                content_hash=content_hash,
            )
        except Exception as error:
            self._session.rollback()
            logger.warning(
                "Memory embedding refresh failed: memory_id=%s error_type=%s",
                memory.id,
                type(error).__name__,
            )

    def _get_embedding_service(self) -> EmbeddingService:
        if self._embedding_service is None:
            self._embedding_service = EmbeddingService()
        return self._embedding_service

    @staticmethod
    def _apply_filters(statement, *, memory_type, occurred_from, occurred_to):
        """Add only bound, deterministic filters shared by reads."""
        if memory_type is not None:
            statement = statement.where(Memory.memory_type == memory_type)
        if occurred_from is not None:
            statement = statement.where(Memory.occurred_at >= occurred_from)
        if occurred_to is not None:
            statement = statement.where(Memory.occurred_at <= occurred_to)
        return statement

    @staticmethod
    def _timestamp(value: datetime | None) -> float:
        """Produce a comparable sort value for SQLite and PostgreSQL datetimes."""
        return value.timestamp() if value is not None else 0.0

    @staticmethod
    def _cosine_similarity(left: list[float], right: list[float]) -> float:
        """Calculate cosine similarity for the SQLite test-only fallback."""
        if len(left) != len(right):
            raise ValueError("embedding vectors must have matching dimensions")
        left_norm = sum(value * value for value in left) ** 0.5
        right_norm = sum(value * value for value in right) ** 0.5
        if left_norm == 0 or right_norm == 0:
            raise ValueError("embedding vectors must not be zero vectors")
        return sum(a * b for a, b in zip(left, right, strict=True)) / (left_norm * right_norm)
