"""R (Return) feature — rolling 24-hour IST eligibility predicate tests.

The predicate (``_r_eligible_utc`` in dashboard/app.py) is the single shared
definition of Return-window eligibility used by both ``goldbrain_history``
annotation and the ``/pro/goldbrain/return/<num>`` endpoint.

Key contract under test: a signal is eligible for exactly 24 rolling hours
from its SERVER-STORED ``created_at`` (stored as UTC). The window is a
duration, NOT a clock date — a signal created at 23:30 IST stays eligible
through to 23:30 IST the NEXT day regardless of any midnight boundary.
"""
import sys
import os
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dashboard.app import _r_eligible_utc, IST


def _utc(y, mo, d, h, mi=0, s=0):
    return datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc)


def _at_ist(y, mo, d, h, mi=0, s=0):
    return datetime(y, mo, d, h, mi, s, tzinfo=IST)


def test_eligible_within_24h_window():
    created = _utc(2026, 8, 28, 18, 0)  # 2026-08-28 23:30 IST
    now = _at_ist(2026, 8, 29, 22, 30)  # 23h later — still inside
    assert _r_eligible_utc(created, now) is True


def test_eligible_at_exactly_24h_window_inclusive():
    # The contract is "stays eligible 24h" — the window is inclusive of the
    # full rolling 24h, so the instant at exactly 24h is still eligible.
    created = _utc(2026, 8, 28, 18, 0)  # 2026-08-28 23:30 IST
    now = _at_ist(2026, 8, 29, 23, 30)  # exactly 24h
    assert _r_eligible_utc(created, now) is True


def test_ineligible_the_moment_after_24h():
    created = _utc(2026, 8, 28, 18, 0)
    now = _at_ist(2026, 8, 29, 23, 31)  # 24h01m — window closed
    assert _r_eligible_utc(created, now) is False


def test_rolling_window_does_not_reset_at_midnight():
    # Created 2026-08-28 23:30 IST (= 18:00 UTC). A naive latest-23:59 clock
    # would cut eligibility at 2026-08-29 23:59 IST (~24h29m). The rolling
    # window must instead hold to 23:30 IST on 08-29.
    created = _utc(2026, 8, 28, 18, 0)
    now = _at_ist(2026, 8, 29, 23, 15)  # 23h45m — still eligible
    assert _r_eligible_utc(created, now) is True


def test_naive_utc_created_at_treated_as_utc():
    # Postgres hands back naive timestamps in the app's UTC convention.
    created = datetime(2026, 8, 28, 18, 0)  # naive
    now = _at_ist(2026, 8, 29, 22, 30)
    assert _r_eligible_utc(created, now) is True


def test_string_created_at_with_z_suffix():
    created = "2026-08-28T18:00:00Z"
    now = _at_ist(2026, 8, 29, 22, 30)
    assert _r_eligible_utc(created, now) is True


def test_missing_created_at_ineligible():
    assert _r_eligible_utc(None, _at_ist(2026, 8, 29, 12, 0)) is False


def test_unparseable_created_at_ineligible():
    assert _r_eligible_utc("not-a-date", _at_ist(2026, 8, 29, 12, 0)) is False


def test_window_uses_utc_now_transparently():
    # Supplying `now` in UTC works identically to supplying it in IST.
    created = _utc(2026, 8, 28, 18, 0)
    now_utc = _utc(2026, 8, 29, 17, 29)   # = 22:59 IST, 23h29m in
    assert _r_eligible_utc(created, now_utc) is True
    now_utc = _utc(2026, 8, 29, 18, 1)    # = 23:31 IST, 24h01m out
    assert _r_eligible_utc(created, now_utc) is False