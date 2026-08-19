"""
Tests for the Phase-5 journal / self-learning layer (advanced/journal.py).

Covers signal persistence, lesson recording, outcome-biased lesson ordering
(failures surface first so the LLM reasons with them), stats delegation,
archival, and pattern-analytics rendering. All DB access is mocked at the
module boundary (advanced.journal.database) — no live Postgres.

Run: python -m pytest tests/test_journal.py -q
"""
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from advanced import journal


# ── record_signal ────────────────────────────────────────────────────────────

def test_record_signal_success(monkeypatch):
    monkeypatch.setattr(journal.database, "save_adv_signal", lambda sig: 42)
    num, ok = journal.record_signal({"verdict": "TRADE"}, meta={"provider": "x"})
    assert num == 42
    assert ok is True


def test_record_signal_merges_meta_into_payload():
    saved = {}

    def fake_save(sig):
        saved["sig"] = sig
        return 7

    with patch.object(journal.database, "save_adv_signal", fake_save):
        num, ok = journal.record_signal({"verdict": "TRADE", "bias": "long"}, meta={"model": "m"})
    assert (num, ok) == (7, True)
    assert saved["sig"]["verdict"] == "TRADE"
    assert saved["sig"]["_meta"]["model"] == "m"


def test_record_signal_db_failure_returns_none_false():
    def boom(sig):
        raise RuntimeError("db down")

    with patch.object(journal.database, "save_adv_signal", boom):
        num, ok = journal.record_signal({"verdict": "TRADE"})
    assert num is None
    assert ok is False


def test_record_signal_non_dict_short_circuits():
    with patch.object(journal.database, "save_adv_signal") as fake:
        assert journal.record_signal("nope") == (None, False)
        fake.assert_not_called()


# ── recent_signals / stats ───────────────────────────────────────────────────

def test_recent_signals_delegates():
    rows = [{"signal_num": 1, "verdict": "TRADE"}]
    with patch.object(journal.database, "get_adv_signals",
                      return_value=rows) as fake:
        assert journal.recent_signals(limit=5) == rows
    fake.assert_called_once_with(limit=5)


def test_recent_signals_failure_returns_empty():
    with patch.object(journal.database, "get_adv_signals",
                      side_effect=RuntimeError):
        assert journal.recent_signals() == []


def test_stats_delegates():
    stats_data = {"period": "week", "signals": 3, "resolved": 1}
    with patch.object(journal.database, "get_adv_stats",
                      return_value=stats_data) as fake:
        assert journal.stats(period="week") == stats_data
    fake.assert_called_once_with(period="week")


def test_stats_failure_returns_zeroed_default():
    with patch.object(journal.database, "get_adv_stats", side_effect=RuntimeError):
        s = journal.stats()
    assert s["signals"] == 0
    assert s["win_rate"] is None
    assert s["outcomes"] == {}


# ── record_lesson / resolve_signal ───────────────────────────────────────────

def test_record_lesson_success():
    with patch.object(journal.database, "save_adv_lesson") as fake:
        assert journal.record_lesson(3, "hit_target", "clean move") is True
    fake.assert_called_once_with(3, "hit_target", "clean move", {})


def test_record_lesson_passes_payload():
    with patch.object(journal.database, "save_adv_lesson") as fake:
        journal.record_lesson(3, "hit_sl", "swept", payload={"reason": "news"})
    fake.assert_called_once_with(3, "hit_sl", "swept", {"reason": "news"})


def test_record_lesson_failure_returns_false():
    with patch.object(journal.database, "save_adv_lesson", side_effect=RuntimeError):
        assert journal.record_lesson(3, "hit_sl", "swept") is False


def test_resolve_signal_defaults_note():
    with patch.object(journal, "record_lesson", return_value=True) as fake:
        assert journal.resolve_signal(9, "hit_target") is True
    fake.assert_called_once()
    args = fake.call_args[0]
    assert args[0] == 9
    assert args[1] == "hit_target"
    assert "9" in args[2]


# ── lessons_context: outcome-biased ordering ─────────────────────────────────

def _lesson(signal_num, outcome, notes="", id_=0):
    return {"signal_num": signal_num, "outcome": outcome, "notes": notes,
            "id": id_}


def test_lessons_context_failures_first():
    """hit_sl / swept_reversed surface before wins regardless of recency."""
    rows = [
        _lesson(1, "hit_target", "worked", 5),      # newest
        _lesson(2, "hit_sl", "swept hard", 4),
        _lesson(3, "swept_reversed", "trapped", 3),
        _lesson(4, "waited_out", "stayed flat", 2),
        _lesson(5, "no_resolution", "still open", 1),
    ]
    with patch.object(journal.database, "get_adv_lessons", return_value=rows):
        ctx = journal.lessons_context(limit=8)

    assert ctx.startswith("Recent Advanced Analyzing lessons")
    # Priority order: 2 (hit_sl) → 3 (swept_reversed) → 1 (hit_target) →
    # 4 (waited_out) → 5 (no_resolution). Newer #1 does NOT beat older #2.
    order = [ctx.find(f"signal #{n}") for n in (2, 3, 1, 4, 5)]
    assert all(i >= 0 for i in order)
    assert order == sorted(order)
    assert "⚠️" in ctx
    assert "swept hard" in ctx
    assert "✓" in ctx


