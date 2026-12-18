"""End-to-end through the real services on the in-memory bus."""

import threading
import time

from fastapi.testclient import TestClient

from vitalwatch.config import Settings
from vitalwatch.dashboard import create_app
from vitalwatch.services import run_processor, run_simulator, run_sink
from vitalwatch.storage import MemoryRepository
from vitalwatch.streaming import InMemoryBus


def wait_for(pred, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_bus_partitions_keep_per_key_order():
    bus = InMemoryBus(partitions=4)
    p = bus.producer()
    c = bus.consumer(["t"], "g", from_beginning=True)
    for i in range(200):
        p.send("t", {"k": f"P{i % 7}", "i": i}, key=f"P{i % 7}")
    msgs = c.poll(1000, 0.1)
    per_key = {}
    for m in msgs:
        per_key.setdefault(m.key, []).append(m.value["i"])
    assert all(v == sorted(v) for v in per_key.values())
    assert sum(len(v) for v in per_key.values()) == 200


def test_services_end_to_end_with_dlq_and_storage():
    settings = Settings()
    bus = InMemoryBus()
    repo = MemoryRepository()
    stop = threading.Event()
    dlq = bus.consumer([settings.topic_dlq], "test-dlq", from_beginning=True)
    alerts = bus.consumer([settings.topic_alerts], "test-alerts", from_beginning=True)

    workers = [
        threading.Thread(target=run_processor, args=(bus, settings),
                         kwargs=dict(primary="rules", stop=stop, from_beginning=True), daemon=True),
        threading.Thread(target=run_sink, args=(bus, settings, repo), kwargs=dict(stop=stop, max_wait=0.1), daemon=True),
    ]
    for w in workers:
        w.start()
    # 6 sim-hours of 6 patients as fast as possible, with lots of events
    run_simulator(bus, settings, n_patients=6, speed=1e6, event_rate=2.0, seed=3, max_steps=4320)
    prod = bus.producer()
    prod.send_raw(settings.topic_raw, "{not json", key="PT-X")
    prod.send(settings.topic_raw, {"patient_id": "PT-X", "ts": 1.0, "hr": 999}, key="PT-X")

    got_alerts = []
    assert wait_for(lambda: got_alerts.extend(alerts.poll(1000, 0.1)) or len(got_alerts) > 0)
    assert wait_for(lambda: repo.counts()["vitals"] >= 6 * 4320, timeout=60)
    dead = []
    assert wait_for(lambda: dead.extend(dlq.poll(10, 0.1)) or len(dead) >= 2)
    stop.set()
    for w in workers:
        w.join(timeout=5)

    assert {d.value["source_topic"] for d in dead} == {settings.topic_raw}
    assert any("plausible" in d.value["error"] for d in dead)
    assert repo.counts()["patients"] == 6
    assert repo.episodes()  # alerts made it into storage
    a = got_alerts[0].value
    assert a["reasons"] and a["episode_id"] and a["reading_ingest_ts"]


def test_hub_counts_alarm_burden_per_period():
    from vitalwatch.dashboard.hub import BURDEN_BUCKET_S, BURDEN_BUCKETS, LiveHub

    hub = LiveHub()
    t0 = 1000 * BURDEN_BUCKET_S
    hub.on_enriched([{"patient_id": "PT-1", "ts": t0 + s, "naive_alarm": s < 15} for s in range(0, 60, 5)])
    alert = {"alert_id": "a1", "episode_id": "e1", "patient_id": "PT-1", "category": "fever", "severity": 2,
             "severity_name": "medium", "status": "raised", "ts": t0 + BURDEN_BUCKET_S, "onset_ts": t0}
    hub.on_alerts([alert, {**alert, "alert_id": "a2", "status": "resolved", "ts": t0 + BURDEN_BUCKET_S + 5}])
    assert hub.stats()["burden"] == [[t0, 3, 0], [t0 + BURDEN_BUCKET_S, 0, 1]]  # resolving is not an alarm

    for i in range(2, BURDEN_BUCKETS + 5):  # old periods are dropped, so memory stays bounded
        hub.on_enriched([{"patient_id": "PT-1", "ts": t0 + i * BURDEN_BUCKET_S}])
    burden = hub.stats()["burden"]
    assert len(burden) == BURDEN_BUCKETS and burden[-1][0] == t0 + (BURDEN_BUCKETS + 4) * BURDEN_BUCKET_S


def test_dashboard_api_and_acknowledgement():
    settings = Settings()
    bus = InMemoryBus()
    repo = MemoryRepository()
    alert = {"alert_id": "a1", "episode_id": "e1", "patient_id": "PT-1", "ward": "W1", "bed": "B01",
             "category": "hypotension", "severity": 3, "severity_name": "high", "status": "raised",
             "detector": "hybrid", "score": 0.9, "reasons": ["SBP 78"], "news2": 7, "vitals": {},
             "ts": 100.0, "onset_ts": 80.0, "reading_ingest_ts": time.time(), "emitted_at": time.time()}
    repo.upsert_alerts([alert])
    repo.insert_vitals([{"patient_id": "PT-1", "ts": float(t), "hr": 80.0} for t in range(0, 100, 5)])
    app = create_app(bus, settings, repo, start_consumer=False)
    with TestClient(app) as client:
        assert client.get("/healthz").json()["ok"]
        for path in ("/", "/static/app.js", "/static/globe.js", "/static/style.css"):
            r = client.get(path)
            assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
        snap = client.get("/api/snapshot").json()
        assert snap["type"] == "snapshot"
        app.state.hub.on_enriched([{"patient_id": "PT-1", "ts": 100.0, "bed": "B01", "hr": 80.0, "news2": 3}])
        snap = client.get("/api/snapshot").json()  # the overview draws the ward's NEWS2 from these trends
        assert dict(zip(snap["trend_keys"], snap["patients"]["PT-1"]["trend"][-1], strict=True))["news2"] == 3
        hist = client.get("/api/patients/PT-1/history", params={"minutes": 5}).json()
        assert len(hist["points"]) == 20 and hist["alerts"][0]["category"] == "hypotension"
        assert client.get("/api/episodes", params={"status": "active"}).json()[0]["episode_id"] == "e1"
        r = client.post("/api/episodes/e1/ack", json={"by": "RN-0412", "note": "reviewed"})
        assert r.status_code == 200 and r.json()["acknowledged"]["by"] == "RN-0412"
        assert client.post("/api/episodes/nope/ack", json={"by": "RN-1"}).status_code == 404
        assert client.post("/api/episodes/e1/ack", json={"by": ""}).status_code == 422
        audit = client.get("/api/audit").json()
        assert audit[0]["actor"] == "RN-0412" and audit[0]["action"] == "acknowledge"
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "snapshot"
