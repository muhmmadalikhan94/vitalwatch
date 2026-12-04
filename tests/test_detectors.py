import math

from vitalwatch.processing import StreamProcessor, build_detectors
from vitalwatch.processing.detectors import HybridDetector
from vitalwatch.schemas import VitalReading

NORMAL = dict(hr=78, spo2=97, rr=15, sbp=124, dbp=78, temp=36.8)


def stream(proc, n, start=0, pid="PT-1", **override):
    out = []
    for i in range(n):
        vals = {**NORMAL, **{k: (v(i) if callable(v) else v) for k, v in override.items()}}
        r = VitalReading(patient_id=pid, ts=float(start + 5 * i), seq=start // 5 + i + 1, bed="B01", **vals)
        out.append(proc.process(r))
    return out, start + 5 * n


def raised(results, name):
    return [a for res in results if res for a in res.alerts.get(name, []) if a.status == "raised"]


def test_single_spike_alarms_threshold_but_not_rules():
    proc = StreamProcessor(build_detectors(["threshold", "rules"]))
    res, t = stream(proc, 60)
    res2, t = stream(proc, 1, start=t, hr=170)  # one motion spike
    res3, _ = stream(proc, 30, start=t)
    allr = res + res2 + res3
    assert len(raised(allr, "threshold")) == 1
    assert raised(allr, "rules") == []


def test_sustained_tachycardia_alarms_rules():
    proc = StreamProcessor(build_detectors(["rules"]))
    res, t = stream(proc, 60)
    ramp = lambda i: min(78 + 6 * i, 145)  # noqa: E731  (fast but physiological onset)
    res2, _ = stream(proc, 40, start=t, hr=ramp)
    cats = {a.category for a in raised(res + res2, "rules")}
    assert "tachycardia" in cats


def test_signal_quality_gate_ignores_dislodged_temp_probe():
    proc = StreamProcessor(build_detectors(["threshold", "rules"]))
    res, t = stream(proc, 120)
    res2, _ = stream(proc, 50, start=t, temp=33.9)  # probe falls off for 250 s
    assert any(a.category == "hypothermia" for a in raised(res2, "threshold"))
    assert not any(a.category == "hypothermia" for a in raised(res + res2, "rules"))


def test_baseline_detector_catches_change_within_population_limits():
    proc = StreamProcessor(build_detectors(["rules", "baseline"]))
    res, t = stream(proc, 720, hr=lambda i: 62 + (i % 3))  # an hour at ~63 bpm
    climb = lambda i: min(63 + 0.5 * i, 112)  # noqa: E731  quiet climb to 112: below the 130 limit
    res2, _ = stream(proc, 200, start=t, hr=climb)
    assert raised(res + res2, "rules") == []
    assert raised(res2, "baseline")


def _ctx_with(p, news2_total, rule_findings):
    from vitalwatch.processing.detectors import Context, Finding

    r = VitalReading(patient_id="PT-1", ts=1.0)
    return Context(reading=r, state=None, vals={}, features=None, news2=news2_total, news2_parts={}, p_ml=p,
                   rule_findings=[Finding(*f) for f in rule_findings])


def test_hybrid_veto_and_safety_net():
    h = HybridDetector(veto=0.3, confident=0.9)
    hypox = ("hypoxaemia", 2, 0.8, ["SpO2 86"])
    assert h.evaluate(_ctx_with(0.05, 2, [hypox])) == []  # model says artefact -> vetoed
    assert [f.category for f in h.evaluate(_ctx_with(0.5, 2, [hypox]))] == ["hypoxaemia"]
    emergency = ("deterioration", 3, 0.8, ["NEWS2 8"])
    assert [f.category for f in h.evaluate(_ctx_with(0.01, 8, [emergency]))] == ["deterioration"]  # never vetoed
    early = h.evaluate(_ctx_with(0.95, 1, []))
    assert [f.category for f in early] == ["deterioration"]  # model-only early warning
    assert h.evaluate(_ctx_with(math.nan, 2, [hypox]))  # no model -> plain rules


def test_micro_batch_size_does_not_change_results():
    """No look-ahead: a detector must not see later readings that arrived in the same batch."""
    from vitalwatch.simulator import WardSimulator

    def alerts_for(batch_steps):
        sim = WardSimulator(n_patients=6, seed=11, start_ts=0, event_rate=1.5)
        proc = StreamProcessor(build_detectors(["threshold", "rules", "baseline", "hybrid"]))
        out, pending = [], []
        for step in range(1, 2881):  # 4 sim-hours
            pending += sim.step()
            if step % batch_steps == 0:
                for res in proc.process_batch(pending):
                    out += [(n, a.patient_id, a.ts, a.category, a.status) for n, al in res.alerts.items() for a in al]
                pending = []
        return out

    one = alerts_for(1)
    assert one, "scenario should produce alerts"
    assert alerts_for(30) == one


def test_duplicates_and_late_readings_are_dropped():
    proc = StreamProcessor(build_detectors(["rules"]))
    r1 = VitalReading(patient_id="PT-1", ts=10.0, seq=1, **NORMAL)
    r2 = VitalReading(patient_id="PT-1", ts=15.0, seq=2, **NORMAL)
    late = VitalReading(patient_id="PT-1", ts=12.0, seq=3, **NORMAL)
    assert proc.process(r1) and proc.process(r2)
    assert proc.process(r1) is None  # redelivered
    assert proc.process(late) is None  # out of order
    assert proc.stats.dropped_dup == 1 and proc.stats.dropped_late == 1
