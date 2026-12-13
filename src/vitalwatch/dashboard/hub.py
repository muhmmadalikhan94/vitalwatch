"""The live picture of the ward, kept in memory by the dashboard process.

A background thread consumes ``vitals.enriched``, ``vitals.alerts`` and
``ward.patients`` and hands each micro-batch to the hub on the asyncio
loop. Once a second the hub pushes one compact *tick* (changed patients +
stats) to every websocket client; alerts are pushed immediately.

The hub also measures latency the way a nurse would experience it:
``received_at - ingest_ts`` = from the moment the gateway published the
reading to the moment it reached the screen.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from typing import Any

import numpy as np

from ..config import Settings
from ..streaming import Bus

log = logging.getLogger("vitalwatch.dashboard")

TREND_POINTS = 180  # ~15 min at 5 s sim-time
BURDEN_BUCKET_S = 120  # alarm-burden chart resolution, in monitor time
BURDEN_BUCKETS = 240  # keep 8 hours
TREND_KEYS = ("ts", "hr", "spo2", "rr", "sbp", "dbp", "temp", "risk", "news2")


def _pct(values, q: float) -> float | None:
    if not values:
        return None
    return round(float(np.percentile(np.fromiter(values, float), q)), 1)


class LiveHub:
    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.patients: dict[str, dict] = {}
        self.latest: dict[str, dict] = {}
        self.trend: dict[str, deque] = {}
        self.episodes: dict[str, dict] = {}
        self.last_alert: dict[str, dict] = {}
        self.feed: deque[dict] = deque(maxlen=300)
        self.dirty: set[str] = set()
        self.clients: set[asyncio.Queue] = set()

        self.reading_latency_ms: deque[float] = deque(maxlen=5000)
        self.alert_latency_ms: deque[float] = deque(maxlen=1000)
        self.processing_latency_ms: deque[float] = deque(maxlen=5000)
        self.readings = 0
        self.alerts_raised = 0
        self.naive_alarms = 0
        self.started = time.time()
        self._rate_window: deque[tuple[float, int]] = deque(maxlen=30)
        self.burden: dict[int, list[int]] = {}  # bucket start -> [bedside-limit alarms, alerts raised here]
        self.sim_now: float | None = None

    # -------------------------------------------------------------- ingestion

    def on_patients(self, msgs: list[dict]) -> None:
        for p in msgs:
            self.patients[p["patient_id"]] = p
            self.dirty.add(p["patient_id"])

    def on_enriched(self, msgs: list[dict]) -> None:
        now = time.time()
        for m in msgs:
            pid = m["patient_id"]
            self.readings += 1
            if m.get("naive_alarm"):
                self.naive_alarms += 1
            self._count_burden(m["ts"], naive=int(bool(m.get("naive_alarm"))))
            if m.get("ingest_ts"):
                self.reading_latency_ms.append((now - m["ingest_ts"]) * 1000)
                if m.get("processed_at"):
                    self.processing_latency_ms.append((m["processed_at"] - m["ingest_ts"]) * 1000)
            self.latest[pid] = m
            tr = self.trend.get(pid)
            if tr is None:
                tr = self.trend[pid] = deque(maxlen=TREND_POINTS)
            tr.append([m.get(k) for k in TREND_KEYS])
            self.dirty.add(pid)
            if self.sim_now is None or m["ts"] > self.sim_now:
                self.sim_now = m["ts"]

    def on_alerts(self, msgs: list[dict]) -> None:
        now = time.time()
        for a in msgs:
            if a.get("reading_ingest_ts"):
                self.alert_latency_ms.append((now - a["reading_ingest_ts"]) * 1000)
            eid = a["episode_id"]
            ep = self.episodes.get(eid)
            if ep is None:
                ep = self.episodes[eid] = {
                    "episode_id": eid,
                    "raised_ts": a["ts"],
                    "onset_ts": a["onset_ts"],
                    "acknowledged": None,
                    "status": "active",
                }
            if a["status"] == "raised":
                self.alerts_raised += 1
                self._count_burden(a["ts"], raised=1)
            if a["status"] == "resolved":
                ep["status"] = "resolved"
                ep["resolved_ts"] = a["ts"]
            else:
                ep.update({k: a.get(k) for k in ("severity", "severity_name", "score", "reasons")})
                ep["status"] = "active"
            ep.update({k: a.get(k) for k in ("patient_id", "bed", "ward", "category", "detector", "news2", "vitals")})
            ep["last_ts"] = a["ts"]
            self.last_alert[eid] = a
            self.feed.appendleft({**a, "received_at": now})
            self._broadcast({"type": "alert", "alert": a, "episode": ep})
        self._prune()

    def _count_burden(self, ts: float, naive: int = 0, raised: int = 0) -> None:
        key = int(ts // BURDEN_BUCKET_S) * BURDEN_BUCKET_S
        counts = self.burden.get(key)
        if counts is None:
            counts = self.burden[key] = [0, 0]
            while len(self.burden) > BURDEN_BUCKETS:
                del self.burden[min(self.burden)]
        counts[0] += naive
        counts[1] += raised

    def _prune(self) -> None:
        if len(self.episodes) < 500:
            return
        resolved = sorted((e for e in self.episodes.values() if e["status"] == "resolved"), key=lambda e: e["last_ts"])
        for e in resolved[: len(self.episodes) - 400]:
            self.episodes.pop(e["episode_id"], None)
            self.last_alert.pop(e["episode_id"], None)

    def acknowledge(self, episode_id: str, ack: dict) -> dict | None:
        ep = self.episodes.get(episode_id)
        if ep is None:
            return None
        ep["acknowledged"] = ack
        self._broadcast({"type": "ack", "episode": ep})
        return ep

    # -------------------------------------------------------------- read side

    def stats(self) -> dict[str, Any]:
        now = time.time()
        self._rate_window.append((now, self.readings))
        t0, n0 = self._rate_window[0]
        rate = (self.readings - n0) / (now - t0) if now > t0 else 0.0
        active = [e for e in self.episodes.values() if e["status"] == "active"]
        by_sev = {"high": 0, "medium": 0, "low": 0}
        for e in active:
            by_sev[e.get("severity_name") or "low"] += 1
        suppressed = None
        if self.naive_alarms:
            suppressed = round(100 * (1 - self.alerts_raised / self.naive_alarms), 1)
        return {
            "patients": len(self.patients) or len(self.latest),
            "readings": self.readings,
            "readings_per_s": round(rate, 1),
            "active_alerts": len(active),
            "active_by_severity": by_sev,
            "unacknowledged": sum(1 for e in active if not e.get("acknowledged")),
            "alerts_raised": self.alerts_raised,
            "naive_alarms": self.naive_alarms,
            "suppressed_pct": suppressed,
            "burden_bucket_s": BURDEN_BUCKET_S,
            "burden": [[ts, *self.burden[ts]] for ts in sorted(self.burden)],
            "latency_reading_p50_ms": _pct(self.reading_latency_ms, 50),
            "latency_reading_p95_ms": _pct(self.reading_latency_ms, 95),
            "latency_alert_p50_ms": _pct(self.alert_latency_ms, 50),
            "latency_alert_p95_ms": _pct(self.alert_latency_ms, 95),
            "latency_processing_p50_ms": _pct(self.processing_latency_ms, 50),
            "latency_processing_p95_ms": _pct(self.processing_latency_ms, 95),
            "sim_now": self.sim_now,
            "uptime_s": round(now - self.started),
        }

    def patient_view(self, pid: str, full_trend: bool = True) -> dict:
        tr = self.trend.get(pid, ())
        return {
            "meta": self.patients.get(pid, {"patient_id": pid}),
            "latest": self.latest.get(pid),
            "trend": list(tr) if full_trend else list(tr)[-1:],
        }

    def snapshot(self) -> dict:
        pids = sorted(set(self.patients) | set(self.latest), key=lambda p: self.patients.get(p, {}).get("bed", p))
        eps = sorted(self.episodes.values(), key=lambda e: e["last_ts"], reverse=True)[:200]
        return {
            "type": "snapshot",
            "trend_keys": TREND_KEYS,
            "patients": {pid: self.patient_view(pid) for pid in pids},
            "episodes": eps,
            "feed": list(self.feed)[:100],
            "stats": self.stats(),
        }

    # ------------------------------------------------------------- websockets

    def _broadcast(self, msg: dict) -> None:
        for q in list(self.clients):
            if q.qsize() > 200:  # slow client: drop it rather than grow memory forever
                self.clients.discard(q)
                continue
            q.put_nowait(msg)

    async def ticker(self, period: float = 1.0) -> None:
        while True:
            await asyncio.sleep(period)
            updates = {pid: self.patient_view(pid, full_trend=False) for pid in self.dirty}
            self.dirty.clear()
            self._broadcast({"type": "tick", "updates": updates, "stats": self.stats()})

    # -------------------------------------------------------------- consumer

    def start_consumer(self, bus: Bus, settings: Settings, stop: threading.Event, group_id: str) -> threading.Thread:
        assert self.loop is not None

        def work() -> None:
            # patients: replay the compacted topic from the start; live topics: from now
            pc = bus.consumer([settings.topic_patients], group_id + "-patients", from_beginning=True)
            lc = bus.consumer([settings.topic_enriched, settings.topic_alerts], group_id, from_beginning=False)
            log.info("dashboard consumer up (group %s)", group_id)
            while not stop.is_set():
                pm = pc.poll(500, 0.05)
                if pm:
                    self.loop.call_soon_threadsafe(self.on_patients, [m.value for m in pm if m.value])
                msgs = lc.poll(2000, 0.25)
                if not msgs:
                    continue
                enr = [m.value for m in msgs if m.value and m.topic == settings.topic_enriched]
                als = [m.value for m in msgs if m.value and m.topic == settings.topic_alerts]
                if enr:
                    self.loop.call_soon_threadsafe(self.on_enriched, enr)
                if als:
                    self.loop.call_soon_threadsafe(self.on_alerts, als)
            pc.close()
            lc.close()

        t = threading.Thread(target=work, name="dashboard-consumer", daemon=True)
        t.start()
        return t
