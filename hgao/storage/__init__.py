from .artifacts import LocalArtifactStore
from .memory import SQLiteMemoryStore
from .sqlite_store import SQLiteStore

__all__ = ["LocalArtifactStore", "SQLiteMemoryStore", "SQLiteStore"]


def __getattr__(name: str):
    # PostgresMemoryStore import lười (chỉ cần asyncpg khi dùng thật).
    if name == "PostgresMemoryStore":
        from .postgres_memory import PostgresMemoryStore

        return PostgresMemoryStore
    raise AttributeError(name)
