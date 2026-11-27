"""Run the idempotent OpenAI embedding backfill outside the MCP server startup."""

from __future__ import annotations

import argparse

from app.db.database import SessionLocal
from app.services.memory_embedding_backfill_service import MemoryEmbeddingBackfillService


def main() -> int:
    """Backfill missing/stale memory embeddings and print aggregate progress."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user-id", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=None)
    args = parser.parse_args()

    with SessionLocal() as session:
        stats = MemoryEmbeddingBackfillService(session).run(
            user_id=args.user_id,
            batch_size=args.batch_size,
        )
    print(
        "scanned={scanned} embedded={embedded} skipped_current={skipped_current} "
        "failed={failed} batches={batches}".format(**stats.__dict__)
    )
    return 0 if stats.failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
