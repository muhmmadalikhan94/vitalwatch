import math

import numpy as np
import pytest

from vitalwatch.processing.windows import SlidingWindow


def brute(items, now, span):
    vals = [(t, v) for t, v in items if t > now - span]
    ts = np.array([t for t, _ in vals])
    vs = np.array([v for _, v in vals])
    return ts, vs


@pytest.mark.parametrize("seed", range(5))
def test_stats_match_brute_force(seed):
    rng = np.random.default_rng(seed)
    w = SlidingWindow(60.0)
    items = []
    t = 1_700_000_000.0
    for _ in range(3000):
        t += float(rng.uniform(1, 9))
        v = float(rng.normal(80, 10))
        w.add(t, v)
        items.append((t, v))
        ts, vs = brute(items, t, 60.0)
        assert len(w) == len(vs)
        assert w.mean == pytest.approx(vs.mean(), abs=1e-9)
        assert w.std == pytest.approx(vs.std(), abs=1e-7)
        assert w.min == vs.min() and w.max == vs.max()
        assert w.median == pytest.approx(float(np.median(vs)))
        if len(vs) >= 3:
            slope = np.polyfit(ts - ts[0], vs, 1)[0] * 60
            assert w.slope == pytest.approx(slope, rel=1e-6, abs=1e-6)
        if len(vs) >= 2:
            assert w.max_jump >= np.abs(np.diff(vs)).max() - 1e-12


def test_slope_of_a_clean_ramp():
    w = SlidingWindow(300)
    for i in range(60):
        w.add(i * 5.0, 100 + 0.5 * i)  # +0.5 every 5 s = +6 per minute
    assert w.slope == pytest.approx(6.0)


def test_evict_empties_and_resets():
    w = SlidingWindow(10)
    w.add(0.0, 1.0)
    w.add(5.0, 2.0)
    w.evict(100.0)
    assert len(w) == 0
    assert math.isnan(w.mean) and math.isnan(w.median)
    w.add(101.0, 7.0)
    assert w.mean == 7.0 and w.max_jump == 0.0


def test_max_jump_detects_step_and_forgets_it():
    w = SlidingWindow(30)
    for i in range(10):
        w.add(i * 5.0, 97.0)
    w.add(50.0, 60.0)  # probe falls off
    assert w.max_jump == pytest.approx(37.0)
    for i in range(11, 20):
        w.add(i * 5.0, 60.0)
    assert w.max_jump == 0.0  # the step has left the window


def test_numerically_stable_over_long_runs():
    w = SlidingWindow(60)
    t = 0.0
    for i in range(200_000):
        t += 5
        w.add(1e9 + t, 36.8 + 0.01 * math.sin(i))
    assert w.std < 0.02
    assert w.mean == pytest.approx(36.8, abs=0.01)
