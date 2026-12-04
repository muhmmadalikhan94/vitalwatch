from __future__ import annotations

from ..config import Settings
from .base import Repository
from .memory import MemoryRepository


def make_repository(kind: str, settings: Settings) -> Repository:
    if kind == "memory":
        return MemoryRepository()
    if kind == "mongo":
        from .mongo import MongoRepository

        return MongoRepository(
            settings.mongo_uri,
            settings.mongo_db,
            vitals_retention_days=settings.vitals_retention_days,
            alerts_retention_days=settings.alerts_retention_days,
        )
    raise ValueError(f"unknown store {kind!r} (expected 'mongo' or 'memory')")


__all__ = ["MemoryRepository", "Repository", "make_repository"]
