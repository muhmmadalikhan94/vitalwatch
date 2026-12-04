from __future__ import annotations

from ..config import Settings
from .bus import Bus, Consumer, InMemoryBus, Message, Producer


def make_bus(kind: str, settings: Settings, client_id: str = "vitalwatch") -> Bus:
    if kind == "memory":
        return InMemoryBus()
    if kind == "kafka":
        from .kafka_bus import KafkaBus

        return KafkaBus(settings.kafka_bootstrap, client_id=client_id)
    raise ValueError(f"unknown bus {kind!r} (expected 'kafka' or 'memory')")


__all__ = ["Bus", "Consumer", "InMemoryBus", "Message", "Producer", "make_bus"]
