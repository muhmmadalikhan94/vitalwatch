import pytest

from vitalwatch.evaluation.metrics import score
from vitalwatch.schemas import Alert, ArtifactRecord, GroundTruthEvent


def alert(pid, ts, onset=None, status="raised"):
    return Alert(patient_id=pid, category="x", severity=2, status=status, detector="d", score=1.0,
                 ts=ts, onset_ts=onset if onset is not None else ts - 10)


EVENTS = [
    GroundTruthEvent("A", "sepsis", onset=1000, peak=2000, end=4000),
    GroundTruthEvent("A", "fever", onset=9000, peak=9500, end=10000),
    GroundTruthEvent("B", "tachycardia", onset=500, peak=600, end=1500),
]
ARTS = [ArtifactRecord("B", "spo2_probe_off", start=5000, end=5030)]


def test_matching_delay_and_misses():
    alerts = [
        alert("A", 1600),  # detects sepsis after 600 s
        alert("A", 1900),  # second alert, same event -> true but not a new detection
        alert("A", 4200),  # inside grace window after end -> true
        alert("A", 6000),  # nothing going on -> false
        alert("B", 5020),  # during an artefact -> false, attributed
        alert("B", 700),  # detects tachycardia after 200 s
        alert("B", 800, status="resolved"),  # resolutions are not alarms
    ]
    m = score("d", alerts, EVENTS, ARTS, patient_days=2.0, grace=300)
    assert m.events == 3 and m.detected == 2 and m.missed == 1
    assert m.alarms == 6 and m.true_alarms == 4 and m.false_alarms == 2
    assert sorted(m.delays) == [200, 600]
    assert m.false_by_cause == {"normal variation": 1, "spo2_probe_off": 1}
    assert m.fa_per_patient_day == pytest.approx(1.0)
    assert m.per_kind["fever"].detected == 0


def test_alert_before_onset_is_false():
    m = score("d", [alert("A", 990)], EVENTS[:1], [], patient_days=1)
    assert m.false_alarms == 1 and m.detected == 0


def test_burn_in_alerts_are_ignored():
    m = score("d", [alert("A", 100)], EVENTS[:1], [], patient_days=1, not_before=600)
    assert m.alarms == 0
