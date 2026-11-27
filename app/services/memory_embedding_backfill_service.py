"""Idempotent batch backfill for memory embeddings."""

from __future__ import annotations

from dataclasses import dataclass
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.memory import Memory
from app.db.models.memory_embedding import MemoryEmbedding
from app.services.embedding_service import EmbeddingService, EmbeddingServiceError
from app.services.memory_service import MemoryService


logger = logging.getLogger(__name__)


@dataclass
class EmbeddingBackfillStats:
    """Progress counters returned even if individual batches fail."""

    scanned: int = 0
    skipped_current: int = 0
    embedded: int = 0
    failed: int = 0
    batches: int = 0


class MemoryEmbeddingBackfillService:
    """Fill missing or stale embeddings without duplicating model-specific rows."""

    def __init__(
        self,
        session: Session,
        embedding_service: EmbeddingService | None = None,
    ) -> None:
        self._session = session
        self._embedding_service = embedding_service or EmbeddingService()
        self._memory_service = MemoryService(session, self._embedding_service)

    def run(
        self,
        *,
        user_id: int | None = None,
        batch_size: int | None = None,
    ) -> EmbeddingBackfillStats:
        """Process existing memories in bounded batches and return progress."""
        effective_batch_size = batch_size or self._embedding_service.batch_size
        if effective_batch_size <= 0:
            raise ValueError("batch_size must be positive")
        if effective_batch_size > self._embedding_service.batch_size:
            raise ValueError("batch_size exceeds OPENAI_EMBEDDING_BATCH_SIZE")

        stats = EmbeddingBackfillStats()
        last_id = 0
        while True:
            statement = select(Memory).where(Memory.id > last_id)
            if user_id is not None:
                statement = statement.where(Memory.user_id == user_id)
            memories = list(
                self._session.scalars(statement.order_by(Memory.id).limit(effective_batch_size))
            )
            if not memories:
                return stats
            last_id = memories[-1].id
            stats.scanned += len(memories)
            stats.batches += 1

            hashes = {
                memory.id: self._embedding_service.content_hash(memory.text)
                for memory in memories
            }
            existing = {
                embedding.memory_id: embedding
                for embedding in self._session.scalars(
                    select(MemoryEmbedding).where(
                        MemoryEmbedding.memory_id.in_([memory.id for memory in memories]),
                        MemoryEmbedding.model == self._embedding_service.model,
                    )
                )
            }
            pending = [
                memory
                for memory in memories
                if not self._is_current(existing.get(memory.id), memory, hashes[memory.id])
            ]
            stats.skipped_current += len(memories) - len(pending)
            if not pending:
                continue

            try:
                vectors = self._embedding_service.embed_texts([memory.text for memory in pending])
                for memory, vector in zip(pending, vectors, strict=True):
                    self._memory_service.upsert_embedding(
                        memory,
                        vector,
                        model=self._embedding_service.model,
                        dimensions=self._embedding_service.dimensions,
                        content_hash=hashes[memory.id],
                        commit=False,
                    )
                self._session.commit()
                stats.embedded += len(pending)
                logger.info(
                    "Memory embedding backfill batch completed: scanned=%s embedded=%s skipped=%s",
                    len(memories),
                    len(pending),
                    len(memories) - len(pending),
                )
            except EmbeddingServiceError as error:
                self._session.rollback()
                stats.failed += len(pending)
                logger.warning(
                    "Memory embedding backfill batch failed: count=%s error_type=%s",
                    len(pending),
                    type(error).__name__,
                )

    def _is_current(
        self,
        embedding: MemoryEmbedding | None,
        memory: Memory,
        content_hash: str,
    ) -> bool:
        return (
            embedding is not None
            and embedding.user_id == memory.user_id
            and embedding.dimensions == self._embedding_service.dimensions
            and embedding.content_hash == content_hash
        )
