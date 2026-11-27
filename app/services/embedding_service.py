"""OpenAI-backed generation of validated text embeddings."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import hashlib
import logging
import time
from typing import Any

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, RateLimitError

from app.config.settings import Settings, get_settings


logger = logging.getLogger(__name__)


class EmbeddingServiceError(RuntimeError):
    """Embedding generation failed and can be retried by a later backfill."""


class EmbeddingConfigurationError(EmbeddingServiceError):
    """Embedding generation was requested without valid local configuration."""


class EmbeddingResponseError(EmbeddingServiceError):
    """OpenAI returned an embedding response that does not match configuration."""


class EmbeddingService:
    """Generate embeddings without logging personal source text or API secrets."""

    def __init__(
        self,
        settings: Settings | Any | None = None,
        client: OpenAI | Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings or get_settings()
        self._client = client
        self._sleep = sleep

    @property
    def model(self) -> str:
        """Configured embedding model name."""
        return self._settings.openai_embedding_model

    @property
    def dimensions(self) -> int:
        """Configured embedding vector dimensionality."""
        return self._settings.openai_embedding_dimensions

    @property
    def batch_size(self) -> int:
        """Configured maximum number of source texts per API request."""
        return self._settings.openai_embedding_batch_size

    @staticmethod
    def content_hash(text: str) -> str:
        """Return a stable SHA-256 digest used to detect changed source text."""
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def embed_text(self, text: str) -> list[float]:
        """Generate one configured-dimension embedding."""
        return self.embed_texts([text])[0]

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Generate a batch of embeddings with bounded retries for transient errors."""
        normalized = self._validate_texts(texts)
        client = self._get_client()
        attempts = self._settings.openai_embedding_max_retries + 1

        for attempt in range(1, attempts + 1):
            try:
                response = client.embeddings.create(
                    model=self.model,
                    input=normalized,
                    dimensions=self.dimensions,
                    encoding_format="float",
                )
                return self._validate_response(response, expected_count=len(normalized))
            except EmbeddingServiceError:
                raise
            except Exception as error:
                if not self._is_retryable(error) or attempt == attempts:
                    logger.warning(
                        "OpenAI embedding request failed: model=%s count=%s error_type=%s",
                        self.model,
                        len(normalized),
                        type(error).__name__,
                    )
                    raise EmbeddingServiceError(
                        "OpenAI embedding request failed; retry through backfill"
                    ) from error
                delay = min(2 ** (attempt - 1), 4)
                logger.warning(
                    "OpenAI embedding request will retry: model=%s count=%s attempt=%s error_type=%s",
                    self.model,
                    len(normalized),
                    attempt,
                    type(error).__name__,
                )
                self._sleep(delay)

        raise AssertionError("embedding retry loop must return or raise")

    def _get_client(self) -> OpenAI | Any:
        if self._client is not None:
            return self._client
        api_key = self._settings.openai_api_key
        if api_key is None or not api_key.get_secret_value().strip():
            raise EmbeddingConfigurationError("OPENAI_API_KEY is not configured")
        self._client = OpenAI(
            api_key=api_key.get_secret_value(),
            timeout=self._settings.openai_embedding_timeout_seconds,
            max_retries=0,
        )
        return self._client

    def _validate_texts(self, texts: Sequence[str]) -> list[str]:
        if not texts:
            raise ValueError("at least one text is required for embedding")
        if len(texts) > self._settings.openai_embedding_batch_size:
            raise ValueError("embedding batch exceeds OPENAI_EMBEDDING_BATCH_SIZE")
        normalized: list[str] = []
        for text in texts:
            if not isinstance(text, str) or not text.strip():
                raise ValueError("embedding text must not be empty")
            normalized.append(text)
        return normalized

    def _validate_response(self, response: Any, *, expected_count: int) -> list[list[float]]:
        data = getattr(response, "data", None)
        if not isinstance(data, Sequence) or len(data) != expected_count:
            raise EmbeddingResponseError("OpenAI returned an unexpected embedding count")

        ordered: list[list[float] | None] = [None] * expected_count
        for item in data:
            index = getattr(item, "index", None)
            vector = getattr(item, "embedding", None)
            if not isinstance(index, int) or not 0 <= index < expected_count:
                raise EmbeddingResponseError("OpenAI returned an invalid embedding index")
            if ordered[index] is not None:
                raise EmbeddingResponseError("OpenAI returned duplicate embedding indexes")
            if not isinstance(vector, Sequence) or len(vector) != self.dimensions:
                raise EmbeddingResponseError(
                    "OpenAI embedding dimensions do not match OPENAI_EMBEDDING_DIMENSIONS"
                )
            if any(not isinstance(value, (int, float)) or isinstance(value, bool) for value in vector):
                raise EmbeddingResponseError("OpenAI embedding contains a non-numeric value")
            ordered[index] = [float(value) for value in vector]

        if any(vector is None for vector in ordered):
            raise EmbeddingResponseError("OpenAI returned incomplete embedding indexes")
        return [vector for vector in ordered if vector is not None]

    @staticmethod
    def _is_retryable(error: Exception) -> bool:
        if isinstance(error, (APITimeoutError, APIConnectionError, RateLimitError)):
            return True
        return isinstance(error, APIStatusError) and error.status_code >= 500
