from vitalwatch.processing.alerting import AlertManager
from vitalwatch.processing.detectors import Finding
from vitalwatch.schemas import VitalReading


def r(ts, pid="PT-1"):
    return VitalReading(patient_id=pid, ts=float(ts), hr=120, bed="B01")


def f(sev=2, cat="tachycardia"):
    return [Finding(cat, sev, 0.9, ["HR high"])]


def run(mgr, pattern, start=0, step=5):
    """pattern: list of findings-lists (or None for no finding)."""
    out = []
    for i, fs in enumerate(pattern):
        out += mgr.update(r(start + i * step), fs or [])
    return out


def test_needs_consecutive_hits_before_raising():
    m = AlertManager("x", raise_after=3, clear_after=2, cooldown=0)
    assert run(m, [f(), f(), None, f(), f()]) == []
    alerts = run(m, [f()], start=100)
    assert [a.status for a in alerts] == ["raised"]


def test_onset_is_first_hit_not_raise_time():
    m = AlertManager("x", raise_after=3, clear_after=2, cooldown=0)
    alerts = run(m, [f(), f(), f()], start=1000)
    assert alerts[0].onset_ts == 1000 and alerts[0].ts == 1010


def test_escalation_and_resolution():
    m = AlertManager("x", raise_after=1, clear_after=2, cooldown=0)
    alerts = run(m, [f(2), f(2), f(3), f(3), None, None])
    assert [a.status for a in alerts] == ["raised", "escalated", "resolved"]
    assert len({a.episode_id for a in alerts}) == 1
    assert alerts[1].severity == 3


def test_hysteresis_prevents_flapping():
    m = AlertManager("x", raise_after=1, clear_after=3, cooldown=0)
    alerts = run(m, [f(), None, f(), None, None, f(), None])
    assert [a.status for a in alerts] == ["raised"]  # never resolved, never re-raised


def test_cooldown_blocks_medium_but_not_high():
    m = AlertManager("x", raise_after=1, clear_after=1, cooldown=300)
    first = run(m, [f(2), None])
    assert [a.status for a in first] == ["raised", "resolved"]
    assert run(m, [f(2)], start=20) == []  # inside cooldown
    high = run(m, [f(3)], start=25)
    assert [a.status for a in high] == ["raised"]  # emergencies break through


def test_categories_and_patients_are_independent():
    m = AlertManager("x", raise_after=1, clear_after=1, cooldown=0)
    a = m.update(r(0, "PT-1"), f(cat="tachycardia") + f(cat="hypotension"))
    b = m.update(r(0, "PT-2"), f(cat="tachycardia"))
    assert len(a) == 2 and len(b) == 1
    assert set(m.active("PT-1")) == {"tachycardia", "hypotension"}
