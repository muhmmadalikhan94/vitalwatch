"""A tiny message-bus abstraction with Kafka semantics.

Services are written against :class:`Bus`, :class:`Producer` and
:class:`Consumer` only, so the exact same processor code runs on

* Apache Kafka (``KafkaBus``) in the docker-compose deployment, and
* :class:`InMemoryBus` - a faithful little imitation of a partitioned log
  with consumer-group offsets - used by the tests, the offline evaluation
  and the zero-dependency ``vitalwatch demo``.

Messages are JSON-encoded on the way in and decoded on the way out even in
memory, so anything that would not survive the trip through Kafka fails in
the tests too.
"""

from __future__ import annotations

import itertools
import json
import threading
import time
import zlib
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(slots=True)
class Message:
    topic: str
    key: str | None
    value: dict[str, Any] | None
    partition: int = 0
    offset: int = 0
    timestamp: float = 0.0  # log-append time (wall clock, seconds)
    error: str | None = None  # set when the payload could not be decoded
    raw: str | None = None


def encode(value: dict[str, Any]) -> str:
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def decode(raw: str | bytes) -> tuple[dict[str, Any] | None, str | None]:
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        return None, f"invalid json: {exc}"
    if not isinstance(value, dict):
        return None, "payload is not a JSON object"
    return value, None


class Producer(ABC):
    @abstractmethod
    def send(self, topic: str, value: dict[str, Any], key: str | None = None) -> None: ...

    def send_raw(self, topic: str, raw: str, key: str | None = None) -> None:
        """Send bytes as-is (used to test the dead-letter path)."""
        raise NotImplementedError

    def flush(self, timeout: float = 5.0) -> None:
        return None

    def close(self) -> None:
        self.flush()


class Consumer(ABC):
    @abstractmethod
    def poll(self, max_messages: int = 500, timeout: float = 1.0) -> list[Message]: ...

    def commit(self) -> None:
        return None

    def close(self) -> None:
        return None


class Bus(ABC):
    @abstractmethod
    def producer(self) -> Producer: ...

    @abstractmethod
    def consumer(self, topics: Iterable[str], group_id: str, from_beginning: bool = False) -> Consumer: ...

    def ensure_topics(self, specs) -> None:
        return None


# --------------------------------------------------------------------------- memory


class InMemoryBus(Bus):
    """Partitioned, offset-addressed, thread-safe in-process log."""

    def __init__(self, partitions: int = 6, retention: int = 250_000) -> None:
        self.partitions = partitions
        self.retention = retention
        self._cond = threading.Condition()
        self._logs: dict[tuple[str, int], deque[Message]] = {}
        self._next: dict[tuple[str, int], int] = {}
        self._committed: dict[tuple[str, str, int], int] = {}
        self._rr = itertools.count()

    def _partition_for(self, key: str | None) -> int:
        if key is None:
            return next(self._rr) % self.partitions
        return zlib.crc32(key.encode()) % self.partitions

    def append(self, topic: str, raw: str, key: str | None) -> None:
        part = self._partition_for(key)
        tp = (topic, part)
        value, error = decode(raw)
        with self._cond:
            log = self._logs.setdefault(tp, deque())
            offset = self._next.get(tp, 0)
            log.append(Message(topic, key, value, part, offset, time.time(), error, raw if error else None))
            self._next[tp] = offset + 1
            while len(log) > self.retention:
                log.popleft()
            self._cond.notify_all()

    def end_offsets(self, topic: str) -> dict[int, int]:
        with self._cond:
            return {p: self._next.get((topic, p), 0) for p in range(self.partitions)}

    def read(self, topic: str, part: int, offset: int, limit: int) -> list[Message]:
        log = self._logs.get((topic, part))
        if not log:
            return []
        first = log[0].offset
        start = max(offset - first, 0)
        return list(itertools.islice(log, start, start + limit))

    def producer(self) -> "InMemoryProducer":
        return InMemoryProducer(self)

    def consumer(self, topics: Iterable[str], group_id: str, from_beginning: bool = False) -> "InMemoryConsumer":
        return InMemoryConsumer(self, list(topics), group_id, from_beginning)


class InMemoryProducer(Producer):
    def __init__(self, bus: InMemoryBus) -> None:
        self.bus = bus

    def send(self, topic: str, value: dict[str, Any], key: str | None = None) -> None:
        self.bus.append(topic, encode(value), key)

    def send_raw(self, topic: str, raw: str, key: str | None = None) -> None:
        self.bus.append(topic, raw, key)


class InMemoryConsumer(Consumer):
    def __init__(self, bus: InMemoryBus, topics: list[str], group_id: str, from_beginning: bool) -> None:
        self.bus = bus
        self.topics = topics
        self.group = group_id
        self.pos: dict[tuple[str, int], int] = {}
        with bus._cond:
            for topic in topics:
                ends = {p: bus._next.get((topic, p), 0) for p in range(bus.partitions)}
                for p in range(bus.partitions):
                    committed = bus._committed.get((group_id, topic, p))
                    if committed is not None:
                        self.pos[(topic, p)] = committed
                    else:
                        self.pos[(topic, p)] = 0 if from_beginning else ends[p]

    def _drain(self, max_messages: int) -> list[Message]:
        out: list[Message] = []
        for (topic, part), offset in self.pos.items():
            if len(out) >= max_messages:
                break
            batch = self.bus.read(topic, part, offset, max_messages - len(out))
            if batch:
                out.extend(batch)
                self.pos[(topic, part)] = batch[-1].offset + 1
        return out

    def poll(self, max_messages: int = 500, timeout: float = 1.0) -> list[Message]:
        deadline = time.monotonic() + timeout
        with self.bus._cond:
            while True:
                out = self._drain(max_messages)
                remaining = deadline - time.monotonic()
                if out or remaining <= 0:
                    return out
                self.bus._cond.wait(remaining)

    def commit(self) -> None:
        with self.bus._cond:
            for (topic, part), offset in self.pos.items():
                self.bus._committed[(self.group, topic, part)] = offset
