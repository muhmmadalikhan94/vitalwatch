import pytest

from vitalwatch.privacy import age_band, pseudonymise
from vitalwatch.schemas import Alert, InvalidMessage, VitalReading


def good():
    return {"patient_id": "PT-1", "ts": 1.7e9, "hr": 80, "spo2": 97, "rr": 16, "sbp": 120, "dbp": 75, "temp": 36.9}


def test_roundtrip():
    r = VitalReading.from_dict(good())
    assert VitalReading.from_dict(r.to_dict()) == r


def test_missing_vitals_are_allowed():
    d = good()
    d["spo2"] = None
    d.pop("hr")
    r = VitalReading.from_dict(d)
    assert r.spo2 is None and r.hr is None


@pytest.mark.parametrize(
    "patch",
    [
        {"patient_id": ""},
        {"ts": "yesterday"},
        {"ts": float("inf")},
        {"hr": "fast"},
        {"hr": True},
        {"spo2": 140},
        {"temp": 12},
        {"consciousness": "Z"},
        {"spo2_scale": 3},
    ],
)
def test_invalid_messages_rejected(patch):
    d = {**good(), **patch}
    with pytest.raises(InvalidMessage):
        VitalReading.from_dict(d)


def test_alert_roundtrip_ignores_mongo_id():
    a = Alert(patient_id="PT-1", category="fever", severity=2, status="raised", detector="rules",
              score=0.8, ts=1.0, onset_ts=0.5)
    d = a.to_dict()
    assert d["severity_name"] == "medium"
    assert Alert.from_dict({**d, "_id": "x"}) == a


def test_pseudonym_is_stable_keyed_and_opaque():
    a = pseudonymise("MRN1234567", b"k1")
    assert a == pseudonymise("MRN1234567", b"k1")
    assert a != pseudonymise("MRN1234567", b"k2")
    assert a != pseudonymise("MRN1234568", b"k1")
    assert "1234567" not in a and a.startswith("PT-")


def test_age_band():
    assert age_band(67) == "60-69"
    assert age_band(20) == "20-29"
