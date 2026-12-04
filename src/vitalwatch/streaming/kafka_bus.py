"""Apache Kafka implementation of the bus, using confluent-kafka (librdkafka).

Delivery guarantees
-------------------
* Producers use ``acks=all`` + idempotence, so a reading is either written
  once to all in-sync replicas or the send fails loudly.
* Consumers disable auto-commit and commit *after* a batch has been fully
  handled (alerts produced / documents written). A crash therefore replays
  the last batch rather than losing it: at-least-once. The processor drops
  replayed readings by sequence number and the sink upserts alerts by id, so
  the end result is effectively exactly-once for our purposes.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Iterable

from .bus import Bus, Consumer, Message, Producer, decode, encode

log = logging.getLogger(__name__)

try:  # pragma: no cover - import guard
    from confluent_kafka import Consumer as _KConsumer
    from confluent_kafka import KafkaError, KafkaException
    from confluent_kafka import Producer as _KProducer
    from confluent_kafka.admin import AdminClient, NewTopic
except ImportError:  # pragma: no cover
    _KConsumer = _KProducer = AdminClient = NewTopic = None  # type: ignore
    KafkaError = KafkaException = Exception  # type: ignore


def _require() -> None:
    if _KProducer is None:
        raise RuntimeError("confluent-kafka is not installed: pip install 'vitalwatch[kafka]'")


class KafkaProducer(Producer):
    def __init__(self, conf: dict[str, Any]) -> None:
        _require()
        self._p = _KProducer(
            {
                **conf,
                "acks": "all",
                "enable.idempotence": True,
                "linger.ms": 5,
                "compression.type": "lz4",
            }
        )
        self.failed = 0

    def _on_delivery(self, err, msg) -> None:
        if err is not None:
            self.failed += 1
            log.error("delivery to %s failed: %s", msg.topic(), err)

    def _produce(self, topic: str, payload: bytes, key: str | None) -> None:
        while True:
            try:
                self._p.produce(topic, value=payload, key=key.encode() if key else None, on_delivery=self._on_delivery)
                break
            except BufferError:
                # local queue full -> let librdkafka drain it, then retry
                self._p.poll(0.2)
        self._p.poll(0)

    def send(self, topic: str, value: dict[str, Any], key: str | None = None) -> None:
        self._produce(topic, encode(value).encode(), key)

    def send_raw(self, topic: str, raw: str, key: str | None = None) -> None:
        self._produce(topic, raw.encode(), key)

    def flush(self, timeout: float = 5.0) -> None:
        self._p.flush(timeout)


class KafkaConsumer(Consumer):
    def __init__(self, conf: dict[str, Any], topics: list[str], group_id: str, from_beginning: bool) -> None:
        _require()
        self._c = _KConsumer(
            {
                **conf,
                "group.id": group_id,
                "auto.offset.reset": "earliest" if from_beginning else "latest",
                "enable.auto.commit": False,
                "enable.partition.eof": False,
            }
        )
        self._c.subscribe(topics)

    def poll(self, max_messages: int = 500, timeout: float = 1.0) -> list[Message]:
        out: list[Message] = []
        for m in self._c.consume(num_messages=max_messages, timeout=timeout):
            if m.error():
                if m.error().code() != KafkaError._PARTITION_EOF:
                    log.warning("consumer error: %s", m.error())
                continue
            raw = m.value() or b""
            value, error = decode(raw)
            _, ts_ms = m.timestamp()
            key = m.key()
            out.append(
                Message(
                    topic=m.topic(),
                    key=key.decode() if key else None,
                    value=value,
                    partition=m.partition(),
                    offset=m.offset(),
                    timestamp=(ts_ms / 1000.0) if ts_ms and ts_ms > 0 else time.time(),
                    error=error,
                    raw=raw.decode(errors="replace") if error else None,
                )
            )
        return out

    def commit(self) -> None:
        try:
            self._c.commit(asynchronous=False)
        except KafkaException as exc:  # nothing to commit yet, rebalance in progress, ...
            log.debug("commit skipped: %s", exc)

    def close(self) -> None:
        self._c.close()


class KafkaBus(Bus):
    def __init__(self, bootstrap: str, client_id: str = "vitalwatch") -> None:
        _require()
        self.conf = {"bootstrap.servers": bootstrap, "client.id": client_id}

    def producer(self) -> KafkaProducer:
        return KafkaProducer(dict(self.conf))

    def consumer(self, topics: Iterable[str], group_id: str, from_beginning: bool = False) -> KafkaConsumer:
        return KafkaConsumer(dict(self.conf), list(topics), group_id, from_beginning)

    def ensure_topics(self, specs, replication: int = 1, wait: float = 60.0) -> None:
        admin = AdminClient(self.conf)
        deadline = time.monotonic() + wait
        while True:  # broker may still be starting up
            try:
                existing = set(admin.list_topics(timeout=5).topics)
                break
            except KafkaException as exc:
                if time.monotonic() > deadline:
                    raise
                log.info("waiting for kafka: %s", exc)
                time.sleep(2)
        new = [
            NewTopic(s.name, num_partitions=s.partitions, replication_factor=replication, config=s.config)
            for s in specs
            if s.name not in existing
        ]
        if not new:
            return
        for name, fut in admin.create_topics(new).items():
            try:
                fut.result()
                log.info("created topic %s", name)
            except KafkaException as exc:
                if exc.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
                    raise
