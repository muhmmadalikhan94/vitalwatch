"""Pseudonymisation at the edge.

Real identifiers (MRN, name) never enter the stream. The bedside gateway
replaces the MRN with a keyed HMAC so that

* the same patient always maps to the same pseudonym (histories still join up),
* the mapping cannot be reversed or brute-forced without the key, which lives
  only in the gateway and the hospital's identity service,
* rotating the key unlinks old and new data (useful for research exports).
"""

from __future__ import annotations

import hashlib
import hmac
import os

DEV_KEY = "vitalwatch-dev-key-change-me"


def pseudonym_key() -> bytes:
    return os.environ.get("VITALWATCH_PSEUDONYM_KEY", DEV_KEY).encode()


def pseudonymise(mrn: str, key: bytes | None = None) -> str:
    digest = hmac.new(key or pseudonym_key(), mrn.encode(), hashlib.sha256).hexdigest()
    return "PT-" + digest[:8].upper()


def age_band(age: int) -> str:
    """Generalise exact age to a 10-year band (k-anonymity friendly)."""
    lo = (age // 10) * 10
    return f"{lo}-{lo + 9}"
