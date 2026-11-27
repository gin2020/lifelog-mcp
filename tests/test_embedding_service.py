"""Unit tests for OpenAI embedding validation and transient failures."""

from types import SimpleNamespace
import unittest

import httpx
from openai import APITimeoutError

from app.services.embedding_service import (
    EmbeddingResponseError,
    EmbeddingService,
    EmbeddingServiceError,
)


class FakeSettings:
    openai_embedding_model = "text-embedding-3-small"
    openai_embedding_dimensions = 3
    openai_embedding_timeout_seconds = 1.0
    openai_embedding_max_retries = 1
    openai_embedding_batch_size = 4
    openai_api_key = None


class FakeEmbeddingsClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.embeddings = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def response(*vectors):
    return SimpleNamespace(
        data=[
            SimpleNamespace(index=index, embedding=vector)
            for index, vector in enumerate(vectors)
        ]
    )


class EmbeddingServiceTestCase(unittest.TestCase):
    def test_generates_one_embedding_with_configured_model_and_dimensions(self) -> None:
        client = FakeEmbeddingsClient([response([0.1, 0.2, 0.3])])
        service = EmbeddingService(settings=FakeSettings(), client=client)

        embedding = service.embed_text("private text")

        self.assertEqual(embedding, [0.1, 0.2, 0.3])
        self.assertEqual(client.calls[0]["model"], "text-embedding-3-small")
        self.assertEqual(client.calls[0]["dimensions"], 3)
        self.assertEqual(client.calls[0]["input"], ["private text"])

    def test_batches_and_restores_api_index_order(self) -> None:
        unordered = SimpleNamespace(
            data=[
                SimpleNamespace(index=1, embedding=[0.0, 1.0, 0.0]),
                SimpleNamespace(index=0, embedding=[1.0, 0.0, 0.0]),
            ]
        )
        service = EmbeddingService(
            settings=FakeSettings(), client=FakeEmbeddingsClient([unordered])
        )

        embeddings = service.embed_texts(["first", "second"])

        self.assertEqual(embeddings, [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])

    def test_rejects_empty_text_and_wrong_dimensions(self) -> None:
        service = EmbeddingService(
            settings=FakeSettings(), client=FakeEmbeddingsClient([response([1.0, 0.0])])
        )
        with self.assertRaisesRegex(ValueError, "must not be empty"):
            service.embed_text("   ")
        with self.assertRaises(EmbeddingResponseError):
            service.embed_text("valid")

    def test_retries_only_when_error_is_marked_retryable(self) -> None:
        client = FakeEmbeddingsClient(
            [
                APITimeoutError(request=httpx.Request("POST", "https://api.openai.com/v1/embeddings")),
                response([0.1, 0.2, 0.3]),
            ]
        )
        service = EmbeddingService(
            settings=FakeSettings(), client=client, sleep=lambda _: None
        )

        self.assertEqual(service.embed_text("valid"), [0.1, 0.2, 0.3])
        self.assertEqual(len(client.calls), 2)

    def test_non_retryable_error_is_wrapped_without_source_text(self) -> None:
        service = EmbeddingService(
            settings=FakeSettings(),
            client=FakeEmbeddingsClient([RuntimeError("upstream failure")]),
        )
        with self.assertRaises(EmbeddingServiceError) as context:
            service.embed_text("do not put this personal text in errors")
        self.assertNotIn("personal text", str(context.exception))

    def test_content_hash_changes_only_when_text_changes(self) -> None:
        self.assertEqual(
            EmbeddingService.content_hash("same"), EmbeddingService.content_hash("same")
        )
        self.assertNotEqual(
            EmbeddingService.content_hash("same"), EmbeddingService.content_hash("changed")
        )