def test_lessons_context_respects_limit():
    rows = [_lesson(i, "hit_sl", "loss") for i in range(20)]
    with patch.object(journal.database, "get_adv_lessons", return_value=rows):
        ctx = journal.lessons_context(limit=4)
    bullets = [l for l in ctx.splitlines() if l.startswith("- ")]
    assert len(bullets) == 4


def test_lessons_context_empty():
    with patch.object(journal.database, "get_adv_lessons", return_value=[]):
        assert journal.lessons_context() == ""


def test_lessons_context_db_failure_returns_empty():
    with patch.object(journal.database, "get_adv_lessons", side_effect=RuntimeError):
        assert journal.lessons_context() == ""


# ── archive_old_signals ──────────────────────────────────────────────────────

def test_archive_old_signals_delegates():
    with patch.object(journal.database, "archive_adv_signals",
                      return_value=12) as fake:
        assert journal.archive_old_signals(days=45) == 12
    fake.assert_called_once_with(days=45)


def test_archive_old_signals_failure_returns_zero():
    with patch.object(journal.database, "archive_adv_signals",
                      side_effect=RuntimeError):
        assert journal.archive_old_signals(days=30) == 0


# ── pattern_analysis ─────────────────────────────────────────────────────────

def _analytics():
    return {
        "total": {"resolved": 4, "win_rate": 50.0},
        "by_bias": {
            "short": {"resolved": 2, "hit_target": 1, "hit_sl": 1},
            "long":  {"resolved": 2, "hit_target": 0, "hit_sl": 2},
        },
        "by_session": {},
        "by_quality_band": {},
    }


def test_pattern_analysis_renders_worst_first():
    with patch.object(journal.database, "get_adv_pattern_analysis",
                      return_value=_analytics()):
        ctx = journal.pattern_analysis()
    assert "Pattern analysis of 4 resolved signals" in ctx
    # 0% win-rate bias (long) surfaces before the 50% one (short).
    assert ctx.find("long") < ctx.find("short")
    assert "underperforming" in ctx
    assert "short" in ctx
    assert "win 0.0%" in ctx


def test_pattern_analysis_empty_when_no_resolved():
    with patch.object(journal.database, "get_adv_pattern_analysis",
                      return_value={"total": {"resolved": 0}}):
        assert journal.pattern_analysis() == ""


def test_pattern_analysis_db_failure_returns_empty():
    with patch.object(journal.database, "get_adv_pattern_analysis",
                      side_effect=RuntimeError):
        assert journal.pattern_analysis() == ""


def test_group_win_rate_undecided_is_none():
    assert journal._group_win_rate({"hit_target": 0, "hit_sl": 0}) == (None, 0)


def test_group_win_rate_rounds():
    win, decided = journal._group_win_rate({"hit_target": 1, "hit_sl": 3})
    assert win == 25.0
    assert decided == 4


def test_stats_sample_size_threshold_logic():
    """Verify that get_adv_stats returns win_rate=None when sample < MIN_RESOLVED_SAMPLE_SIZE."""
    import database
    from unittest.mock import MagicMock

    # Case 1: 3 resolved decided trades (< 5) -> sample_sufficient is False, win_rate is None
    fake_conn = MagicMock()
    fake_cur = MagicMock()
    fake_cur.fetchone.return_value = [10]
    fake_cur.fetchall.return_value = [("hit_target", 2), ("hit_sl", 1), ("waited_out", 4)]

    with patch.object(database, "_pool_conn") as pool_mock:
        pool_mock.return_value.__enter__.return_value = (fake_conn, fake_cur)
        res = database.get_adv_stats(period="all")
        assert res["signals"] == 10
        assert res["resolved"] == 7  # 2 + 1 + 4
        assert res["wins"] == 2
        assert res["losses"] == 1
        assert res["decided"] == 3
        assert res["sample_sufficient"] is False
        assert res["win_rate"] is None
        assert res["outcomes"]["waited_out"] == 4

    # Case 2: 5 resolved decided trades (>= 5) -> sample_sufficient is True, win_rate is 60.0%
    fake_cur.fetchall.return_value = [("hit_target", 3), ("hit_sl", 2), ("waited_out", 1)]
    with patch.object(database, "_pool_conn") as pool_mock:
        pool_mock.return_value.__enter__.return_value = (fake_conn, fake_cur)
        res = database.get_adv_stats(period="all")
        assert res["decided"] == 5
        assert res["sample_sufficient"] is True
        assert res["win_rate"] == 60.0
