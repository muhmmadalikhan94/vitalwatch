import pytest

from vitalwatch.processing import news2 as N


@pytest.mark.parametrize("rr,score", [(8, 3), (9, 1), (11, 1), (12, 0), (20, 0), (21, 2), (24, 2), (25, 3)])
def test_resp_rate(rr, score):
    assert N.score_rr(rr) == score


@pytest.mark.parametrize("spo2,score", [(91, 3), (92, 2), (93, 2), (94, 1), (95, 1), (96, 0), (100, 0)])
def test_spo2_scale1(spo2, score):
    assert N.score_spo2(spo2, scale=1) == score


@pytest.mark.parametrize(
    "spo2,o2,score",
    [(83, False, 3), (84, False, 2), (86, False, 1), (88, False, 0), (92, True, 0), (95, False, 0),
     (93, True, 1), (95, True, 2), (97, True, 3)],
)
def test_spo2_scale2(spo2, o2, score):
    assert N.score_spo2(spo2, scale=2, on_oxygen=o2) == score


@pytest.mark.parametrize("sbp,score", [(90, 3), (91, 2), (100, 2), (101, 1), (110, 1), (111, 0), (219, 0), (220, 3)])
def test_sbp(sbp, score):
    assert N.score_sbp(sbp) == score


@pytest.mark.parametrize("hr,score", [(40, 3), (41, 1), (50, 1), (51, 0), (90, 0), (91, 1), (110, 1), (111, 2), (130, 2), (131, 3)])
def test_pulse(hr, score):
    assert N.score_hr(hr) == score


@pytest.mark.parametrize("t,score", [(35.0, 3), (35.1, 1), (36.0, 1), (36.1, 0), (38.0, 0), (38.1, 1), (39.0, 1), (39.1, 2)])
def test_temperature(t, score):
    assert N.score_temp(t) == score


def test_missing_values_score_zero():
    total, parts = N.news2(None, None, None, None, None)
    assert total == 0 and set(parts.values()) == {0}


def test_aggregate_and_bands():
    # septic picture: RR 26 (3), SpO2 93 (2), O2 (2), SBP 95 (2), HR 125 (2), new confusion (3), T 39.4 (2)
    total, parts = N.news2(hr=125, spo2=93, rr=26, sbp=95, temp=39.4, on_oxygen=True, consciousness="C")
    assert total == 16
    assert N.band(total, parts) == "high"
    assert N.band(5) == "medium"
    assert N.band(3, {"rr": 3}) == "low-medium"
    assert N.band(2, {"rr": 2}) == "low"
