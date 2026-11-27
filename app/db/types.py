"""Database types that keep PostgreSQL production schemas portable to SQLite tests."""

from sqlalchemy import BigInteger, Integer, JSON
from sqlalchemy.types import TypeDecorator


# PostgreSQL keeps the intended 64-bit integer type. SQLite only treats a
# column declared exactly as INTEGER PRIMARY KEY as a rowid/autoincrement key.
PrimaryKeyInteger = BigInteger().with_variant(Integer, "sqlite")


class EmbeddingVector(TypeDecorator):
    """Use pgvector in PostgreSQL and JSON only for isolated SQLite tests."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            from pgvector.sqlalchemy import Vector

            # No typmod dimension: model/dimension are stored separately, so a
            # later embedding model can coexist with the current one.
            return dialect.type_descriptor(Vector())
        return dialect.type_descriptor(JSON())
