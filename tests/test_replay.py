from pathlib import Path

from vitalwatch.config import Settings
from vitalwatch.services.replay_service import load_csv, run_replay
from vitalwatch.streaming import InMemoryBus

SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "sample_vitals.csv"


def test_load_csv_parses_iso_times_and_blanks(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("Subject,Time,HeartRate,spo2,rr,sbp,dbp,temp\n"
                 "a,2025-01-01T10:00:10Z,80,,16,120,80,36.9\n"
                 "a,2025-01-01T10:00:05Z,82,97,16,121,80,36.9\n", encoding="utf-8")
    rows = load_csv(p, {"patient": "Subject", "time": "Time", "hr": "HeartRate"})
    assert [r["hr"] for r in rows] == [82.0, 80.0]  # sorted by time
    assert rows[1]["spo2"] is None
    assert rows[1]["ts"] - rows[0]["ts"] == 5


def test_replay_publishes_pseudonymised_readings():
    settings = Settings()
    bus = InMemoryBus()
    raw = bus.consumer([settings.topic_raw], "t", from_beginning=True)
    sent = run_replay(bus, settings, SAMPLE, speed=1e9)
    msgs = raw.poll(5000, 0.1)
    assert sent == len(msgs) == 1080
    ids = {m.value["patient_id"] for m in msgs}
    assert len(ids) == 3 and all(i.startswith("PT-") for i in ids)
    assert not any("case-" in str(m.value) for m in msgs)
