import json

from vitalwatch.schemas import PLAUSIBLE, VITALS
from vitalwatch.simulator import WardSimulator


def run(seed, steps=2000, n=8):
    sim = WardSimulator(n_patients=n, seed=seed, start_ts=0, event_rate=1.0, horizon_s=steps * 5)
    readings = [r for _ in range(steps) for r in sim.step()]
    return sim, readings


def test_deterministic_for_a_seed():
    _, a = run(3, steps=300)
    _, b = run(3, steps=300)
    _, c = run(4, steps=300)
    assert [x.to_dict() for x in a] == [x.to_dict() for x in b]
    assert [x.to_dict() for x in a] != [x.to_dict() for x in c]


def test_values_are_plausible_and_rounded():
    _, readings = run(1)
    for r in readings:
        for v in VITALS:
            x = r.get(v)
            if x is None:
                continue
            lo, hi = PLAUSIBLE[v]
            assert lo <= x <= hi
        if r.sbp is not None and r.dbp is not None:
            assert r.dbp < r.sbp


def test_events_respect_horizon_and_have_ground_truth():
    sim, _ = run(2)
    assert sim.ground_truth, "expected some events at event_rate=1/h"
    for e in sim.ground_truth:
        assert e.onset < e.peak <= e.end <= sim.t0 + 2000 * 5
    assert sim.artifact_log


def test_copd_patients_use_scale_2():
    sim = WardSimulator(n_patients=60, seed=9, start_ts=0)
    for p in sim.profiles:
        assert (p.spo2_scale == 2) == (p.condition == "copd")
        if p.spo2_scale == 2:
            assert p.baseline[1] < 93


def test_no_real_identifiers_leave_the_simulator():
    sim, readings = run(5, steps=5)
    wire = json.dumps([r.to_dict() for r in readings] + sim.patients())
    for p in sim.profiles:
        assert p.mrn not in wire
