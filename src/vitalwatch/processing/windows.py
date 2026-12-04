"""Event-time sliding windows with O(1) amortised statistics.

A window keeps the readings of the last ``span`` seconds (by *event* time,
the timestamp the monitor stamped on the reading, not the time we happened
to receive it). On every insert it updates running sums, so mean, standard
deviation and least-squares slope cost O(1); min, max and the largest
sample-to-sample jump use monotonic deques, also O(1) amortised.

Running sums drift numerically when you add and subtract millions of
floats, so values and timestamps are stored relative to a reference point
and the sums are rebuilt from scratch every few thousand operations.
"""

from __future__ import annotations

import math
from collections import deque

_REBASE_EVERY = 4096


class SlidingWindow:
    __slots__ = (
        "span", "items", "_max", "_min", "_jump", "_prev", "_med",
        "n", "sv", "svv", "st", "stt", "stv", "t_ref", "v_ref", "_ops",
    )

    def __init__(self, span: float) -> None:
        self.span = float(span)
        self.items: deque[tuple[float, float]] = deque()
        self._max: deque[tuple[float, float]] = deque()
        self._min: deque[tuple[float, float]] = deque()
        self._jump: deque[tuple[float, float]] = deque()
        self._prev: float | None = None
        self._med: float | None = None
        self.n = 0
        self.sv = self.svv = self.st = self.stt = self.stv = 0.0
        self.t_ref: float | None = None
        self.v_ref = 0.0
        self._ops = 0

    # ----------------------------------------------------------------- updates

    def add(self, ts: float, value: float) -> None:
        if self.t_ref is None:
            self.t_ref, self.v_ref = ts, value
        t = ts - self.t_ref
        v = value - self.v_ref
        self.items.append((ts, value))
        self._med = None
        self.n += 1
        self.sv += v
        self.svv += v * v
        self.st += t
        self.stt += t * t
        self.stv += t * v

        mx = self._max
        while mx and mx[-1][1] <= value:
            mx.pop()
        mx.append((ts, value))
        mn = self._min
        while mn and mn[-1][1] >= value:
            mn.pop()
        mn.append((ts, value))

        if self._prev is not None:
            d = abs(value - self._prev)
            jp = self._jump
            while jp and jp[-1][1] <= d:
                jp.pop()
            jp.append((ts, d))
        self._prev = value

        self._ops += 1
        self.evict(ts)
        if self._ops >= _REBASE_EVERY:
            self._rebase()

    def evict(self, now: float) -> None:
        cutoff = now - self.span
        items = self.items
        while items and items[0][0] <= cutoff:
            ts, value = items.popleft()
            self._med = None
            t = ts - self.t_ref
            v = value - self.v_ref
            self.n -= 1
            self.sv -= v
            self.svv -= v * v
            self.st -= t
            self.stt -= t * t
            self.stv -= t * v
            self._ops += 1
        for dq in (self._max, self._min, self._jump):
            while dq and dq[0][0] <= cutoff:
                dq.popleft()
        if not items:
            self._reset_sums()
            self._prev = None

    def _reset_sums(self) -> None:
        self.n = 0
        self.sv = self.svv = self.st = self.stt = self.stv = 0.0
        self.t_ref = None
        self._ops = 0

    def _rebase(self) -> None:
        items = list(self.items)
        self._reset_sums()
        if not items:
            return
        self.t_ref, self.v_ref = items[-1]
        for ts, value in items:
            t = ts - self.t_ref
            v = value - self.v_ref
            self.n += 1
            self.sv += v
            self.svv += v * v
            self.st += t
            self.stt += t * t
            self.stv += t * v

    # -------------------------------------------------------------- statistics

    def __len__(self) -> int:
        return self.n

    @property
    def mean(self) -> float:
        return self.v_ref + self.sv / self.n if self.n else math.nan

    @property
    def std(self) -> float:
        if self.n < 2:
            return math.nan if self.n == 0 else 0.0
        var = (self.svv - self.sv * self.sv / self.n) / self.n
        return math.sqrt(var) if var > 0 else 0.0

    @property
    def min(self) -> float:
        return self._min[0][1] if self._min else math.nan

    @property
    def max(self) -> float:
        return self._max[0][1] if self._max else math.nan

    @property
    def max_jump(self) -> float:
        return self._jump[0][1] if self._jump else 0.0

    @property
    def median(self) -> float:
        """Robust centre. O(n log n) but n is small (12 / 60 samples) and cached."""
        if self._med is not None:
            return self._med
        n = len(self.items)
        if not n:
            return math.nan
        vals = sorted(v for _, v in self.items)
        mid = n // 2
        self._med = vals[mid] if n % 2 else 0.5 * (vals[mid - 1] + vals[mid])
        return self._med

    @property
    def last(self) -> float:
        return self.items[-1][1] if self.items else math.nan

    @property
    def slope(self) -> float:
        """Least-squares slope in units per minute (0 if under 3 points)."""
        n = self.n
        if n < 3:
            return 0.0
        den = n * self.stt - self.st * self.st
        if den <= 1e-9:
            return 0.0
        return 60.0 * (n * self.stv - self.st * self.sv) / den

    def fraction(self, predicate) -> float:
        if not self.items:
            return 0.0
        return sum(1 for _, v in self.items if predicate(v)) / len(self.items)

    def values(self) -> list[float]:
        return [v for _, v in self.items]
