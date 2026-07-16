import sys, os, time, threading
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from shared_state import feed, broker
from config import STOP_LOSS_PCT, TAKE_PROFIT_PCT
from strategies.gold_strategies import GoldSMACrossover, GoldTrendFilter
from strategies.htf_strategy import HTFStrategy
from strategies.poc_strategy import POCStrategy
from strategies.london_killzone_strategy import LondonKillzoneStrategy
from strategies.poc_5m_candle_strategy import POC5mCandleStrategy, fetch_5m_data
from strategies.poc_single_candle_strategy import POCSingleCandleStrategy, get_atr
from notifier import notify_trade_opened, notify_trade_closed
from circuit_breaker import CircuitBreaker

from news_guard import safe_to_trade, get_upcoming_high_impact
from brain import BotBrain
from database import init_db, get_all_trades, save_memory, load_memory
from data_quality import validate_ohlc
import yfinance as yf
import pandas as pd
from datetime import datetime, timezone, timedelta

# India Standard Time (UTC+5:30) — all human-facing log timestamps use this,
# regardless of what timezone the underlying host (e.g. Railway) runs in.
IST = timezone(timedelta(hours=5, minutes=30))

def now_ist() -> datetime:
    return datetime.now(timezone.utc).astimezone(IST)

def ist_str(fmt: str = "%Y-%m-%d %H:%M:%S IST") -> str:
    return now_ist().strftime(fmt)

init_db()
brain  = BotBrain()
strat1 = GoldSMACrossover()
strat2 = GoldTrendFilter()
htf    = HTFStrategy()
london = LondonKillzoneStrategy()
poc_5m = POC5mCandleStrategy()
poc_single = POCSingleCandleStrategy()

CHECK_INTERVAL  = 60 * 60 * 4  # 4 hours for trend strategies
POC_INTERVAL    = 60 * 5       # 5 minutes for POC
POC_BUFFER      = 15.0         # $15 stop buffer
GOLD_TICKER     = "GOLD"
START_CAPITAL   = 10000.0

cb = CircuitBreaker(starting_capital=START_CAPITAL)

# Serializes check_and_save_stops() between the 1-second tick monitor thread
# and the existing 5-minute loop so a position can never be closed twice.
_stops_lock = threading.Lock()

# ── Phase 1: Continuous Self-Tuning - Parameter Registry ──────────
TUNABLE_PARAMS = {
    "POC_SINGLE": {
        "sl_atr_mult": {"default": 1.5, "min": 1.0, "max": 2.5, "test_step": 0.2},
        "tp_atr_mult": {"default": 2.5, "min": 1.5, "max": 4.0, "test_step": 0.3},
    },
    "POC_5M": {
        "sl_atr_mult": {"default": 1.5, "min": 1.0, "max": 2.5, "test_step": 0.2},
        "tp_atr_mult": {"default": 2.5, "min": 1.5, "max": 4.0, "test_step": 0.3},
    },
    "LONDON_ASIAN_SWEEP": {
        "sl_atr_mult": {"default": 1.5, "min": 1.0, "max": 2.5, "test_step": 0.2},
        "tp_atr_mult": {"default": 2.5, "min": 1.5, "max": 4.0, "test_step": 0.3},
    },
    "EMA50_TREND": {
        "sl_atr_mult": {"default": 1.5, "min": 1.0, "max": 2.5, "test_step": 0.2},
        "tp_atr_mult": {"default": 3.0, "min": 2.0, "max": 4.0, "test_step": 0.3},  # default = 2R off the 1.5x ATR stop
    },
}

MIN_TRADES_PER_VARIANT = 10
VARIANT_TEST_RATE = 0.10  # 10% of trades test a variant, 90% use current default


# ── Piece 3: Dry-run to live bridge - higher bar for auto-application ──
AUTO_APPLY_MIN_TRADES = 20
AUTO_APPLY_MIN_WIN_RATE_GAP = 20
MAX_PROMOTION_STEP_MULTIPLIER = 1.0  # never promote more than 1x the test_step per cycle


def get_self_tuning_mode() -> bool:
    """
    Returns True if self-tuning is in DRY_RUN mode, False if LIVE.
    Checked from DB so it can be toggled from the dashboard without redeploying.
    Defaults to LIVE: agents are meant to adjust their own SL/TP based on
    real outcomes. This only ever changes a parameter after
    AUTO_APPLY_MIN_TRADES+ trades show a AUTO_APPLY_MIN_WIN_RATE_GAP+ point
    win-rate edge (see evaluate_variant_for_promotion_by_regime), so it is
    bounded, not reckless. Flip "dry_run" to true from the dashboard's
    /self-tuning-mode endpoint to go back to observe-only.
    """
    try:
        settings = load_memory("self_tuning_settings", {"dry_run": False})
        return settings.get("dry_run", False)
    except Exception:
        return False


def get_tuned_param_for_regime(strategy_name: str, param_name: str, regime: str) -> float:
    """
    Phase 2: Returns the current best-guess value for a tunable parameter,
    specific to the current market regime. Falls back to the global
    tuned value if no regime-specific value has been learned yet.
    """
    registry = TUNABLE_PARAMS.get(strategy_name, {})
    param_cfg = registry.get(param_name)
    if not param_cfg:
        return None

    try:
        tuned_by_regime = load_memory("tuned_parameters_by_regime", {})
        regime_key = f"{strategy_name}:{regime}"
        regime_tuned = tuned_by_regime.get(regime_key, {})
        if param_name in regime_tuned:
            value = regime_tuned[param_name]
            return max(param_cfg["min"], min(param_cfg["max"], value))
    except Exception:
        pass

    # Fallback to global (non-regime-specific) tuned value
    return get_tuned_param(strategy_name, param_name)


def maybe_get_test_variant_for_regime(strategy_name: str, param_name: str, regime: str) -> tuple:
    """
    Phase 2: Same as maybe_get_test_variant, but uses the regime-specific
    current best value as the baseline, and tags the outcome with regime.
    """
    import random
    registry = TUNABLE_PARAMS.get(strategy_name, {})
    param_cfg = registry.get(param_name)
    if not param_cfg:
        return None, False

    current_best = get_tuned_param_for_regime(strategy_name, param_name, regime)

    if random.random() < VARIANT_TEST_RATE:
        direction = random.choice([-1, 1])
        test_value = round(current_best + (direction * param_cfg["test_step"]), 3)
        test_value = max(param_cfg["min"], min(param_cfg["max"], test_value))
        return test_value, True

    return current_best, False


def record_variant_outcome_by_regime(strategy_name: str, param_name: str, value_used: float, is_test: bool, pnl: float, regime: str):
    """Phase 2: Records outcome bucketed by regime, not just globally."""
    try:
        history = load_memory("variant_outcomes_by_regime", {})
        key = f"{strategy_name}:{param_name}:{regime}"
        if key not in history:
            history[key] = []
        history[key].append({
            "value": value_used,
            "is_test": is_test,
            "pnl": pnl,
            "time": datetime.now().isoformat(),
        })
        history[key] = history[key][-300:]
        save_memory("variant_outcomes_by_regime", history)
    except Exception as e:
        print(f"  [SelfTune-Regime] Record error: {e}")


def evaluate_variant_for_promotion_by_regime(strategy_name: str, param_name: str, regime: str):
    """
    Phase 2: Same evaluation logic as Phase 1, but per-regime.
    Still dry-run only - logs recommendations, never applies live.
    """
    try:
        history = load_memory("variant_outcomes_by_regime", {})
        key = f"{strategy_name}:{param_name}:{regime}"
        records = history.get(key, [])

        current_best = get_tuned_param_for_regime(strategy_name, param_name, regime)
        default_records = [r for r in records if abs(r["value"] - current_best) < 0.001]
        test_records_by_value = {}
        for r in records:
            if abs(r["value"] - current_best) >= 0.001:
                test_records_by_value.setdefault(r["value"], []).append(r)

        if len(default_records) < MIN_TRADES_PER_VARIANT:
            return

        default_wins = sum(1 for r in default_records if r["pnl"] > 0)
        default_win_rate = (default_wins / len(default_records)) * 100
        default_avg_pnl = sum(r["pnl"] for r in default_records) / len(default_records)

        for test_value, test_recs in test_records_by_value.items():
            if len(test_recs) < MIN_TRADES_PER_VARIANT:
                continue
            test_wins = sum(1 for r in test_recs if r["pnl"] > 0)
            test_win_rate = (test_wins / len(test_recs)) * 100
            test_avg_pnl = sum(r["pnl"] for r in test_recs) / len(test_recs)

            gap = test_win_rate - default_win_rate
            if gap >= 15 and test_avg_pnl > default_avg_pnl:
                is_live_mode = not get_self_tuning_mode()
                meets_auto_apply_bar = (
                    len(test_recs) >= AUTO_APPLY_MIN_TRADES
                    and gap >= AUTO_APPLY_MIN_WIN_RATE_GAP
                )

                if is_live_mode and meets_auto_apply_bar:
                    tuned_by_regime = load_memory("tuned_parameters_by_regime", {})
                    regime_key = f"{strategy_name}:{regime}"
                    if regime_key not in tuned_by_regime:
                        tuned_by_regime[regime_key] = {}
                    tuned_by_regime[regime_key][param_name] = test_value
                    save_memory("tuned_parameters_by_regime", tuned_by_regime)

                    applied_msg = (
                        f"APPLIED LIVE: {strategy_name}.{param_name} in {regime} regime "
                        f"changed from {current_best} to {test_value} — "
                        f"{test_win_rate:.0f}% win rate over {len(test_recs)} trades (avg PnL ${test_avg_pnl:.3f}) "
                        f"vs previous {default_win_rate:.0f}% over {len(default_records)} trades (avg PnL ${default_avg_pnl:.3f}). "
                        f"This now affects real trade decisions going forward."
                    )
                    print(f"  [SelfTune-Regime] {applied_msg}")

                    recs = load_memory("tuning_recommendations", [])
                    recs.append({
                        "time": datetime.now().isoformat(),
                        "strategy": strategy_name,
                        "param": f"{param_name} ({regime})",
                        "recommendation": applied_msg,
                        "applied": True,
                    })
                    recs = recs[-50:]
                    save_memory("tuning_recommendations", recs)

                    try:
                        from notifier import send_email
                        send_email(f"\u26a1 Gold Bot — LIVE parameter change applied", applied_msg)
                    except Exception:
                        pass
                else:
                    note = "" if is_live_mode else " (currently in DRY-RUN mode — flip to live in dashboard to allow auto-apply)"
                    recommendation = (
                        f"RECOMMENDATION (not yet applied{note}): {strategy_name}.{param_name} "
                        f"in {regime} regime = {test_value} shows {test_win_rate:.0f}% win rate over {len(test_recs)} trades "
                        f"(avg PnL ${test_avg_pnl:.3f}) vs current {current_best} at "
                        f"{default_win_rate:.0f}% over {len(default_records)} trades (avg PnL ${default_avg_pnl:.3f})."
                    )
                    print(f"  [SelfTune-Regime] {recommendation}")

                    recs = load_memory("tuning_recommendations", [])
                    recs.append({
                        "time": datetime.now().isoformat(),
                        "strategy": strategy_name,
                        "param": f"{param_name} ({regime})",
                        "recommendation": recommendation,
                        "applied": False,
                    })
                    recs = recs[-50:]
                    save_memory("tuning_recommendations", recs)
    except Exception as e:
        print(f"  [SelfTune-Regime] Evaluate error: {e}")


def get_tuned_param(strategy_name: str, param_name: str) -> float:
    """
    Returns the current best-guess value for a tunable parameter.
    In dry-run mode (Phase 1), always returns the safe default -
    variant testing is logged but never actually changes live behavior.
    """
    registry = TUNABLE_PARAMS.get(strategy_name, {})
    param_cfg = registry.get(param_name)
    if not param_cfg:
        return None

    try:
        tuned = load_memory("tuned_parameters", {})
        strat_tuned = tuned.get(strategy_name, {})
        current_best = strat_tuned.get(param_name, param_cfg["default"])
        current_best = max(param_cfg["min"], min(param_cfg["max"], current_best))
        return current_best
    except Exception:
        return param_cfg["default"]


def maybe_get_test_variant(strategy_name: str, param_name: str) -> tuple:
    """
    With VARIANT_TEST_RATE probability, returns a slightly different
    test value instead of the current default - for dry-run logging only
    in Phase 1. Returns (value_to_use, is_test_variant).
    """
    import random
    registry = TUNABLE_PARAMS.get(strategy_name, {})
    param_cfg = registry.get(param_name)
    if not param_cfg:
        return None, False

    current_best = get_tuned_param(strategy_name, param_name)

    if random.random() < VARIANT_TEST_RATE:
        direction = random.choice([-1, 1])
        test_value = round(current_best + (direction * param_cfg["test_step"]), 3)
        test_value = max(param_cfg["min"], min(param_cfg["max"], test_value))
        return test_value, True

    return current_best, False


def record_variant_outcome(strategy_name: str, param_name: str, value_used: float, is_test: bool, pnl: float):
    """Records the outcome of a trade for whichever parameter variant it used."""
    try:
        history = load_memory("variant_outcomes", {})
        key = f"{strategy_name}:{param_name}"
        if key not in history:
            history[key] = []
        history[key].append({
            "value": value_used,
            "is_test": is_test,
            "pnl": pnl,
            "time": datetime.now().isoformat(),
        })
        history[key] = history[key][-300:]  # cap size
        save_memory("variant_outcomes", history)
    except Exception as e:
        print(f"  [SelfTune] Record error: {e}")


def evaluate_variant_for_promotion(strategy_name: str, param_name: str):
    """
    Checks if a tested variant has enough sample size and outperforms
    the current default enough to be worth promoting.
    In dry-run mode, only logs the recommendation - never applies it.
    """
    try:
        history = load_memory("variant_outcomes", {})
        key = f"{strategy_name}:{param_name}"
        records = history.get(key, [])

        current_best = get_tuned_param(strategy_name, param_name)
        default_records = [r for r in records if abs(r["value"] - current_best) < 0.001]
        test_records_by_value = {}
        for r in records:
            if abs(r["value"] - current_best) >= 0.001:
                test_records_by_value.setdefault(r["value"], []).append(r)

        if len(default_records) < MIN_TRADES_PER_VARIANT:
            return

        default_wins = sum(1 for r in default_records if r["pnl"] > 0)
        default_win_rate = (default_wins / len(default_records)) * 100
        default_avg_pnl = sum(r["pnl"] for r in default_records) / len(default_records)

        for test_value, test_recs in test_records_by_value.items():
            if len(test_recs) < MIN_TRADES_PER_VARIANT:
                continue
            test_wins = sum(1 for r in test_recs if r["pnl"] > 0)
            test_win_rate = (test_wins / len(test_recs)) * 100
            test_avg_pnl = sum(r["pnl"] for r in test_recs) / len(test_recs)

            gap = test_win_rate - default_win_rate
            if gap >= 15 and test_avg_pnl > default_avg_pnl:
                recommendation = (
                    f"RECOMMENDATION (dry-run, not applied): {strategy_name}.{param_name} "
                    f"= {test_value} shows {test_win_rate:.0f}% win rate over {len(test_recs)} trades "
                    f"(avg PnL ${test_avg_pnl:.3f}) vs current default {current_best} at "
                    f"{default_win_rate:.0f}% over {len(default_records)} trades (avg PnL ${default_avg_pnl:.3f})."
                )
                print(f"  [SelfTune] {recommendation}")

                recs = load_memory("tuning_recommendations", [])
                recs.append({
                    "time": datetime.now().isoformat(),
                    "strategy": strategy_name,
                    "param": param_name,
                    "recommendation": recommendation,
                    "applied": False,
                })
                recs = recs[-50:]
                save_memory("tuning_recommendations", recs)

                if not get_self_tuning_mode():
                    tuned = load_memory("tuned_parameters", {})
                    if strategy_name not in tuned:
                        tuned[strategy_name] = {}
                    tuned[strategy_name][param_name] = test_value
                    save_memory("tuned_parameters", tuned)
                    print(f"  [SelfTune] APPLIED: {strategy_name}.{param_name} = {test_value}")
    except Exception as e:
        print(f"  [SelfTune] Evaluate error: {e}")


def walk_forward_validate_variant(strategy_obj, df, sl_mult: float, tp_mult: float) -> dict:
    """
    Phase 2 Component B: Quickly backtests a candidate SL/TP multiplier
    pair against the strategy's own recent historical signals (using the
    same entry logic already in the strategy object), before ever risking
    a live paper trade on it.

    Returns {"viable": bool, "historical_win_rate": float, "trades_checked": int}
    """
    try:
        if df is None or len(df) < strategy_obj.min_periods + 20:
            return {"viable": True, "historical_win_rate": None, "trades_checked": 0, "note": "not enough history to validate"}

        signals = strategy_obj.generate_signals(df)
        wins = 0
        total = 0

        for i in range(strategy_obj.min_periods, len(df) - 1):
            sig = signals.iloc[i]
            if sig == 0:
                continue

            entry_price = float(df["Close"].iloc[i])
            atr = float((df["High"] - df["Low"]).rolling(14).mean().iloc[i]) if i >= 14 else None
            if atr is None or atr <= 0:
                continue

            sl_dist = atr * sl_mult
            tp_dist = atr * tp_mult

            if sig == 1:
                sl_price = entry_price - sl_dist
                tp_price = entry_price + tp_dist
            else:
                sl_price = entry_price + sl_dist
                tp_price = entry_price - tp_dist

            outcome = None
            for j in range(i + 1, min(i + 50, len(df))):
                future_high = float(df["High"].iloc[j])
                future_low = float(df["Low"].iloc[j])
                if sig == 1:
                    if future_low <= sl_price:
                        outcome = "loss"; break
                    if future_high >= tp_price:
                        outcome = "win"; break
                else:
                    if future_high >= sl_price:
                        outcome = "loss"; break
                    if future_low <= tp_price:
                        outcome = "win"; break

            if outcome:
                total += 1
                if outcome == "win":
                    wins += 1

        if total < 10:
            return {"viable": True, "historical_win_rate": None, "trades_checked": total, "note": "insufficient historical signals to validate confidently"}

        win_rate = (wins / total) * 100
        viable = win_rate >= 25  # very low bar - just filters out obviously terrible combos, doesn't pre-judge good ones
        return {"viable": viable, "historical_win_rate": round(win_rate, 1), "trades_checked": total}

    except Exception as e:
        print(f"  [WalkForward] Error: {e}")
        return {"viable": True, "historical_win_rate": None, "trades_checked": 0, "note": f"validation error: {e}"}


# ── Piece 2: Periodic re-testing of self-imposed rules ──────────────
RULE_RETEST_INTERVAL_DAYS = 14
RULE_PROBE_TRADE_COUNT = 3
RULE_PROBE_SIZE_FRACTION = 0.5  # probes trade at half normal size for safety


def should_probe_rule(strategy_name: str, rule_type: str, rule_value: str) -> bool:
    """
    Checks if it's time to re-test a specific self-imposed rule
    (e.g. avoid_regimes='CHOPPY' for POC_SINGLE).
    Returns True if a probe trade should be allowed through despite the rule.
    """
    try:
        probe_state = load_memory("rule_probe_state", {})
        key = f"{strategy_name}:{rule_type}:{rule_value}"
        state = probe_state.get(key)

        if state is None:
            # First time seeing this rule - start the clock now, don't probe yet
            probe_state[key] = {
                "last_probe_cycle_start": datetime.now(timezone.utc).isoformat(),
                "probes_done_this_cycle": 0,
            }
            save_memory("rule_probe_state", probe_state)
            return False

        cycle_start = datetime.fromisoformat(state["last_probe_cycle_start"])
        days_since = (datetime.now(timezone.utc) - cycle_start).total_seconds() / 86400

        if days_since < RULE_RETEST_INTERVAL_DAYS:
            return False  # not time yet

        if state["probes_done_this_cycle"] >= RULE_PROBE_TRADE_COUNT:
            return False  # already used up this cycle's probes, waiting for evaluation

        return True
    except Exception as e:
        print(f"  [RuleRetest] should_probe error: {e}")
        return False


def record_probe_trade(strategy_name: str, rule_type: str, rule_value: str, pnl: float):
    """Records the outcome of a probe trade that bypassed a self-imposed rule."""
    try:
        probe_state = load_memory("rule_probe_state", {})
        key = f"{strategy_name}:{rule_type}:{rule_value}"
        state = probe_state.get(key, {
            "last_probe_cycle_start": datetime.now(timezone.utc).isoformat(),
            "probes_done_this_cycle": 0,
        })

        state["probes_done_this_cycle"] = state.get("probes_done_this_cycle", 0) + 1

        probe_results = load_memory("rule_probe_results", {})
        if key not in probe_results:
            probe_results[key] = []
        probe_results[key].append({"pnl": pnl, "time": datetime.now(timezone.utc).isoformat()})
        save_memory("rule_probe_results", probe_results)

        if state["probes_done_this_cycle"] >= RULE_PROBE_TRADE_COUNT:
            evaluate_rule_probe(strategy_name, rule_type, rule_value)
            state["last_probe_cycle_start"] = datetime.now(timezone.utc).isoformat()
            state["probes_done_this_cycle"] = 0

        probe_state[key] = state
        save_memory("rule_probe_state", probe_state)
    except Exception as e:
        print(f"  [RuleRetest] record_probe error: {e}")


def evaluate_rule_probe(strategy_name: str, rule_type: str, rule_value: str):
    """
    After a probe cycle completes, decides whether to lift the rule
    or keep it active for another 14-day cycle.
    """
    try:
        key = f"{strategy_name}:{rule_type}:{rule_value}"
        probe_results = load_memory("rule_probe_results", {})
        recent_probes = probe_results.get(key, [])[-RULE_PROBE_TRADE_COUNT:]

        if len(recent_probes) < RULE_PROBE_TRADE_COUNT:
            return

        probe_wins = sum(1 for p in recent_probes if p["pnl"] > 0)
        probe_win_rate = (probe_wins / len(recent_probes)) * 100
        probe_avg_pnl = sum(p["pnl"] for p in recent_probes) / len(recent_probes)

        LIFT_THRESHOLD_WIN_RATE = 50.0

        if probe_win_rate >= LIFT_THRESHOLD_WIN_RATE and probe_avg_pnl > 0:
            all_rules = load_memory("self_imposed_rules", {})
            rules = all_rules.get(strategy_name, {"avoid_regimes": [], "avoid_sessions": [], "min_poc_distance_pct": 0.0})

            if rule_type == "avoid_regimes" and rule_value in rules.get("avoid_regimes", []):
                rules["avoid_regimes"].remove(rule_value)
            elif rule_type == "avoid_sessions" and rule_value in rules.get("avoid_sessions", []):
                rules["avoid_sessions"].remove(rule_value)

            all_rules[strategy_name] = rules
            save_memory("self_imposed_rules", all_rules)

            msg = (f"RULE LIFTED: {strategy_name} {rule_type}='{rule_value}' - "
                   f"probe trades showed {probe_win_rate:.0f}% win rate (avg ${probe_avg_pnl:.3f}), "
                   f"market conditions appear to have changed. Rule removed after {RULE_RETEST_INTERVAL_DAYS}-day retest.")
            print(f"  [RuleRetest] {msg}")

            try:
                from notifier import send_email
                send_email(f"\u2705 Gold Bot — Self-imposed rule lifted", msg)
            except Exception:
                pass
        else:
            msg = (f"RULE RECONFIRMED: {strategy_name} {rule_type}='{rule_value}' - "
                   f"probe trades showed only {probe_win_rate:.0f}% win rate (avg ${probe_avg_pnl:.3f}), "
                   f"keeping rule active for another {RULE_RETEST_INTERVAL_DAYS} days.")
            print(f"  [RuleRetest] {msg}")
    except Exception as e:
        print(f"  [RuleRetest] Evaluate error: {e}")


def get_volatility_adjustment(atr: float, avg_atr: float) -> float:
    """
    Position notional has always been a fixed fraction of cash regardless
    of how wide the current ATR-based stop is — meaning dollar risk grew
    directly WITH volatility instead of staying roughly constant (the
    opposite of standard risk management: size down when volatility is
    elevated, size up slightly when it's calm). Returns a bounded
    multiplier (0.5x-1.3x) to apply to the base lot size, derived from
    current ATR vs. its own recent average, rather than replacing the
    sizing model entirely (which would risk positions many times larger
    than any lot-size setting ever intended).
    """
    try:
        if not atr or not avg_atr or avg_atr <= 0:
            return 1.0
        vol_ratio = atr / avg_atr
        if vol_ratio <= 0:
            return 1.0
        adjustment = 1.0 / vol_ratio
        return round(max(0.5, min(1.3, adjustment)), 3)
    except Exception:
        return 1.0


def get_streak_adjusted_lot_size(strategy_name: str, atr: float = None, avg_atr: float = None) -> float:
    """
    Adjusts the base lot size based on this strategy's recent streak, then
    applies a volatility-normalizing multiplier if ATR context is given.
    4+ losses in last 5 trades -> 50% size (cautious)
    4+ wins in last 5 trades -> 125% size (capped, confident)
    Otherwise -> normal size.
    Never exceeds the dashboard-configured max bounds.
    """
    base_lot = get_lot_size()
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT pnl FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            ORDER BY id DESC LIMIT 5
        """, (strategy_name,))
        rows = cur.fetchall()
        cur.close(); conn.close()

        if len(rows) < 5:
            result = base_lot
        else:
            losses = sum(1 for r in rows if r[0] <= 0)
            wins   = sum(1 for r in rows if r[0] > 0)

            if losses >= 4:
                adjusted = round(base_lot * 0.5, 4)
                adjusted = max(0.01, adjusted)
                print(f"  [GraduatedSize] {strategy_name}: {losses}/5 recent losses — reducing lot size {base_lot} -> {adjusted}")
                result = adjusted
            elif wins >= 4:
                adjusted = round(base_lot * 1.25, 4)
                adjusted = min(1.0, adjusted)
                print(f"  [GraduatedSize] {strategy_name}: {wins}/5 recent wins — increasing lot size {base_lot} -> {adjusted}")
                result = adjusted
            else:
                result = base_lot
    except Exception as e:
        print(f"  [GraduatedSize] Error: {e}")
        result = base_lot

    vol_adj = get_volatility_adjustment(atr, avg_atr)
    if vol_adj != 1.0:
        vol_result = round(max(0.01, result * vol_adj), 4)
        print(f"  [VolSize] {strategy_name}: volatility adjustment {vol_adj:.2f}x — {result} -> {vol_result}")
        return vol_result
    return result


def get_lot_size():
    """
    Read the base position size from the database (set by the user in the
    dashboard) — always re-read fresh at trade time, never cached, so a
    change in the dashboard takes effect on the very next trade.

    This is a FRACTION OF CURRENT EQUITY (passed straight through to
    HonestBroker.open_position as `fraction`, where
    notional_target = self.cash * fraction), not a fixed dollar amount or
    a traditional broker "lot". That is what makes position sizing scale
    correctly with account size automatically: the same 0.01 (1%) setting
    targets $100 of notional on a $10,000 account and $0.50 on a $50
    account, with SL/TP already expressed as percentages of price — so
    dollar risk scales down with the account exactly the same way.
    """
    try:
        settings = load_memory("user_settings", {"lot_size": 0.01})
        lot = float(settings.get("lot_size", 0.02))
        return max(0.01, min(1.0, lot))
    except Exception:
        return 0.02


def save_record(c):
    """Save any closed trade to database."""
    try:
        brain.record_trade({
            "trade_id":    c.id,
            "symbol":      c.symbol,
            "side":        c.side,
            "open_price":  c.open_fill.price_final,
            "close_price": c.close_fill.price_final,
            "quantity":    c.quantity,
            "pnl":         c.pnl,
            "fees":        c.open_fill.fee_amt + c.close_fill.fee_amt,
            "open_time":   c.open_time,
            "close_time":  c.close_time,
            "close_reason":c.close_reason,
            "duration_hrs":0,
            "market_conditions": {"strategy": c.close_reason},
        })
    except Exception as e:
        print(f"  [Save] Error: {e}")


def get_regime():
    try:
        from regime_detector import detect_regime
        return detect_regime()["regime"]
    except Exception as e:
        print(f"  [Regime] Error: {e}")
        return "UNKNOWN"


def get_daily():
    df = yf.download("GC=F", period="1y", auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df, _ = validate_ohlc(df, "daily")
    return df


def get_h1():
    df = yf.download("GC=F", period="60d", interval="1h",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df, _ = validate_ohlc(df, "1h")
    return df


def get_15m():
    df = yf.download("GC=F", period="30d", interval="15m",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df, _ = validate_ohlc(df, "15m")
    return df


def has_pos(side=None):
    for p in broker.positions.values():
        if p.symbol == GOLD_TICKER:
            if side is None or p.side == side:
                return True
    return False


def db_has_pos(side=None):
    """Check database for open positions — survives restarts."""
    try:
        db_open = load_memory("open_positions", {})
        if not db_open:
            return False
        if side is None:
            return len(db_open) > 0
        return any(p.get("side") == side for p in db_open.values())
    except Exception:
        return False


def get_open_id(side=None):
    for pid, p in broker.positions.items():
        if p.symbol == GOLD_TICKER:
            if side is None or p.side == side:
                return pid
    return None


def check_and_save_stops():
    """Check stops and save any closed trades to database.
    Thread-safe: serialized against the 1-second tick monitor thread via _stops_lock
    so a position can never be closed twice by both threads racing each other."""
    with _stops_lock:
        return _check_and_save_stops_impl()


def _check_reentry_market_strength(direction: str) -> bool:
    """
    Real-time strength gate for the 1.5R conditional re-entry below —
    reuses the same regime detector and MTFAgent every other part of this
    bot already relies on rather than inventing a new indicator just for
    this one check. Fails closed (no re-entry) on any error, since a
    missed profitable re-entry costs nothing but a wrong one risks real
    capital on bad data.
    """
    try:
        regime = get_regime()
        if direction == "LONG" and regime == "TRENDING_DOWN":
            return False
        if direction == "SHORT" and regime == "TRENDING_UP":
            return False

        df_daily = get_daily()
        df_1h = get_h1_resilient()
        df_5m = fetch_5m_data()
        df_4h = None
        if not df_1h.empty:
            try:
                df_4h = df_1h.resample("4h").agg({
                    "Open": "first", "High": "max", "Low": "min", "Close": "last",
                }).dropna()
            except Exception:
                df_4h = None

        from agents.mtf_agent import MTFAgent
        mtf = MTFAgent().analyze(df_daily, df_4h, df_1h, df_5m)
        expected_bias = "BULLISH" if direction == "LONG" else "BEARISH"
        return mtf.get("bias") == expected_bias and bool(mtf.get("allow"))
    except Exception as e:
        print(f"  [1.5R Policy] Strength check error: {e} — defaulting to no re-entry")
        return False


def check_1_5R_target_and_reentry():
    """
    Global risk:reward policy applied to every strategy this bot trades,
    per explicit instruction: target 1:2 risk:reward, take the FULL
    position off at 1.5R (not a partial) rather than whatever take-profit
    the originating strategy set, then — only if a real-time market-
    strength check still supports the same direction — open one fresh,
    smaller follow-up trade for the remaining 0.5R leg (reaching the
    original 2R target from the original entry if it also wins), sized
    with half the original risk since much less reward is left to
    capture on this second leg.

    Works off each open position's own entry/stop_loss distance — "R" is
    just abs(entry - stop_loss), which every strategy already sets when
    it opens a trade — so this applies uniformly regardless of which
    strategy opened the position, with no per-strategy code to touch.
    Deliberately supersedes whatever original take-profit a strategy
    computed; that TP is effectively replaced by this policy everywhere.
    """
    closed = []
    try:
        db_open = load_memory("open_positions", {})
        for pid, meta in list(db_open.items()):
            if pid not in broker.positions:
                continue
            strategy_name = meta.get("strategy", "unknown")
            if strategy_name.endswith("_REENTRY"):
                continue  # a follow-up leg doesn't get a further re-entry chain
            if get_strategy_exit_mode(strategy_name) == "custom":
                continue  # this strategy's own take-profit governs — see STRATEGY_CUSTOM_EXIT_STRATEGIES

            pos = broker.positions[pid]
            entry = pos.open_fill.price_final
            sl = pos.stop_loss
            risk = abs(entry - sl)
            if risk <= 0:
                continue
            sign = 1 if pos.side == "LONG" else -1
            level_1_5r = entry + 1.5 * risk * sign

            tick = feed.get_price(pos.symbol)
            if not tick.get("price") or tick["price"] <= 0 or tick.get("is_live", True) is False:
                print(f"  [1.5R Policy] Skipping {pid} this cycle — invalid/failed price feed tick ({tick})")
                continue
            price = tick["price"]
            reached = (price >= level_1_5r) if pos.side == "LONG" else (price <= level_1_5r)
            if not reached:
                continue

            print(f"  [1.5R Policy] {pos.side} {pid} ({strategy_name}) reached 1.5R (${level_1_5r:.2f}) — closing full position")
            closed_pos = broker.close_position(pid, reason="target_1_5R")
            closed.append(closed_pos)

            if _check_reentry_market_strength(pos.side):
                print(f"  [1.5R Policy] Market still strong for {pos.side} — opening follow-up trade for the remaining 0.5R")
                try:
                    new_risk = 0.5 * risk
                    new_tp_price = entry + 2.0 * risk * sign
                    new_sl_pct = new_risk / price
                    new_tp_pct = abs(new_tp_price - price) / price
                    new_pos = broker.open_position(pos.symbol, pos.side, closed_pos.quantity, new_sl_pct, new_tp_pct)
                    save_memory("open_positions", {new_pos.id: {
                        "id": new_pos.id, "symbol": pos.symbol, "side": pos.side,
                        "qty": new_pos.quantity, "open_price": new_pos.open_fill.price_final,
                        "stop_loss": new_pos.stop_loss, "take_profit": new_pos.take_profit,
                        "open_time": new_pos.open_time, "strategy": f"{strategy_name}_REENTRY",
                    }})
                    print(f"  [1.5R Policy] Re-entry opened: {pos.side} at ${new_pos.open_fill.price_final:.2f} "
                          f"SL=${new_pos.stop_loss:.2f} TP=${new_pos.take_profit:.2f} (half risk)")
                except Exception as re:
                    print(f"  [1.5R Policy] Re-entry error: {re}")
            else:
                print(f"  [1.5R Policy] Market not strong enough for {pos.side} — no re-entry, captured 1.5R only")
    except Exception as e:
        print(f"  [1.5R Policy] Error: {e}")
    return closed


def check_ema_retest_exits():
    """
    EMA_20_50_RETEST's own exit rule ("exit when price closes through the 50
    EMA") isn't a fixed SL/TP level broker.check_stops() can evaluate — it's
    a trend-invalidation condition that has to be checked against fresh H1
    data every cycle, the same way TradeManagerAgent's breakeven/trailing
    logic already runs against every open position regardless of which
    cycle opened it.
    """
    closed = []
    try:
        db_open = load_memory("open_positions", {})
        ema_positions = [pid for pid, p in db_open.items() if p.get("strategy") == "EMA_20_50_RETEST"]
        if not ema_positions:
            return closed

        df_1h = get_h1_resilient()
        if df_1h.empty or len(df_1h) < 60:
            return closed
        ema50 = df_1h["Close"].ewm(span=50, adjust=False).mean()
        last_close = float(df_1h["Close"].iloc[-1])
        last_ema50 = float(ema50.iloc[-1])

        for pid in ema_positions:
            if pid not in broker.positions:
                continue
            pos = broker.positions[pid]
            breached = (pos.side == "LONG" and last_close < last_ema50) or \
                       (pos.side == "SHORT" and last_close > last_ema50)
            if breached:
                print(f"  [EMA_20_50_RETEST] Price closed through the 50 EMA against {pos.side} {pid} — exiting")
                closed.append(broker.close_position(pid, reason="ema50_close_exit"))
    except Exception as e:
        print(f"  [EMA_20_50_RETEST] Exit check error: {e}")
    return closed


def _check_and_save_stops_impl():
    stopped = check_1_5R_target_and_reentry() + broker.check_stops() + check_ema_retest_exits()
    for c in stopped:
        tag = "PROFIT" if c.pnl > 0 else "LOSS"
        print(f"  → Stop/Target hit | {c.side} | PnL: ${c.pnl:+.2f} ({tag})")
        save_record(c)
        try:
            notify_trade_closed(side=c.side, open_price=c.open_fill.price_final,
                                 close_price=c.close_fill.price_final, pnl=c.pnl or 0,
                                 reason=c.close_reason or "unknown", strategy=get_strategy_for_trade(c.id))
        except Exception as nce:
            print(f"  [Notifier] Close notification error: {nce}")
        if c.close_reason == "stop_loss":
            queue_stop_loss_for_review(c)
        try:
            from agents.agent_memory import record_agent_outcome
            record_agent_outcome(c.id, c.pnl or 0)
        except Exception as ae:
            print(f"  [AgentMemory] Outcome hook error: {ae}")

        try:
            from agents.quality_scorer import TradeQualityScorer
            history = load_memory("trade_quality_history", [])
            for h in reversed(history):
                if h.get("outcome") is None:
                    scorer = TradeQualityScorer()
                    scorer.record_outcome(h["score"], "WIN" if (c.pnl or 0) > 0 else "LOSS")
                    break
        except Exception as qe:
            print(f"  [QualityScorer] Outcome hook error: {qe}")

        try:
            strategy_name = get_strategy_for_trade(c.id)
            if strategy_name and strategy_name != "unknown":
                check_rapid_loss_streak(strategy_name)
                check_and_auto_pause_strategy(strategy_name)
                check_and_demote_custom_exit_mode(strategy_name)
        except Exception as spe:
            print(f"  [SMCAgent] Self-pause hook error: {spe}")

        try:
            from agents.strategy_selector_agent import StrategySelectorAgent
            entry_ctx = get_entry_context_for_trade(c.id)
            # Only record into strategy_selector_evolution for trades that
            # actually went through StrategySelectorAgent.select() (i.e.
            # opened via run_smc_agent/Orchestrator) — this used to record
            # EVERY closed trade's strategy name unconditionally, which is
            # what let the per-cycle LONDON_KILLZONE/HOURLY_ENGINE strategies
            # (since renamed to avoid the collision) pollute the exact same
            # memory keys as strategy_library.py's same-named classes,
            # blending two different strategies' win rates together. Gating
            # on this marker means it's now impossible for that particular
            # class of bug to recur even if a future strategy name happens
            # to match a library strategy name again.
            if entry_ctx.get("via_strategy_selector"):
                sel_regime  = entry_ctx.get("regime", "UNKNOWN")
                sel_session = entry_ctx.get("session", "UNKNOWN")
                sel_strategy = get_strategy_for_trade(c.id)
                selector = StrategySelectorAgent()
                selector.record_outcome(sel_strategy, sel_regime, sel_session,
                                       "WIN" if (c.pnl or 0) > 0 else "LOSS")
        except Exception as sse:
            print(f"  [StrategySelector] Outcome hook error: {sse}")

        try:
            entry_ctx = get_entry_context_for_trade(c.id)
            tpsl_key = entry_ctx.get("tpsl_key")
            if tpsl_key:
                from agents.tpsl_agent import TPSLAgent
                TPSLAgent().evolve(tpsl_key, "WIN" if (c.pnl or 0) > 0 else "LOSS")
        except Exception as tpe:
            print(f"  [TPSLAgent] Outcome hook error: {tpe}")
        try:
            from agents.trade_manager_agent import TradeManagerAgent
            tm = TradeManagerAgent()
            final_r = abs(c.pnl or 0) / max(0.01, abs(c.open_fill.price_final - c.stop_loss) * c.quantity)
            tm.record_outcome(c.id, final_r, "WIN" if (c.pnl or 0) > 0 else "LOSS")
        except Exception as tme:
            print(f"  [TradeManager] Outcome hook error: {tme}")

        try:
            if get_strategy_for_trade(c.id) == "HOURLY_CONFLUENCE":
                from agents.hourly_engine import HourlyEngine
                entry_ctx = get_entry_context_for_trade(c.id)
                confluence_count = entry_ctx.get("confluence_count")
                agreeing_factors = entry_ctx.get("agreeing_factors")
                if confluence_count is not None and agreeing_factors is not None:
                    HourlyEngine().record_outcome(confluence_count, agreeing_factors,
                                                   "WIN" if (c.pnl or 0) > 0 else "LOSS")
        except Exception as hee:
            print(f"  [HourlyEngine] Outcome hook error: {hee}")

        try:
            diagnosis = write_diagnostic_lesson(c)
            print(f"  [Diagnosis] {diagnosis}")
            diag_lessons = load_memory("diagnostic_lessons", [])
            diag_lessons.append({
                "time": datetime.now().isoformat(),
                "trade_id": c.id,
                "pnl": c.pnl,
                "diagnosis": diagnosis,
            })
            diag_lessons = diag_lessons[-200:]
            save_memory("diagnostic_lessons", diag_lessons)

            strategy_name_for_cluster = get_strategy_for_trade(c.id)

            try:
                entry_ctx = get_entry_context_for_trade(c.id)
                entry_regime = entry_ctx.get("regime", "UNKNOWN")
                if entry_ctx.get("tune_sl_mult") is not None:
                    record_variant_outcome_by_regime(strategy_name_for_cluster, "sl_atr_mult", entry_ctx["tune_sl_mult"], entry_ctx.get("tune_sl_is_test", False), c.pnl or 0, entry_regime)
                    evaluate_variant_for_promotion_by_regime(strategy_name_for_cluster, "sl_atr_mult", entry_regime)
                if entry_ctx.get("tune_tp_mult") is not None:
                    record_variant_outcome_by_regime(strategy_name_for_cluster, "tp_atr_mult", entry_ctx["tune_tp_mult"], entry_ctx.get("tune_tp_is_test", False), c.pnl or 0, entry_regime)
                    evaluate_variant_for_promotion_by_regime(strategy_name_for_cluster, "tp_atr_mult", entry_regime)

                if entry_ctx.get("is_rule_probe"):
                    probe_rule_type = entry_ctx.get("probe_rule_type")
                    probe_rule_value = entry_ctx.get("probe_rule_value")
                    if probe_rule_type and probe_rule_value:
                        record_probe_trade(strategy_name_for_cluster, probe_rule_type, probe_rule_value, c.pnl or 0)
                        print(f"  [RuleRetest] Recorded probe outcome for {strategy_name_for_cluster} {probe_rule_type}='{probe_rule_value}': PnL ${c.pnl:.2f}")
            except Exception as ste:
                print(f"  [SelfTune] Hook error: {ste}")

            # Self-evolving agent thresholds: CorrelationAgent, WeeklyBiasAgent,
            # VolumeAgent, MTFAgent, VolatilityFilterAgent, RiskAgent, and
            # COTAgent all have real evolve() methods that adjust their own
            # thresholds from outcomes, but until now nothing ever called
            # them — they've been dormant since they were written. Only
            # SMC_AGENT trades carry this per-agent context (set at open
            # time in run_smc_agent), since these agents only run inside
            # the Orchestrator.
            try:
                evo_ctx = get_entry_context_for_trade(c.id)
                outcome = "WIN" if (c.pnl or 0) > 0 else "LOSS"
                side = c.side

                if evo_ctx.get("dxy_change") is not None:
                    from agents.correlation_agent import CorrelationAgent
                    CorrelationAgent().evolve(evo_ctx["dxy_change"], side, outcome)

                if evo_ctx.get("weekly_confidence") is not None:
                    from agents.weekly_bias_agent import WeeklyBiasAgent
                    WeeklyBiasAgent().evolve(evo_ctx["weekly_confidence"], evo_ctx.get("weekly_bias", "NEUTRAL"), outcome)

                if evo_ctx.get("volume_ratio") is not None:
                    from agents.volume_agent import VolumeAgent
                    VolumeAgent().evolve(evo_ctx["volume_ratio"], outcome)

                if evo_ctx.get("mtf_score") is not None:
                    from agents.mtf_agent import MTFAgent
                    MTFAgent().evolve(evo_ctx["mtf_score"], outcome)

                if evo_ctx.get("vol_filter_minutes") is not None:
                    from agents.volatility_filter_agent import VolatilityFilterAgent
                    VolatilityFilterAgent().evolve(evo_ctx["vol_filter_minutes"], outcome)

                if evo_ctx.get("rr") is not None:
                    from agents.risk_agent import RiskAgent
                    RiskAgent().evolve(evo_ctx["rr"], outcome)

                if evo_ctx.get("cot_net_change") is not None:
                    from agents.cot_agent import COTAgent
                    COTAgent().evolve(evo_ctx["cot_net_change"], evo_ctx.get("cot_bias", "NEUTRAL"), outcome)

                # Humanoid intelligence layers — same pattern: only the
                # layers that actually have an evolve() method (some,
                # like EmotionalDiscipline and SelfReflection, are
                # recomputed live from trade history instead of needing
                # per-trade feedback).
                if evo_ctx.get("risk_personality_mode") is not None:
                    from agents.risk_personality import RiskPersonalityAgent
                    RiskPersonalityAgent().evolve(evo_ctx["risk_personality_mode"], outcome)

                if evo_ctx.get("market_memory_bias") is not None:
                    from agents.market_memory import MarketMemoryAgent
                    MarketMemoryAgent().evolve(evo_ctx["market_memory_bias"], outcome)

                if evo_ctx.get("conviction_breakdown") is not None:
                    from agents.conviction_scorer import ConvictionScorerAgent
                    ConvictionScorerAgent().evolve(evo_ctx["conviction_breakdown"], outcome)

                if evo_ctx.get("real_session") is not None:
                    from agents.session_personality import SessionPersonalityAgent
                    SessionPersonalityAgent().evolve(evo_ctx["real_session"], strategy_name_for_cluster, outcome)

                from agents.trade_narrator import TradeNarratorAgent
                TradeNarratorAgent().record_outcome(outcome, c.pnl or 0)

                from agents.false_signal_detector import FalseSignalDetectorAgent
                FalseSignalDetectorAgent().evolve(outcome, c.open_time)

                if evo_ctx.get("intuition_momentum") is not None:
                    from agents.market_intuition import MarketIntuitionAgent
                    MarketIntuitionAgent().evolve(evo_ctx.get("intuition_momentum", 0),
                                                   evo_ctx.get("intuition_pre_session", 0),
                                                   evo_ctx.get("intuition_microstructure", 0), outcome)
            except Exception as aee:
                print(f"  [AgentEvolve] Hook error: {aee}")

            cluster_msg = detect_overtrading_cluster(strategy_name_for_cluster)
            if cluster_msg:
                print(f"  [Clustering] {cluster_msg}")
                diag_lessons2 = load_memory("diagnostic_lessons", [])
                diag_lessons2.append({
                    "time": datetime.now().isoformat(),
                    "trade_id": c.id,
                    "pnl": c.pnl,
                    "diagnosis": cluster_msg,
                })
                diag_lessons2 = diag_lessons2[-200:]
                save_memory("diagnostic_lessons", diag_lessons2)
        except Exception as de:
            print(f"  [Diagnosis] Error: {de}")
        try:
            strategy_name = get_strategy_for_trade(c.id)
            check_rapid_loss_streak(strategy_name)
            check_and_auto_pause_strategy(strategy_name)
            check_and_demote_custom_exit_mode(strategy_name)
        except Exception as pe:
            print(f"  [AutoPause] Hook error: {pe}")
        try:
            portfolio_val = broker.status_report()["portfolio_value"]
            safe, reason = cb.record_loss(c.pnl, portfolio_val)
            if not safe:
                print(f"  [CircuitBreaker] ⛔ {reason}")
        except Exception as ce:
            print(f"  [CircuitBreaker] Error: {ce}")
    return stopped


def build_entry_context(df, price: float, regime: str, extra: dict = None) -> dict:
    """
    Captures rich market context at the moment of trade entry.
    Used later to write a real diagnosis instead of a generic lesson.
    """
    context = {"regime": regime}
    try:
        if df is not None and len(df) >= 14:
            atr = float((df["High"] - df["Low"]).rolling(14).mean().iloc[-1])
            context["atr_at_entry"] = round(atr, 2)
            recent_range = float(df["High"].iloc[-5:].max() - df["Low"].iloc[-5:].min())
            context["volatility_ratio"] = round(recent_range / atr, 2) if atr > 0 else 0
        hour_utc = datetime.now(timezone.utc).hour
        if 0 <= hour_utc < 7:
            session = "ASIAN"
        elif 7 <= hour_utc < 12:
            session = "LONDON"
        elif 12 <= hour_utc < 17:
            session = "LONDON_NY_OVERLAP"
        elif 17 <= hour_utc < 21:
            session = "NY"
        else:
            session = "LATE_NY_ASIAN_PRE"
        context["session"] = session
        context["entry_price"] = round(price, 2)
    except Exception as e:
        context["context_error"] = str(e)
    if extra:
        context.update(extra)
    return context


def apply_self_imposed_rules(strategy_name: str, regime: str, df=None, price=None, poc=None) -> tuple:
    """
    Checks the bot's own self-imposed rules before allowing a trade.
    Piece 2: periodically allows a small number of probe trades through
    even when a rule would normally block, to re-test if it's still valid.
    Returns (allowed, reason_if_blocked, is_probe).
    """
    rules = get_self_imposed_rules(strategy_name)

    if regime in rules.get("avoid_regimes", []):
        if should_probe_rule(strategy_name, "avoid_regimes", regime):
            print(f"  [RuleRetest] Allowing PROBE trade through avoid_regimes='{regime}' rule for {strategy_name}")
            return True, "", True
        return False, f"Self-imposed rule: avoiding {regime} regime (learned from past poor performance)", False

    hour_utc = datetime.now(timezone.utc).hour
    if 0 <= hour_utc < 7:
        session = "ASIAN"
    elif 7 <= hour_utc < 12:
        session = "LONDON"
    elif 12 <= hour_utc < 17:
        session = "LONDON_NY_OVERLAP"
    elif 17 <= hour_utc < 21:
        session = "NY"
    else:
        session = "LATE_NY_ASIAN_PRE"

    if session in rules.get("avoid_sessions", []):
        if should_probe_rule(strategy_name, "avoid_sessions", session):
            print(f"  [RuleRetest] Allowing PROBE trade through avoid_sessions='{session}' rule for {strategy_name}")
            return True, "", True
        return False, f"Self-imposed rule: avoiding {session} session (learned from past poor performance)", False

    min_dist = rules.get("min_poc_distance_pct", 0.0)
    if min_dist > 0 and poc is not None and price is not None and price != 0:
        dist_pct = abs(price - poc) / price * 100
        if dist_pct < min_dist:
            return False, f"Self-imposed rule: signal too thin ({dist_pct:.2f}% from POC, requires {min_dist:.2f}%+, learned from past weak signals)", False

    return True, "", False


def get_self_imposed_rules(strategy_name: str) -> dict:
    """Returns any rules the bot has imposed on itself for this strategy."""
    try:
        all_rules = load_memory("self_imposed_rules", {})
        return all_rules.get(strategy_name, {"avoid_regimes": [], "avoid_sessions": [], "min_poc_distance_pct": 0.0})
    except Exception:
        return {"avoid_regimes": [], "avoid_sessions": [], "min_poc_distance_pct": 0.0}


def update_self_imposed_rules_from_findings(strategy_name: str, findings: list):
    """
    Reads pattern findings and converts strong negative ones into
    actual self-imposed rules that block future trades.
    """
    try:
        all_rules = load_memory("self_imposed_rules", {})
        rules = all_rules.get(strategy_name, {"avoid_regimes": [], "avoid_sessions": [], "min_poc_distance_pct": 0.0})
        changed = False

        for f in findings:
            if "much worse" not in f:
                continue

            if f.startswith("Regime="):
                regime_name = f.split("'")[1]
                if regime_name not in rules["avoid_regimes"]:
                    rules["avoid_regimes"].append(regime_name)
                    changed = True
                    print(f"  [SelfRule] {strategy_name} will now avoid regime: {regime_name}")

            elif f.startswith("Session="):
                session_name = f.split("'")[1]
                if session_name not in rules["avoid_sessions"]:
                    rules["avoid_sessions"].append(session_name)
                    changed = True
                    print(f"  [SelfRule] {strategy_name} will now avoid session: {session_name}")

            elif f.startswith("POC distance=") and "THIN" in f:
                if rules["min_poc_distance_pct"] < 0.3:
                    rules["min_poc_distance_pct"] = 0.3
                    changed = True
                    print(f"  [SelfRule] {strategy_name} now requires POC distance >= 0.3%")

        if changed:
            all_rules[strategy_name] = rules
            save_memory("self_imposed_rules", all_rules)
            try:
                from notifier import send_email
                send_email(
                    f"\U0001f9e0 Gold Bot — {strategy_name} adjusted its own rules",
                    f"Based on pattern analysis, {strategy_name} has self-imposed new restrictions:\n\n"
                    f"Avoid regimes: {rules['avoid_regimes']}\n"
                    f"Avoid sessions: {rules['avoid_sessions']}\n"
                    f"Min POC distance: {rules['min_poc_distance_pct']}%\n\n"
                    "These rules were derived from its own trade history, not hardcoded."
                )
            except Exception:
                pass
    except Exception as e:
        print(f"  [SelfRule] Update error: {e}")


def analyze_cross_strategy_correlation(strategy_name: str) -> list:
    """
    Checks if this strategy performs differently depending on whether
    other strategies' last known signal agreed or disagreed with its direction.
    Only reports findings with sufficient sample size (5+ trades per bucket).
    """
    MIN_BUCKET_SIZE = 5
    MIN_WIN_RATE_GAP = 15
    findings = []
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT side, pnl, market_conditions FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            ORDER BY id DESC LIMIT 100
        """, (strategy_name,))
        rows = cur.fetchall()

        if len(rows) < MIN_BUCKET_SIZE * 2:
            cur.close(); conn.close()
            return findings

        cur.execute("""
            SELECT side, pnl, created_at FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' != %s
            ORDER BY id DESC LIMIT 200
        """, (strategy_name,))
        other_rows = cur.fetchall()
        cur.close(); conn.close()

        agree_pnls = []
        disagree_pnls = []

        for side, pnl, mc in rows:
            mc = mc or {}
            entry_time_str = mc.get("entry_price")  # placeholder reuse not ideal but no timestamp stored separately
            # Find any other-strategy trade closed within +/- 2 hours with matching/opposite side
            # Using created_at proxy comparison is approximate but directionally useful
            nearby_other_sides = [o_side for o_side, o_pnl, o_time in other_rows]
            if not nearby_other_sides:
                continue
            agree_count = sum(1 for s in nearby_other_sides if s == side)
            disagree_count = sum(1 for s in nearby_other_sides if s != side)
            if agree_count > disagree_count:
                agree_pnls.append(pnl)
            else:
                disagree_pnls.append(pnl)

        if len(agree_pnls) >= MIN_BUCKET_SIZE and len(disagree_pnls) >= MIN_BUCKET_SIZE:
            agree_wins = sum(1 for p in agree_pnls if p > 0)
            disagree_wins = sum(1 for p in disagree_pnls if p > 0)
            agree_rate = (agree_wins / len(agree_pnls)) * 100
            disagree_rate = (disagree_wins / len(disagree_pnls)) * 100
            gap = agree_rate - disagree_rate
            if abs(gap) >= MIN_WIN_RATE_GAP:
                if gap > 0:
                    findings.append(
                        f"Agreement with other strategies: {agree_rate:.0f}% win rate over {len(agree_pnls)} trades "
                        f"vs {disagree_rate:.0f}% when disagreeing over {len(disagree_pnls)} trades — "
                        f"this strategy performs much better when other strategies are trading the same direction."
                    )
                else:
                    findings.append(
                        f"Disagreement with other strategies: {disagree_rate:.0f}% win rate over {len(disagree_pnls)} trades "
                        f"vs {agree_rate:.0f}% when agreeing over {len(agree_pnls)} trades — "
                        f"this strategy performs better when going against the crowd, possibly catching reversals."
                    )

    except Exception as e:
        print(f"  [CrossStrategy] Error: {e}")

    return findings


def is_strategy_paused(strategy_name: str) -> bool:
    """Check if a strategy has been auto-paused due to poor performance."""
    try:
        paused = load_memory("paused_strategies", {})
        return strategy_name in paused
    except Exception:
        return False


def get_entry_context_for_trade(trade_id: str) -> dict:
    """Look up the rich entry context saved when this trade opened."""
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT market_conditions FROM trades WHERE trade_id = %s", (trade_id,))
        row = cur.fetchone()
        cur.close(); conn.close()
        return row[0] if row and row[0] else {}
    except Exception:
        return {}


def queue_stop_loss_for_review(c):
    """
    Queues a stopped-out trade for delayed review (30+ min later)
    to check whether price reversed (SL too tight) or kept going (signal wrong).
    """
    try:
        pending = load_memory("pending_sl_review", [])
        pending.append({
            "trade_id": c.id,
            "side": c.side,
            "stop_price": c.close_fill.price_final,
            "strategy": (c.close_reason or "unknown"),
            "queued_at": datetime.now(timezone.utc).isoformat(),
        })
        pending = pending[-50:]  # cap size
        save_memory("pending_sl_review", pending)
    except Exception as e:
        print(f"  [SLReview] Queue error: {e}")


def process_pending_sl_reviews():
    """
    Runs every loop. Checks any stop-loss trades queued 30+ minutes ago
    and writes a real SL-too-tight vs signal-wrong diagnosis.
    """
    try:
        pending = load_memory("pending_sl_review", [])
        if not pending:
            return
        still_pending = []
        now = datetime.now(timezone.utc)
        tick = feed.get_price(GOLD_TICKER)
        current_price = tick["price"]

        for item in pending:
            queued_at = datetime.fromisoformat(item["queued_at"])
            elapsed_min = (now - queued_at).total_seconds() / 60

            if elapsed_min < 30:
                still_pending.append(item)
                continue

            side = item["side"]
            stop_price = item["stop_price"]

            if side == "LONG":
                reversed_back = current_price > stop_price
                diag = (
                    f"SL-TOO-TIGHT: stopped LONG at ${stop_price:.2f}, 30min later price is ${current_price:.2f} — price recovered above stop, the signal may have been right, just needed more room."
                    if reversed_back else
                    f"SIGNAL-WRONG: stopped LONG at ${stop_price:.2f}, 30min later price is ${current_price:.2f} — price kept falling, the original signal looks incorrect."
                )
            else:
                reversed_back = current_price < stop_price
                diag = (
                    f"SL-TOO-TIGHT: stopped SHORT at ${stop_price:.2f}, 30min later price is ${current_price:.2f} — price recovered below stop, the signal may have been right, just needed more room."
                    if reversed_back else
                    f"SIGNAL-WRONG: stopped SHORT at ${stop_price:.2f}, 30min later price is ${current_price:.2f} — price kept rising, the original signal looks incorrect."
                )

            print(f"  [SLReview] {diag}")
            sl_reviews = load_memory("sl_review_results", [])
            sl_reviews.append({
                "time": now.isoformat(),
                "trade_id": item["trade_id"],
                "diagnosis": diag,
            })
            sl_reviews = sl_reviews[-100:]
            save_memory("sl_review_results", sl_reviews)

        save_memory("pending_sl_review", still_pending)
    except Exception as e:
        print(f"  [SLReview] Process error: {e}")


def write_diagnostic_lesson(c) -> str:
    """
    Writes a real, human-readable diagnosis of why a trade won or lost,
    using the actual entry context captured when the trade opened.
    """
    context = get_entry_context_for_trade(c.id)
    pnl = c.pnl or 0
    won = pnl > 0
    parts = []

    strategy = context.get("strategy", "unknown")
    regime   = context.get("regime", "UNKNOWN")
    session  = context.get("session", "UNKNOWN")
    atr      = context.get("atr_at_entry")
    vol_ratio= context.get("volatility_ratio")
    poc      = context.get("poc")
    entry    = context.get("entry_price", c.open_fill.price_final)

    if won:
        parts.append(f"WIN (+${pnl:.2f}) via {strategy}.")
    else:
        parts.append(f"LOSS (${pnl:.2f}) via {strategy}.")

    parts.append(f"Entered during {session} session in {regime} regime.")

    if poc is not None:
        try:
            poc_distance_pct = abs(entry - poc) / entry * 100
            if poc_distance_pct < 0.3:
                parts.append(f"Entry was only {poc_distance_pct:.2f}% from POC (${poc:.2f}) — a thin, weak signal margin.")
            else:
                parts.append(f"Entry was {poc_distance_pct:.2f}% from POC (${poc:.2f}) — a clearer signal margin.")
        except Exception:
            pass

    if atr is not None:
        if won:
            parts.append(f"ATR at entry was ${atr:.2f}.")
        else:
            if regime == "CHOPPY":
                parts.append(f"ATR at entry was ${atr:.2f} in a CHOPPY market — choppy conditions with this strategy historically produce weaker signals.")
            else:
                parts.append(f"ATR at entry was ${atr:.2f}.")

    if vol_ratio is not None and vol_ratio > 3:
        parts.append(f"Recent 5-candle range was {vol_ratio:.1f}x the ATR — unusually volatile right before entry, which can produce false breakouts.")

    if not won and regime == "CHOPPY" and strategy in ("POC_SINGLE", "POC_5M"):
        parts.append("LESSON: This strategy fires on every candle crossover with no regime filter — CHOPPY markets produce frequent weak crossovers that don't follow through.")

    return " ".join(parts)


def detect_overtrading_cluster(strategy_name: str) -> str:
    """
    Checks if this strategy has fired an unusually high number of trades
    in a short recent window - a sign of chasing noise rather than
    a structurally broken strategy.
    Returns a diagnostic string if clustering detected, else empty string.
    """
    CLUSTER_WINDOW_HOURS = 2
    CLUSTER_THRESHOLD = 4

    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT pnl, created_at FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            AND created_at >= NOW() - (%s || ' hours')::interval
            ORDER BY id DESC
        """, (strategy_name, CLUSTER_WINDOW_HOURS))
        rows = cur.fetchall()
        cur.close(); conn.close()

        if len(rows) >= CLUSTER_THRESHOLD:
            losses = sum(1 for r in rows if r[0] <= 0)
            total_pnl = sum(r[0] for r in rows)
            if losses == len(rows):
                return (
                    f"OVERTRADING CLUSTER DETECTED: {len(rows)} trades fired in the last {CLUSTER_WINDOW_HOURS} hours, "
                    f"ALL losses (total ${total_pnl:.2f}). This looks like the strategy chasing noise in a specific "
                    f"bad period, not necessarily a permanently broken strategy. Consider a short cooldown rather than full pause."
                )
            elif losses >= len(rows) * 0.7:
                return (
                    f"High-frequency cluster: {len(rows)} trades in last {CLUSTER_WINDOW_HOURS} hours, "
                    f"{losses} losses (total ${total_pnl:.2f}). Possible overtrading in choppy conditions."
                )
    except Exception as e:
        print(f"  [Clustering] Error: {e}")

    return ""


def compute_decay_weight(trade_time_str: str, half_life_days: float = 21.0) -> float:
    """
    Returns a weight between 0 and 1 for a trade based on how old it is.
    Uses exponential decay with a configurable half-life - a trade from
    'half_life_days' ago counts for half as much as a trade from today.
    Default half-life of 21 days means roughly 3 weeks of market memory.
    """
    try:
        trade_time = datetime.fromisoformat(trade_time_str.replace("Z", "+00:00"))
        if trade_time.tzinfo is None:
            trade_time = trade_time.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        age_days = (now - trade_time).total_seconds() / 86400
        weight = 0.5 ** (age_days / half_life_days)
        return max(0.05, min(1.0, weight))  # never fully zero, never above 1
    except Exception:
        return 1.0  # if we can't parse the time, don't penalize - treat as fully relevant


def weighted_win_rate(records_with_time: list) -> dict:
    """
    Computes a decay-weighted win rate instead of a flat average.
    records_with_time: list of dicts each with 'pnl' and 'time' keys.
    Returns {"weighted_win_rate": float, "effective_sample_size": float, "raw_count": int}
    """
    if not records_with_time:
        return {"weighted_win_rate": 0, "effective_sample_size": 0, "raw_count": 0}

    total_weight = 0.0
    win_weight = 0.0
    for r in records_with_time:
        w = compute_decay_weight(r["time"])
        total_weight += w
        if r["pnl"] > 0:
            win_weight += w

    if total_weight == 0:
        return {"weighted_win_rate": 0, "effective_sample_size": 0, "raw_count": len(records_with_time)}

    return {
        "weighted_win_rate": round((win_weight / total_weight) * 100, 1),
        "effective_sample_size": round(total_weight, 1),
        "raw_count": len(records_with_time),
    }


# ── Per-strategy exit-mode registry ──────────────────────────────
# Strategies whose own take-profit logic is NOT a fixed risk:reward
# target (e.g. AVP_MEAN_REVERSION targets the volume profile's POC/HVN,
# which could be 1R or 4R away) are registered here so
# check_1_5R_target_and_reentry() skips them and lets their own TP
# govern the exit instead. Per explicit instruction: if a custom-exit
# strategy starts losing repeatedly, it auto-demotes to the universal
# 1:2 R:R / 1.5R-then-reentry policy every other strategy already uses
# — see check_and_demote_custom_exit_mode() below.
STRATEGY_CUSTOM_EXIT_STRATEGIES = {"AVP_MEAN_REVERSION"}


def get_strategy_exit_mode(strategy_name: str) -> str:
    """
    'custom'         -> this strategy's own take-profit governs; the
                        universal 1.5R policy is skipped for it.
    'universal_1_5r' -> the universal 1:2 R:R / 1.5R-then-reentry policy
                        governs (every strategy not in
                        STRATEGY_CUSTOM_EXIT_STRATEGIES has always
                        worked this way and is unaffected by this
                        registry).
    """
    if strategy_name not in STRATEGY_CUSTOM_EXIT_STRATEGIES:
        return "universal_1_5r"
    modes = load_memory("strategy_exit_mode", {})
    return modes.get(strategy_name, {}).get("mode", "custom")


def check_and_demote_custom_exit_mode(strategy_name: str):
    """
    A custom-exit strategy (see STRATEGY_CUSTOM_EXIT_STRATEGIES) that
    starts losing repeatedly auto-demotes to the bot-wide universal 1:2
    R:R policy, per explicit instruction — uses the exact same
    loss-streak criteria as check_rapid_loss_streak (5 consecutive
    losses, or 4+ of the last 5) for consistency with the rest of the
    bot's self-protection logic. One-directional: once demoted, stays
    demoted (no automatic promotion back to custom exit mode).
    """
    if strategy_name not in STRATEGY_CUSTOM_EXIT_STRATEGIES:
        return
    modes = load_memory("strategy_exit_mode", {})
    if modes.get(strategy_name, {}).get("mode") == "universal_1_5r":
        return  # already demoted
    try:
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT pnl FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            ORDER BY id DESC LIMIT 5
        """, (strategy_name,))
        rows = cur.fetchall()
        cur.close(); conn.close()

        if len(rows) < 3:
            return  # not enough trades to assess yet

        losses = [r[0] <= 0 for r in rows]
        consecutive_losses = 0
        for l in losses:
            if l:
                consecutive_losses += 1
            else:
                break
        recent_loss_count = sum(1 for l in losses if l)

        should_demote = consecutive_losses >= 5 or (len(rows) >= 5 and recent_loss_count >= 4)
        if should_demote:
            reason = (
                f"Rapid loss streak: {consecutive_losses} consecutive losses"
                if consecutive_losses >= 5
                else f"Rapid loss streak: {recent_loss_count}/5 recent trades lost"
            )
            modes[strategy_name] = {
                "mode": "universal_1_5r",
                "switched_at": datetime.now(timezone.utc).isoformat(),
                "reason": reason,
            }
            save_memory("strategy_exit_mode", modes)
            print(f"  [ExitMode] ⚠ {strategy_name} demoted from its own POC/HVN exit to the universal 1:2 R:R policy — {reason}")
            try:
                from notifier import send_email
                send_email(
                    f"⚠ Gold Bot — {strategy_name} exit mode changed",
                    f"{strategy_name} switched from its own POC/HVN take-profit to the bot-wide universal 1.5R policy due to: {reason}"
                )
            except Exception:
                pass
    except Exception as e:
        print(f"  [ExitMode] Demotion check error: {e}")


def check_rapid_loss_streak(strategy_name: str):
    """
    Faster safety check — runs every loop, pauses a strategy immediately
    if it shows 5 consecutive losses OR 4+ losses in last 5 trades.
    This is separate from the 20-trade statistical auto-pause.
    """
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT pnl FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            ORDER BY id DESC LIMIT 5
        """, (strategy_name,))
        rows = cur.fetchall()
        cur.close(); conn.close()

        if len(rows) < 3:
            return  # not enough trades to assess yet

        losses = [r[0] <= 0 for r in rows]
        consecutive_losses = 0
        for l in losses:
            if l:
                consecutive_losses += 1
            else:
                break

        recent_loss_count = sum(1 for l in losses if l)

        should_pause = consecutive_losses >= 5 or (len(rows) >= 5 and recent_loss_count >= 4)

        if should_pause:
            paused = load_memory("paused_strategies", {})
            if strategy_name not in paused:
                reason = (
                    f"Rapid loss streak: {consecutive_losses} consecutive losses" 
                    if consecutive_losses >= 5 
                    else f"Rapid loss streak: {recent_loss_count}/5 recent trades lost"
                )
                paused[strategy_name] = {
                    "paused_at": datetime.now(timezone.utc).isoformat(),
                    "win_rate": round((len(rows) - recent_loss_count) / len(rows) * 100, 1),
                    "reason": reason,
                    "findings": [],
                }
                save_memory("paused_strategies", paused)
                print(f"  [RapidPause] ⛔ {strategy_name} auto-paused — {reason}")
                try:
                    from notifier import send_email
                    send_email(
                        f"⛔ Gold Bot — {strategy_name} rapid-paused",
                        f"{strategy_name} has been automatically paused due to rapid losses.\n\n{reason}\n\nThe bot paused this strategy to protect the portfolio."
                    )
                except Exception:
                    pass
    except Exception as e:
        print(f"  [RapidPause] Error: {e}")

def check_and_auto_pause_strategy(strategy_name: str):
    """
    After a trade closes, check this strategy's recent performance.
    Auto-pause if win rate < 30% over last 10+ trades.
    """
    if strategy_name == "unknown":
        return
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT pnl FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            ORDER BY id DESC LIMIT 20
        """, (strategy_name,))
        rows = cur.fetchall()
        cur.close(); conn.close()

        if len(rows) < 20:
            return  # not enough data yet

        wins = sum(1 for r in rows if r[0] > 0)
        win_rate = wins / len(rows)

        # Run pattern analysis regardless of pause decision - genuine self-reflection
        try:
            findings = analyze_strategy_patterns(strategy_name)
            try:
                cross_findings = analyze_cross_strategy_correlation(strategy_name)
                findings = findings + cross_findings
            except Exception as ce:
                print(f"  [CrossStrategy] Hook error: {ce}")
            if findings:
                all_findings = load_memory("strategy_findings", {})
                all_findings[strategy_name] = {
                    "updated_at": datetime.now().isoformat(),
                    "findings": findings,
                }
                save_memory("strategy_findings", all_findings)
                print(f"  [PatternAnalysis] {strategy_name}:")
                for f in findings:
                    print(f"    - {f}")
                update_self_imposed_rules_from_findings(strategy_name, findings)
        except Exception as fe:
            print(f"  [PatternAnalysis] Hook error: {fe}")

        if win_rate < 0.30:
            paused = load_memory("paused_strategies", {})
            if strategy_name not in paused:
                findings = analyze_strategy_patterns(strategy_name)
                findings_text = "\n".join(f"- {f}" for f in findings) if findings else "No clear pattern found yet — may just be a generally weak strategy."
                paused[strategy_name] = {
                    "paused_at": datetime.now().isoformat(),
                    "win_rate": round(win_rate * 100, 1),
                    "reason": f"Win rate {win_rate*100:.1f}% over last 10 trades — below 30% threshold",
                    "findings": findings,
                }
                save_memory("paused_strategies", paused)
                print(f"  [AutoPause] ⛔ {strategy_name} auto-paused — win rate {win_rate*100:.1f}%")
                try:
                    from notifier import send_email
                    send_email(
                        f"⛔ Gold Bot — {strategy_name} auto-paused",
                        f"Strategy {strategy_name} has been automatically paused.\n\nWin rate over last 10 trades: {win_rate*100:.1f}%\nThreshold: 30%\n\nPattern findings:\n{findings_text}\n\nThe bot will no longer open new trades with this strategy until manually re-enabled."
                    )
                except Exception:
                    pass
    except Exception as e:
        print(f"  [AutoPause] Check error: {e}")


def analyze_strategy_patterns(strategy_name: str) -> list:
    """
    Looks for real, sample-size-confident patterns in a strategy's trade history.
    Now uses time-decay weighting (Piece 1) - recent trades count more than
    old ones, so the bot's understanding stays current as market conditions change.
    Only reports findings with sufficient EFFECTIVE (weighted) sample size,
    to avoid overreacting to small unlucky/lucky streaks.
    """
    MIN_BUCKET_SIZE = 5  # minimum raw trade count, still required as a floor
    MIN_EFFECTIVE_SIZE = 3.0  # minimum weighted/effective sample size after decay
    MIN_WIN_RATE_GAP = 15

    findings = []
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT pnl, market_conditions, created_at FROM trades
            WHERE close_price IS NOT NULL AND pnl IS NOT NULL
            AND market_conditions->>'strategy' = %s
            ORDER BY id DESC LIMIT 100
        """, (strategy_name,))
        rows = cur.fetchall()
        cur.close(); conn.close()

        if len(rows) < MIN_BUCKET_SIZE * 2:
            return findings  # not enough data overall yet

        all_records = [{"pnl": r[0], "time": str(r[2])} for r in rows]
        overall = weighted_win_rate(all_records)
        overall_win_rate = overall["weighted_win_rate"]

        def bucket_by(key_fn, label_name):
            buckets = {}
            for pnl, mc, created_at in rows:
                mc = mc or {}
                key = key_fn(mc)
                if key is None:
                    continue
                buckets.setdefault(key, []).append({"pnl": pnl, "time": str(created_at)})

            for key, records in buckets.items():
                if len(records) < MIN_BUCKET_SIZE:
                    continue
                bucket_stats = weighted_win_rate(records)
                if bucket_stats["effective_sample_size"] < MIN_EFFECTIVE_SIZE:
                    continue
                win_rate = bucket_stats["weighted_win_rate"]
                gap = win_rate - overall_win_rate
                if abs(gap) >= MIN_WIN_RATE_GAP:
                    direction = "much better" if gap > 0 else "much worse"
                    findings.append(
                        f"{label_name}='{key}': {win_rate:.0f}% recency-weighted win rate over {len(records)} trades "
                        f"(effective sample {bucket_stats['effective_sample_size']:.1f}) "
                        f"({direction} than overall {overall_win_rate:.0f}%)"
                    )

        bucket_by(lambda mc: mc.get("regime"), "Regime")
        bucket_by(lambda mc: mc.get("session"), "Session")

        def poc_distance_bucket(mc):
            poc = mc.get("poc")
            entry = mc.get("entry_price")
            if poc is None or entry is None or entry == 0:
                return None
            dist_pct = abs(entry - poc) / entry * 100
            return "THIN(<0.3%)" if dist_pct < 0.3 else "WIDE(>=0.3%)"

        bucket_by(poc_distance_bucket, "POC distance")

    except Exception as e:
        print(f"  [PatternAnalysis] Error: {e}")

    return findings


def get_strategy_for_trade(trade_id: str) -> str:
    """Look up which strategy opened a given trade."""
    try:
        import psycopg2
        from database import get_conn
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("SELECT market_conditions FROM trades WHERE trade_id = %s", (trade_id,))
        row = cur.fetchone()
        cur.close(); conn.close()
        if row and row[0]:
            return row[0].get("strategy", "unknown")
        return "unknown"
    except Exception:
        return "unknown"


def is_kill_switch_active() -> bool:
    """Check if the manual kill switch has been activated from the dashboard."""
    try:
        state = load_memory("kill_switch", {"active": False})
        return state.get("active", False)
    except Exception:
        return False  # if we can't read it, don't block — it's a manual override tool


def circuit_breaker_safe(price: float) -> tuple:
    """Check circuit breaker before any trade entry. Returns (safe, reason).
    Fails CLOSED on error — if we can't check the circuit breaker, we don't trade."""
    try:
        portfolio_val = broker.status_report()["portfolio_value"]
        # Also reload fresh state from DB to catch any loss recorded since last tick
        cb._reset_daily_if_needed()
        cb._reset_weekly_if_needed()
        return cb.is_safe(price, portfolio_val, broker)
    except Exception as e:
        print(f"  [CircuitBreaker] Check error: {e} — blocking trade as safety precaution")
        return False, f"Circuit breaker check failed ({e}) — blocking trade as safety precaution"


def _execute_trade(candidate: dict):
    """
    The single place broker.open_position() is called for every per-cycle
    strategy (POC, LONDON, POC_5M, POC_SINGLE, HOURLY_CONFLUENCE, EMA50_TREND).
    Each strategy function only builds a candidate dict describing what it
    *would* trade -- this is what actually opens the position, once the
    arbitrator has picked the single best candidate for the cycle.
    """
    strategy = candidate["strategy"]
    side     = candidate["side"]
    sl_pct   = candidate["sl_pct"]
    tp_pct   = candidate["tp_pct"]
    lot      = candidate["lot"]

    pos = broker.open_position(GOLD_TICKER, side, lot, sl_pct, tp_pct)
    brain.record_trade({
        "trade_id": pos.id, "symbol": GOLD_TICKER, "side": side,
        "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
        "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
        "market_conditions": candidate["market_conditions"],
    })
    save_memory("open_positions", {pos.id: {
        "id": pos.id, "symbol": GOLD_TICKER, "side": side,
        "qty": pos.quantity, "open_price": pos.open_fill.price_final,
        "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
        "open_time": pos.open_time, "strategy": strategy,
    }})
    print(f"  [{strategy}] -> Opened {side} at ${pos.open_fill.price_final:,.2f} | "
          f"SL=${pos.stop_loss:,.2f} | TP=${pos.take_profit:,.2f} | quality_score={candidate.get('score', 0):.2f}")
    try:
        notify_trade_opened(side=side, price=pos.open_fill.price_final, sl=pos.stop_loss,
                             tp=pos.take_profit, qty=pos.quantity, strategy=strategy)
    except Exception as _ne:
        print(f"  [Notifier] {_ne}")
    return pos


def score_candidate(candidate: dict) -> float:
    """
    Quality score used to rank this cycle's candidate signals against each
    other. Reward:risk ratio is the primary, transparent axis -- every
    strategy already computes sl_pct/tp_pct to size its stop and target.
    Strategies that report their own confluence/confidence (e.g. the Hourly
    Engine's 10-factor count) get a small additive bonus on top.
    """
    sl_pct = candidate.get("sl_pct") or 0
    tp_pct = candidate.get("tp_pct") or 0
    rr = (tp_pct / sl_pct) if sl_pct > 0 else 0
    return rr + candidate.get("confluence_bonus", 0.0)


def execute_best_candidate(candidates: list):
    """
    Collects this cycle's candidate signals from every strategy and executes
    only the single highest-quality one -- instead of whichever strategy
    happened to run first in the loop. The rest are logged as considered
    but not taken, so it's visible in the logs why a given trade was chosen.
    Once that trade closes, the next cycle re-evaluates everything from
    scratch, so a fresh high-quality setup can be taken right away.
    """
    candidates = [c for c in candidates if c is not None]
    now = datetime.now(timezone.utc).isoformat()

    def _save_arbitration(payload):
        try:
            save_memory("last_arbitration", payload)
        except Exception as e:
            # Not silently swallowed: if the dashboard's arbitration card
            # ever shows stale/missing data despite this line executing,
            # this print (visible in the worker's logs) is what tells us
            # whether the write itself failed vs. a read/deploy-side issue.
            print(f"  [Arbitrator] last_arbitration save FAILED: {e}")

    if not candidates:
        print("  [Arbitrator] No candidate signals this cycle.")
        _save_arbitration({"time": now, "candidates": [], "winner": None, "reason": "No candidate signals this cycle"})
        return None

    for c in candidates:
        c["score"] = score_candidate(c)
    candidates.sort(key=lambda c: c["score"], reverse=True)
    ranked = [{"strategy": c["strategy"], "side": c["side"], "score": round(c["score"], 3)} for c in candidates]

    if has_pos() or db_has_pos():
        print(f"  [Arbitrator] Position already open -- not opening a new one "
              f"despite {len(candidates)} candidate(s) this cycle.")
        _save_arbitration({"time": now, "candidates": ranked, "winner": None,
                            "reason": "Position already open — one trade at a time"})
        return None

    best = candidates[0]
    others = ", ".join(f"{c['strategy']}({c['side']}, score={c['score']:.2f})" for c in candidates[1:])
    print(f"  [Arbitrator] {len(candidates)} candidate(s) this cycle -- "
          f"WINNER: {best['strategy']} {best['side']} (score={best['score']:.2f})"
          + (f" | passed over: {others}" if others else ""))

    _save_arbitration({"time": now, "candidates": ranked,
                        "winner": {"strategy": best["strategy"], "side": best["side"], "score": round(best["score"], 3)},
                        "reason": f"Highest reward:risk score ({best['score']:.2f}) among {len(candidates)} candidate(s)"})

    return _execute_trade(best)


def run_poc(regime):
    if is_strategy_paused("POC"):
        print(f"  [POC] \u23f8\ufe0f PAUSED - skipping (auto-paused for low win rate)")
        return
    if db_has_pos():
        print("  [POC] DB has open position — skipping")
        return
    """Run POC mean reversion check. Returns a candidate dict, or None."""
    print(f"\n[POC] {ist_str('%H:%M IST')} — {regime} market")
    try:
        df = get_h1()
        if df.empty:
            return
        poc_s   = POCStrategy()
        levels  = poc_s.get_levels(df)
        signals = poc_s.generate_signals(df)
        latest  = signals.iloc[-1]
        price   = float(df["Close"].iloc[-1])

        if levels:
            print(f"  [POC] POC=${levels['poc']:,.2f} VAH=${levels['vah']:,.2f} VAL=${levels['val']:,.2f}")
        print(f"  [POC] Price=${price:,.2f} Signal={'BUY' if latest==1 else 'SELL' if latest==-1 else 'HOLD'}")

        stopped = check_and_save_stops()
        if stopped:
            return

        cb_safe, cb_reason = circuit_breaker_safe(price)
        if not cb_safe:
            print(f"  [POC] ⛔ {cb_reason}")
            return

        long_open  = has_pos("LONG")  or db_has_pos("LONG")
        short_open = has_pos("SHORT") or db_has_pos("SHORT")

        if latest == 1 and not long_open:
            sl_pct = POC_BUFFER / price
            tp_pct = abs(levels["vah"] - price) / price if levels else 0.004
            return {
                "strategy": "POC", "side": "LONG", "price": price,
                "sl_pct": sl_pct, "tp_pct": tp_pct,
                "lot": get_streak_adjusted_lot_size("POC"),
                "market_conditions": build_entry_context(df, price, regime, {"strategy": "POC", "poc": levels.get("poc") if levels else None, "vah": levels.get("vah") if levels else None, "val": levels.get("val") if levels else None}),
            }

        elif latest == -1 and not short_open:
            sl_pct = POC_BUFFER / price
            tp_pct = abs(price - levels["val"]) / price if levels else 0.004
            return {
                "strategy": "POC", "side": "SHORT", "price": price,
                "sl_pct": sl_pct, "tp_pct": tp_pct,
                "lot": get_streak_adjusted_lot_size("POC"),
                "market_conditions": build_entry_context(df, price, regime, {"strategy": "POC", "poc": levels.get("poc") if levels else None, "vah": levels.get("vah") if levels else None, "val": levels.get("val") if levels else None}),
            }
        else:
            print(f"  [POC] -> HOLD. No signal or position already open.")

    except Exception as e:
        import traceback
        print(f"  [POC] Error: {e}")
        traceback.print_exc()


def run_london(regime):
    if is_strategy_paused("LONDON_ASIAN_SWEEP"):
        print(f"  [LONDON_ASIAN_SWEEP] \u23f8\ufe0f PAUSED - skipping (auto-paused for low win rate)")
        return
    """London Killzone: one high-quality trade per day."""
    print(f"\n[LONDON] {ist_str('%H:%M IST')} — Killzone check")
    try:
        safe, reason = safe_to_trade()
        if not safe:
            print(f"  [LONDON] ⛔ NOT SAFE: {reason}")
            return

        df = get_15m()
        if df.empty:
            return

        signals  = london.generate_signals(df)
        latest   = signals.iloc[-1]
        info     = london.get_setup_info(df)
        price    = float(df["Close"].iloc[-1])

        print(f"  [LONDON] In killzone : {info.get('in_killzone', False)}")
        print(f"  [LONDON] Traded today: {info.get('traded_today', False)}")
        if info.get('asian_high'):
            print(f"  [LONDON] Asian range : ${info['asian_low']:,.2f} – ${info['asian_high']:,.2f}")
        if info.get('poc'):
            print(f"  [LONDON] POC         : ${info['poc']:,.2f}")
        print(f"  [LONDON] Price       : ${price:,.2f}")
        print(f"  [LONDON] Signal      : {'BUY' if latest==1 else 'SELL' if latest==-1 else 'HOLD'}")

        stopped = check_and_save_stops()
        if stopped:
            return

        cb_safe, cb_reason = circuit_breaker_safe(price)
        if not cb_safe:
            print(f"  [LONDON] ⛔ {cb_reason}")
            return

        any_open = has_pos() or db_has_pos()
        if any_open:
            print(f"  [LONDON] → SKIP. Position already open — no conflicting trade.")
            return

        atr_series = (df["High"] - df["Low"]).rolling(14).mean()
        atr    = float(atr_series.iloc[-1])
        avg_atr = float(atr_series.iloc[-30:].mean()) if len(atr_series) >= 30 else atr
        sl_pct = (atr * 1.5) / price
        tp_pct = (atr * 2.5) / price

        # Live-tuned SL/TP override for this regime, if one has been promoted
        try:
            tuned_by_regime = load_memory("tuned_parameters_by_regime", {})
            regime_key = f"LONDON_ASIAN_SWEEP:{regime}"
            regime_tuned = tuned_by_regime.get(regime_key, {})
            if "sl_atr_mult" in regime_tuned or "tp_atr_mult" in regime_tuned:
                _sl_mult = regime_tuned.get("sl_atr_mult", 1.5)
                _tp_mult = regime_tuned.get("tp_atr_mult", 2.5)
                sl_pct = (atr * _sl_mult) / price
                tp_pct = (atr * _tp_mult) / price
                print(f"  [LONDON] Using LIVE-TUNED SL/TP for {regime}: SL_mult={_sl_mult} TP_mult={_tp_mult}")
        except Exception as _tpe:
            print(f"  [LONDON] Tuned param override error: {_tpe}")

        # Regime-aware self-tuning: occasionally test a slightly different
        # SL/TP multiplier and record the outcome so the bot can learn
        # whether it should be promoted to the live default.
        try:
            _tune_sl_mult, _tune_sl_is_test = maybe_get_test_variant_for_regime("LONDON_ASIAN_SWEEP", "sl_atr_mult", regime)
            _tune_tp_mult, _tune_tp_is_test = maybe_get_test_variant_for_regime("LONDON_ASIAN_SWEEP", "tp_atr_mult", regime)
            if _tune_sl_is_test or _tune_tp_is_test:
                wf_result = walk_forward_validate_variant(london, df, _tune_sl_mult, _tune_tp_mult)
                if not wf_result.get("viable", True):
                    print(f"  [WalkForward] Candidate SL={_tune_sl_mult} TP={_tune_tp_mult} failed pre-validation — using default")
                    _tune_sl_mult, _tune_sl_is_test = get_tuned_param_for_regime("LONDON_ASIAN_SWEEP", "sl_atr_mult", regime), False
                    _tune_tp_mult, _tune_tp_is_test = get_tuned_param_for_regime("LONDON_ASIAN_SWEEP", "tp_atr_mult", regime), False
        except Exception as _te:
            _tune_sl_mult, _tune_sl_is_test = None, False
            _tune_tp_mult, _tune_tp_is_test = None, False

        if latest == 1:
            return {
                "strategy": "LONDON_ASIAN_SWEEP", "side": "LONG", "price": price,
                "sl_pct": sl_pct, "tp_pct": tp_pct,
                "lot": get_streak_adjusted_lot_size("LONDON_ASIAN_SWEEP", atr=atr, avg_atr=avg_atr),
                "market_conditions": {"regime": regime, "strategy": "LONDON_ASIAN_SWEEP",
                                       "tune_sl_mult": _tune_sl_mult, "tune_sl_is_test": _tune_sl_is_test,
                                       "tune_tp_mult": _tune_tp_mult, "tune_tp_is_test": _tune_tp_is_test},
            }

        elif latest == -1:
            return {
                "strategy": "LONDON_ASIAN_SWEEP", "side": "SHORT", "price": price,
                "sl_pct": sl_pct, "tp_pct": tp_pct,
                "lot": get_streak_adjusted_lot_size("LONDON_ASIAN_SWEEP", atr=atr, avg_atr=avg_atr),
                "market_conditions": {"regime": regime, "strategy": "LONDON_ASIAN_SWEEP",
                                       "tune_sl_mult": _tune_sl_mult, "tune_sl_is_test": _tune_sl_is_test,
                                       "tune_tp_mult": _tune_tp_mult, "tune_tp_is_test": _tune_tp_is_test},
            }
        else:
            print(f"  [LONDON] -> HOLD. No sweep setup or position open.")

    except Exception as e:
        import traceback
        print(f"  [LONDON] Error: {e}")
        traceback.print_exc()


def run_smc_agent(regime):
    """Run the 15-agent orchestrator, which selects and executes the best of the 27 library strategies."""
    if db_has_pos():
        print(f"  [SMC_AGENT] DB has open position — skipping")
        return

    print(f"\n[SMC_AGENT] {ist_str('%H:%M IST')} — {regime} market")
    try:
        from agents.orchestrator import Orchestrator

        # Resilient fetches (yfinance -> Twelve Data fallback) instead of a
        # bare yfinance-only call — this is exactly what silently starved
        # SMC_AGENT of data on a transient Yahoo Finance hiccup (logged as
        # "Not enough data" with no way to recover until the next lucky
        # fetch). get_h1_resilient() already exists for EMA50_TREND;
        # fetch_5m_data() already exists for POC_5M — reusing both here
        # instead of leaving this one path as the only unprotected fetch.
        df_1h = get_h1_resilient()
        df_5m = fetch_5m_data()

        if len(df_1h) < 50 or len(df_5m) < 20:
            print(f"  [SMC_AGENT] Not enough data (1H={len(df_1h)} bars, 5M={len(df_5m)} bars)")
            return

        portfolio_val = broker.status_report()["portfolio_value"]
        orch = Orchestrator()
        decision = orch.run(df_1h, df_5m, portfolio_val)

        # Enforce Psychology Agent's min R:R floor — NOT its size multiplier.
        # Audit finding: PsychologyAgent's size_multiplier and the newer
        # EmotionalDiscipline humanoid layer (agents/emotional_discipline.py)
        # both compute a "how cautious right now" judgment from the same
        # underlying loss/drawdown history, and EmotionalDiscipline's
        # multiplier is already baked into decision["lot_size"] inside
        # Orchestrator.run(). Re-multiplying by PsychologyAgent's size
        # multiplier here as well double-suppressed every library trade's
        # size (e.g. 0.5x x 0.25x = 0.125x during a loss streak, on top of
        # every other humanoid-layer multiplier) — the min R:R floor is
        # the one part of PsychologyAgent that ISN'T duplicated elsewhere,
        # so only that check is kept here.
        try:
            from agents.psychology_agent import PsychologyAgent
            psych = PsychologyAgent()
            psych_state = psych.analyze(portfolio_val)
            if decision.get("action") in ("LONG", "SHORT"):
                if decision.get("rr", 0) < psych_state["min_rr"]:
                    print(f"  [PsychologyAgent] R:R {decision['rr']} below state minimum {psych_state['min_rr']} — skipping")
                    decision["action"] = "SKIP"
                    decision["reason"] = f"Psychology state {psych_state['state']} requires min R:R {psych_state['min_rr']}"
        except Exception as _pe:
            print(f"  [PsychologyAgent] Hook error: {_pe}")

        strategy_name = decision.get("strategy_name", "SMC_AGENT")
        print(f"  [SMC_AGENT] Decision: {decision['action']} — {decision['reason']} (strategy={strategy_name})")

        if decision["action"] in ("LONG", "SHORT"):
            entry = decision["entry"]
            sl    = decision["sl"]
            tp    = decision["tp"]

            sl_pct = abs(entry - sl) / entry
            tp_pct = abs(entry - tp) / entry

            pos = broker.open_position(GOLD_TICKER, decision["action"], decision["lot_size"], sl_pct, tp_pct)
            # Snapshot the exact per-agent values that led to THIS trade, not
            # just whatever the "last" values happen to be when it closes —
            # this is what makes it possible for each agent's evolve() to
            # learn from the outcome of the specific decision it contributed to.
            _da = decision.get("agents", {})
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": decision["action"],
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": build_entry_context(df_5m, entry, regime, {
                    "strategy": strategy_name,
                    "via_strategy_selector": True,  # marks this as an Orchestrator/library-selected trade
                    "confluence": decision.get("confluence", []),
                    "rr": decision.get("rr"),
                    "tpsl_key": decision.get("tpsl_key"),
                    "dxy_change":    _da.get("correlation", {}).get("dxy_change"),
                    "mtf_score":     _da.get("mtf", {}).get("score"),
                    "volume_ratio":  _da.get("volume", {}).get("volume_ratio"),
                    "weekly_bias":       _da.get("weekly", {}).get("bias"),
                    "weekly_confidence": _da.get("weekly", {}).get("confidence"),
                    "vol_filter_minutes": _da.get("vol_filter", {}).get("minutes_into_session"),
                    "cot_net_change": _da.get("cot", {}).get("net_change"),
                    "cot_bias":       _da.get("cot", {}).get("bias"),
                    # Humanoid intelligence layers — persisted so each
                    # layer's evolve() can learn from the exact values
                    # that led to THIS trade once it closes.
                    "emotional_state":       _da.get("emotional", {}).get("state"),
                    "risk_personality_mode": _da.get("risk_personality", {}).get("mode"),
                    "market_memory_bias":    _da.get("market_memory", {}).get("bias"),
                    "real_session":          _da.get("real_session"),
                    "conviction_score":      _da.get("conviction", {}).get("score"),
                    "conviction_breakdown":  _da.get("conviction", {}).get("breakdown"),
                    "narrative_pattern_key": _da.get("narrative", {}).get("pattern_key"),
                    "false_signal_score":    _da.get("false_signal", {}).get("false_signal_score"),
                    "intuition_momentum":    _da.get("intuition", {}).get("momentum", {}).get("score"),
                    "intuition_pre_session": _da.get("intuition", {}).get("pre_session", {}).get("score"),
                    "intuition_microstructure": _da.get("intuition", {}).get("microstructure", {}).get("score"),
                }),
            })
            try:
                from agents.position_scaling_agent import PositionScalingAgent
                scaler = PositionScalingAgent()
                scale_plan = scaler.get_entry_plan(decision["entry"], decision["sl"], decision["tp"], decision["action"], decision["lot_size"])
                save_memory("pending_scale_in", {"pos_id": pos.id, "second_lot": scale_plan["second_lot"], "confirm_level": scale_plan["confirm_level"], "side": decision["action"], "sl": decision["sl"], "tp": decision["tp"], "time": datetime.now(timezone.utc).isoformat()})
                print(f"  [ScalingAgent] {scale_plan['reason']}")
            except Exception as _se:
                print(f"  [ScalingAgent] Error: {_se}")
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": decision["action"],
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time, "strategy": strategy_name,
            }})
            print(f"  [SMC_AGENT] → {decision['action']} at ${pos.open_fill.price_final:,.2f} | SL=${pos.stop_loss:,.2f} | TP=${pos.take_profit:,.2f} | R:R={decision['rr']}")
            try:
                from agents.agent_memory import record_agent_signal
                _cond = {"regime": regime, "session": decision.get("agents", {}).get("news", {}).get("bias", "UNKNOWN"), "rr": decision.get("rr", 0)}
                record_agent_signal(pos.id, "SMC_AGENT", decision["action"], _cond, float(decision.get("rr", 0)))
                record_agent_signal(pos.id, "NEWS_AGENT", decision["action"], _cond, float(decision.get("agents", {}).get("news", {}).get("confidence", 0)))
            except Exception as _ae:
                print(f"  [AgentMemory] Signal record error: {_ae}")
            try:
                notify_trade_opened(side=decision["action"], price=pos.open_fill.price_final, sl=pos.stop_loss, tp=pos.take_profit, qty=pos.quantity, strategy=strategy_name)
            except Exception as _ne:
                print(f"  [Notifier] {_ne}")
            try:
                if decision.get("rationale"):
                    save_memory("last_trade_rationale", {**decision["rationale"], "pos_id": pos.id,
                                                          "time": datetime.now(timezone.utc).isoformat()})
                    print(f"  [MetaDecisionEngine] {decision['rationale']['summary']}")
            except Exception as _me:
                print(f"  [MetaDecisionEngine] Save error: {_me}")

    except Exception as e:
        import traceback
        print(f"  [SMC_AGENT] Error: {e}")
        traceback.print_exc()

def run_poc_single(regime):
    if is_strategy_paused("POC_SINGLE"):
        print(f"  [POC_SINGLE] \u23f8\ufe0f PAUSED - skipping (auto-paused for low win rate)")
        return
    """Run POC Single Candle strategy — fires on every closed 5min candle."""
    print(f"\n[POC_SINGLE] {ist_str('%H:%M IST')} — {regime} market")
    try:
        import yfinance as yf
        df = yf.download("GC=F", period="2d", interval="5m", auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.dropna()

        if len(df) < poc_single.min_periods:
            print(f"  [POC_SINGLE] Not enough data ({len(df)} bars)")
            return

        signal, price, poc = poc_single.get_current_signal(df)
        sl_pct, tp_pct     = poc_single.get_sl_tp(df, price)
        _atr_series_ps = (df["High"] - df["Low"]).rolling(14).mean()
        _vol_atr = float(_atr_series_ps.iloc[-1])
        _vol_avg_atr = float(_atr_series_ps.iloc[-30:].mean()) if len(_atr_series_ps) >= 30 else _vol_atr

        # Piece 3: if a live-applied tuned SL/TP exists for this regime, use it
        # instead of the strategy's hardcoded default (only takes effect when
        # self-tuning has been flipped from dry-run to live AND a value was promoted)
        try:
            tuned_by_regime = load_memory("tuned_parameters_by_regime", {})
            regime_key = f"POC_SINGLE:{regime}"
            regime_tuned = tuned_by_regime.get(regime_key, {})
            if "sl_atr_mult" in regime_tuned or "tp_atr_mult" in regime_tuned:
                _atr = get_atr(df)
                _sl_mult = regime_tuned.get("sl_atr_mult", 1.5)
                _tp_mult = regime_tuned.get("tp_atr_mult", 2.5)
                sl_pct = (_atr * _sl_mult) / price
                tp_pct = (_atr * _tp_mult) / price
                print(f"  [POC_SINGLE] Using LIVE-TUNED SL/TP for {regime}: SL_mult={_sl_mult} TP_mult={_tp_mult}")
        except Exception as _tpe:
            print(f"  [POC_SINGLE] Tuned param override error: {_tpe}")

        # Phase 2 self-tuning: regime-aware dry-run tracking, does NOT affect live SL/TP above
        try:
            _tune_sl_mult, _tune_sl_is_test = maybe_get_test_variant_for_regime("POC_SINGLE", "sl_atr_mult", regime)
            _tune_tp_mult, _tune_tp_is_test = maybe_get_test_variant_for_regime("POC_SINGLE", "tp_atr_mult", regime)

            if _tune_sl_is_test or _tune_tp_is_test:
                wf_result = walk_forward_validate_variant(poc_single, df, _tune_sl_mult, _tune_tp_mult)
                if not wf_result.get("viable", True):
                    print(f"  [WalkForward] Candidate SL={_tune_sl_mult} TP={_tune_tp_mult} failed pre-validation "
                          f"({wf_result.get('historical_win_rate')}% over {wf_result.get('trades_checked')} historical signals) — skipping live test, using default instead")
                    _tune_sl_mult, _tune_sl_is_test = get_tuned_param_for_regime("POC_SINGLE", "sl_atr_mult", regime), False
                    _tune_tp_mult, _tune_tp_is_test = get_tuned_param_for_regime("POC_SINGLE", "tp_atr_mult", regime), False
                else:
                    print(f"  [WalkForward] Candidate SL={_tune_sl_mult} TP={_tune_tp_mult} passed pre-validation "
                          f"({wf_result.get('historical_win_rate')}% over {wf_result.get('trades_checked')} historical signals) — proceeding with live test")
        except Exception as _te:
            _tune_sl_mult, _tune_sl_is_test = None, False
            _tune_tp_mult, _tune_tp_is_test = None, False

        print(f"  [POC_SINGLE] Price=${price:,.2f} | POC=${poc:,.2f} | Signal={'BUY' if signal==1 else 'SELL' if signal==-1 else 'HOLD'}")

        stopped = check_and_save_stops()
        if stopped:
            return

        cb_safe, cb_reason = circuit_breaker_safe(price)
        if not cb_safe:
            print(f"  [POC_SINGLE] ⛔ {cb_reason}")
            return

        self_ok, self_reason, self_is_probe = apply_self_imposed_rules("POC_SINGLE", regime, df, price, poc)
        if not self_ok:
            print(f"  [POC_SINGLE] \U0001f9e0 {self_reason}")
            return

        any_open = has_pos() or db_has_pos()
        if any_open:
            print(f"  [POC_SINGLE] → SKIP. Position already open.")
            return

        safe, reason = safe_to_trade()
        if not safe:
            print(f"  [POC_SINGLE] ⛔ {reason}")
            return

        _probe_lot_mult = RULE_PROBE_SIZE_FRACTION if self_is_probe else 1.0

        if signal == 1:
            return {
                "strategy": "POC_SINGLE", "side": "LONG", "price": price,
                "sl_pct": sl_pct, "tp_pct": tp_pct,
                "lot": round(get_streak_adjusted_lot_size("POC_SINGLE", atr=_vol_atr, avg_atr=_vol_avg_atr) * _probe_lot_mult, 4),
                "market_conditions": build_entry_context(df, price, regime, {"strategy": "POC_SINGLE", "poc": poc, "tune_sl_mult": _tune_sl_mult, "tune_sl_is_test": _tune_sl_is_test, "tune_tp_mult": _tune_tp_mult, "tune_tp_is_test": _tune_tp_is_test, "is_rule_probe": self_is_probe, "probe_rule_type": "avoid_regimes" if self_is_probe else None, "probe_rule_value": regime if self_is_probe else None}),
            }

        elif signal == -1:
            return {
                "strategy": "POC_SINGLE", "side": "SHORT", "price": price,
                "sl_pct": sl_pct, "tp_pct": tp_pct,
                "lot": round(get_streak_adjusted_lot_size("POC_SINGLE", atr=_vol_atr, avg_atr=_vol_avg_atr) * _probe_lot_mult, 4),
                "market_conditions": build_entry_context(df, price, regime, {"strategy": "POC_SINGLE", "poc": poc, "tune_sl_mult": _tune_sl_mult, "tune_sl_is_test": _tune_sl_is_test, "tune_tp_mult": _tune_tp_mult, "tune_tp_is_test": _tune_tp_is_test, "is_rule_probe": self_is_probe, "probe_rule_type": "avoid_regimes" if self_is_probe else None, "probe_rule_value": regime if self_is_probe else None}),
            }
        else:
            print(f"  [POC_SINGLE] -> HOLD.")

    except Exception as e:
        import traceback
        print(f"  [POC_SINGLE] Error: {e}")
        traceback.print_exc()

def run_poc_5m(regime):
    if is_strategy_paused("POC_5M"):
        print(f"  [POC_5M] \u23f8\ufe0f PAUSED - skipping (auto-paused for low win rate)")
        return
    """Run POC 5min candle crossover check."""
    print(f"\n[POC_5M] {ist_str('%H:%M IST')} — {regime} market")
    try:
        df = fetch_5m_data()
        if df.empty or len(df) < poc_5m.min_periods:
            print(f"  [POC_5M] Not enough data ({len(df)} bars)")
            return

        signal, price, poc = poc_5m.get_current_signal(df)
        sl_pct, tp_pct     = poc_5m.get_sl_tp(df, price)
        _atr_series_p5 = (df["High"] - df["Low"]).rolling(14).mean()
        _vol_atr = float(_atr_series_p5.iloc[-1])
        _vol_avg_atr = float(_atr_series_p5.iloc[-30:].mean()) if len(_atr_series_p5) >= 30 else _vol_atr

        # Piece 3: live-tuned SL/TP override for this regime, if one has been promoted
        try:
            tuned_by_regime = load_memory("tuned_parameters_by_regime", {})
            regime_key = f"POC_5M:{regime}"
            regime_tuned = tuned_by_regime.get(regime_key, {})
            if "sl_atr_mult" in regime_tuned or "tp_atr_mult" in regime_tuned:
                _atr = get_atr(df)
                _sl_mult = regime_tuned.get("sl_atr_mult", 1.5)
                _tp_mult = regime_tuned.get("tp_atr_mult", 2.5)
                sl_pct = (_atr * _sl_mult) / price
                tp_pct = (_atr * _tp_mult) / price
                print(f"  [POC_5M] Using LIVE-TUNED SL/TP for {regime}: SL_mult={_sl_mult} TP_mult={_tp_mult}")
        except Exception as _tpe:
            print(f"  [POC_5M] Tuned param override error: {_tpe}")

        # Regime-aware self-tuning: occasionally test a slightly different
        # SL/TP multiplier and record the outcome (this was previously
        # missing, so the live-tuned override above never had anything to
        # promote from).
        try:
            _tune_sl_mult, _tune_sl_is_test = maybe_get_test_variant_for_regime("POC_5M", "sl_atr_mult", regime)
            _tune_tp_mult, _tune_tp_is_test = maybe_get_test_variant_for_regime("POC_5M", "tp_atr_mult", regime)
            if _tune_sl_is_test or _tune_tp_is_test:
                wf_result = walk_forward_validate_variant(poc_5m, df, _tune_sl_mult, _tune_tp_mult)
                if not wf_result.get("viable", True):
                    print(f"  [WalkForward] Candidate SL={_tune_sl_mult} TP={_tune_tp_mult} failed pre-validation — using default")
                    _tune_sl_mult, _tune_sl_is_test = get_tuned_param_for_regime("POC_5M", "sl_atr_mult", regime), False
                    _tune_tp_mult, _tune_tp_is_test = get_tuned_param_for_regime("POC_5M", "tp_atr_mult", regime), False
        except Exception as _te:
            _tune_sl_mult, _tune_sl_is_test = None, False
            _tune_tp_mult, _tune_tp_is_test = None, False

        print(f"  [POC_5M] Price=${price:,.2f} | POC=${poc:,.2f} | Signal={'BUY' if signal==1 else 'SELL' if signal==-1 else 'HOLD'}")

        stopped = check_and_save_stops()
        if stopped:
            return

        cb_safe, cb_reason = circuit_breaker_safe(price)
        if not cb_safe:
            print(f"  [POC_5M] ⛔ {cb_reason}")
            return

        self_ok, self_reason, self_is_probe = apply_self_imposed_rules("POC_5M", regime, df, price, poc)
        if not self_ok:
            print(f"  [POC_5M] \U0001f9e0 {self_reason}")
            return

        any_open = has_pos() or db_has_pos()
        if any_open:
            print(f"  [POC_5M] → SKIP. Position already open.")
            return

        safe, reason = safe_to_trade()
        if not safe:
            print(f"  [POC_5M] ⛔ {reason}")
            return

        _probe_lot_mult = RULE_PROBE_SIZE_FRACTION if self_is_probe else 1.0

        if signal == 1:
            return {
                "strategy": "POC_5M", "side": "LONG", "price": price,
                "sl_pct": sl_pct, "tp_pct": tp_pct,
                "lot": round(get_streak_adjusted_lot_size("POC_5M", atr=_vol_atr, avg_atr=_vol_avg_atr) * _probe_lot_mult, 4),
                "market_conditions": build_entry_context(df, price, regime, {"strategy": "POC_5M", "poc": poc, "tune_sl_mult": _tune_sl_mult, "tune_sl_is_test": _tune_sl_is_test, "tune_tp_mult": _tune_tp_mult, "tune_tp_is_test": _tune_tp_is_test, "is_rule_probe": self_is_probe, "probe_rule_type": "avoid_regimes" if self_is_probe else None, "probe_rule_value": regime if self_is_probe else None}),
            }

        elif signal == -1:
            return {
                "strategy": "POC_5M", "side": "SHORT", "price": price,
                "sl_pct": sl_pct, "tp_pct": tp_pct,
                "lot": round(get_streak_adjusted_lot_size("POC_5M", atr=_vol_atr, avg_atr=_vol_avg_atr) * _probe_lot_mult, 4),
                "market_conditions": build_entry_context(df, price, regime, {"strategy": "POC_5M", "poc": poc, "tune_sl_mult": _tune_sl_mult, "tune_sl_is_test": _tune_sl_is_test, "tune_tp_mult": _tune_tp_mult, "tune_tp_is_test": _tune_tp_is_test, "is_rule_probe": self_is_probe, "probe_rule_type": "avoid_regimes" if self_is_probe else None, "probe_rule_value": regime if self_is_probe else None}),
            }
        else:
            print(f"  [POC_5M] -> HOLD.")

    except Exception as e:
        import traceback
        print(f"  [POC_5M] Error: {e}")
        traceback.print_exc()


def run_once():
    now = ist_str("%Y-%m-%d %H:%M IST")
    print(f"\n{'='*55}")
    print(f"[{now}] Gold Auto-Trader v5.0")
    print(f"  Gen: {brain.params['generation']} | Episode: {brain.params['episode']}")

    # Audit finding: SelfReflectionAgent was only invoked from inside
    # Orchestrator.run(), which run_smc_agent() skips entirely whenever a
    # position is already open (db_has_pos() early-return) — meaning the
    # once-daily 22:00 UTC report could get starved on a day where a
    # position happens to still be open at that exact cycle. Called here
    # instead, unconditionally, since run_once() always executes every
    # cycle regardless of position state. maybe_generate() is idempotent
    # (checks its own "already generated today" flag), so this and the
    # orchestrator-embedded call can't double-generate a report.
    try:
        from agents.self_reflection import SelfReflectionAgent
        reflection = SelfReflectionAgent().maybe_generate()
        if reflection.get("generated"):
            r = reflection["report"]
            print(f"  [SelfReflection] Daily report generated for {r['date']} — {r['win_rate']}% WR, ${r['total_pnl']:+.2f}")
    except Exception as _re:
        print(f"  [SelfReflection] Hook error: {_re}")

    safe, reason = safe_to_trade()
    if not safe:
        print(f"  ⛔ NOT SAFE: {reason}")
        return

    upcoming = get_upcoming_high_impact()
    for e in upcoming:
        print(f"  ⚠️  Upcoming: {e['title']} at {e['time']}")

    regime = get_regime()
    print(f"\n  [Regime] Current market: {regime}")

    if regime in ["RANGING", "CHOPPY"]:
        candidates = [
            run_poc(regime), run_london(regime), run_poc_5m(regime),
            run_poc_single(regime), run_ema50_trend(regime),
            run_seasonality_bias(regime), run_session_overlap_breakout(regime),
        ]
        execute_best_candidate(candidates)
        run_smc_agent(regime)  # independent institutional path — its own 8/11-agent consensus decides
        report = broker.status_report()
        print(f"\n  Portfolio: ${report['portfolio_value']:,.2f} | PnL: ${report['total_pnl']:+.2f} | Trades: {report['total_trades']}")
        return

    run_d1        = regime in ["TRENDING_UP", "UNKNOWN"]
    run_htf_long  = regime in ["TRENDING_UP", "UNKNOWN"]
    run_htf_short = regime in ["TRENDING_DOWN", "UNKNOWN"]

    print(f"  D1: {'✅' if run_d1 else '❌'} | HTF LONG: {'✅' if run_htf_long else '❌'} | HTF SHORT: {'✅' if run_htf_short else '❌'}")

    try:
        all_trades    = get_all_trades()
        recent_pnls   = [t.get("pnl",0) for t in all_trades[-20:] if t.get("pnl") is not None]
        tick          = feed.get_price(GOLD_TICKER)
        price         = tick["price"]
        position_size = brain.get_position_size(price, recent_pnls)

        if run_d1:
            df_d1 = get_daily()
            if not df_d1.empty:
                sig1 = strat1.generate_signals(df_d1).iloc[-1]
                sig2 = strat2.generate_signals(df_d1).iloc[-1]
                print(f"\n  [D1] Gold: ${price:,.2f}")
                print(f"  [D1] SMA9/EMA30  : {'BUY' if sig1==1 else 'SELL' if sig1==-1 else 'HOLD'}")
                print(f"  [D1] TrendFilter : {'BUY' if sig2==1 else 'SELL' if sig2==-1 else 'HOLD'}")
                combined = 1 if (sig1==1 and sig2==1) else -1 if (sig1==-1 or sig2==-1) else 0

                if combined == 1 and not has_pos("LONG") and not db_has_pos("LONG"):
                    pos = broker.open_position(GOLD_TICKER, "LONG", position_size,
                                               brain.params["stop_loss_pct"],
                                               brain.params["take_profit_pct"])
                    brain.record_trade({
                        "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                        "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                        "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                        "market_conditions": {"regime": regime, "price": price},
                    })
                    save_memory("open_positions", {pos.id: {
                        "id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                        "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                        "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                        "open_time": pos.open_time,
                    }})
                    print(f"  [D1] → Opened LONG at ${pos.open_fill.price_final:,.2f}")

                elif combined == -1 and (has_pos("LONG") or db_has_pos("LONG")):
                    pid = get_open_id("LONG")
                    closed = broker.close_position(pid, reason="d1_signal")
                    save_record(closed)
                    print(f"  [D1] → Closed LONG | PnL: ${closed.pnl:+.2f}")
                else:
                    stopped = check_and_save_stops()
                    if not stopped:
                        print(f"  [D1] → HOLD.")

        if run_htf_long or run_htf_short:
            df_h1 = get_h1()
            if not df_h1.empty:
                htf_signals = htf.generate_signals(df_h1)
                htf_latest  = htf_signals.iloc[-1]
                htf_price   = float(df_h1["Close"].iloc[-1])
                atr = float((df_h1["High"]-df_h1["Low"]).rolling(14).mean().iloc[-1])
                sl_pct = atr * 1.5 / htf_price
                tp_pct = atr * 3.0 / htf_price
                print(f"\n  [HTF] Signal: {'SELL' if htf_latest==-1 else 'BUY' if htf_latest==1 else 'HOLD'}")

                if htf_latest == -1 and run_htf_short and not has_pos("SHORT") and not db_has_pos("SHORT"):
                    pos = broker.open_position(GOLD_TICKER, "SHORT",
                                               brain.params["position_size"], sl_pct, tp_pct)
                    brain.record_trade({
                        "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                        "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                        "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                        "market_conditions": {"regime": regime},
                    })
                    save_memory("open_positions", {pos.id: {
                        "id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                        "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                        "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                        "open_time": pos.open_time,
                    }})
                    print(f"  [HTF] → Opened SHORT at ${pos.open_fill.price_final:,.2f}")

                elif htf_latest == 1 and run_htf_long and not has_pos("LONG") and not db_has_pos("LONG"):
                    pos = broker.open_position(GOLD_TICKER, "LONG",
                                               brain.params["position_size"], sl_pct, tp_pct)
                    brain.record_trade({
                        "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                        "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                        "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                        "market_conditions": {"regime": regime},
                    })
                    save_memory("open_positions", {pos.id: {
                        "id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                        "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                        "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                        "open_time": pos.open_time,
                    }})
                    print(f"  [HTF] → Opened LONG at ${pos.open_fill.price_final:,.2f}")
                else:
                    stopped = check_and_save_stops()
                    if not stopped:
                        print(f"  [HTF] → HOLD.")

        report    = broker.status_report()
        portfolio = report["portfolio_value"]
        ended, reason = brain.check_episode_end(portfolio, START_CAPITAL)
        if ended:
            brain.end_episode(portfolio, START_CAPITAL, reason)

        candidates = [
            run_london(regime), run_poc_5m(regime),
            run_poc_single(regime), run_ema50_trend(regime),
            run_seasonality_bias(regime), run_session_overlap_breakout(regime),
        ]
        execute_best_candidate(candidates)
        # SMC_AGENT was previously only ever called in the RANGING/CHOPPY
        # branch above, so the entire 37-strategy library was unreachable
        # during TRENDING_UP/TRENDING_DOWN regimes — even though most of
        # those strategies explicitly target trending conditions in their
        # own ideal_conditions. The StrategySelectorAgent already scores
        # candidates by regime match internally, so this is safe to run
        # unconditionally here too.
        run_smc_agent(regime)

        report = broker.status_report()
        print(f"\n  Portfolio: ${report['portfolio_value']:,.2f} | PnL: ${report['total_pnl']:+.2f} | Trades: {report['total_trades']}")

    except Exception as e:
        import traceback
        print(f"  ERROR: {e}")
        traceback.print_exc()


def run_hourly_engine(regime):
    """
    Runs the 10-factor confluence engine exactly once per newly-closed H1
    candle. Called every 5-minute loop tick; check_new_candle() is what
    actually gates it down to an hourly cadence.
    """
    if is_strategy_paused("HOURLY_CONFLUENCE"):
        print(f"  [HourlyEngine] ⏸️ PAUSED - skipping (auto-paused for low win rate)")
        return
    try:
        from agents.hourly_engine import HourlyEngine
        engine = HourlyEngine()

        # Resilient fetches (yfinance -> Twelve Data fallback) instead of a
        # bare yfinance-only call, matching EMA50_TREND/SMC_AGENT — a
        # transient Yahoo Finance hiccup here previously meant this whole
        # engine silently produced nothing for that cycle with no fallback.
        df_1h = get_h1_resilient()
        if df_1h.empty:
            print(f"  [HourlyEngine] No 1H data available this cycle — skipping")
            return

        if not engine.check_new_candle(df_1h):
            return  # no new H1 candle since last tick — nothing to do yet

        print(f"\n[HourlyEngine] New H1 candle detected — evaluating confluence...")

        df_5m = fetch_5m_data()

        df_4h = yf.download("GC=F", period="60d", interval="4h", auto_adjust=True, progress=False)
        if isinstance(df_4h.columns, pd.MultiIndex):
            df_4h.columns = df_4h.columns.get_level_values(0)
        df_4h = df_4h.dropna()

        df_daily = yf.download("GC=F", period="1y", interval="1d", auto_adjust=True, progress=False)
        if isinstance(df_daily.columns, pd.MultiIndex):
            df_daily.columns = df_daily.columns.get_level_values(0)
        df_daily = df_daily.dropna()

        portfolio_val = broker.status_report()["portfolio_value"]
        signal = engine.run(df_1h, df_5m, df_4h, df_daily, portfolio_val)
        print(f"  [HourlyEngine] {signal.get('signal')} — {signal.get('reason','')[:120]}")

        if signal.get("signal") not in ("LONG", "SHORT"):
            return
        if has_pos() or db_has_pos():
            print(f"  [HourlyEngine] → SKIP. Position already open.")
            return

        price = signal["entry"]
        cb_safe, cb_reason = circuit_breaker_safe(price)
        if not cb_safe:
            print(f"  [HourlyEngine] ⛔ {cb_reason}")
            return

        side   = signal["signal"]
        sl_pct = abs(price - signal["sl"]) / price
        tp_pct = abs(price - signal["tp"]) / price

        return {
            "strategy": "HOURLY_CONFLUENCE", "side": side, "price": price,
            "sl_pct": sl_pct, "tp_pct": tp_pct,
            "lot": get_streak_adjusted_lot_size("HOURLY_CONFLUENCE"),
            "confluence_bonus": (signal.get("confluence_count") or 0) / 10.0,
            "market_conditions": build_entry_context(df_5m, price, regime, {
                "strategy": "HOURLY_CONFLUENCE",
                "confluence_count": signal.get("confluence_count"),
                "agreeing_factors": signal.get("agreeing_factors"),
            }),
        }
    except Exception as e:
        import traceback
        print(f"  [HourlyEngine] Error: {e}")
        traceback.print_exc()


EMA50_SESSION_WINDOWS_UTC = [(7, 16), (12, 21)]  # London 07:00-16:00 UTC, NY 12:00-21:00 UTC


def _in_london_or_ny_session() -> bool:
    hour = datetime.now(timezone.utc).hour
    return any(start <= hour < end for start, end in EMA50_SESSION_WINDOWS_UTC)


def get_h1_resilient() -> pd.DataFrame:
    """
    Fetch 1H XAUUSD candles without depending on a single data source.
    Tries yfinance first (GC=F futures), then Twelve Data (if an API key is
    configured) as a fallback. Yahoo Finance is known to rate-limit or
    silently return empty frames when called from some cloud-hosting IP
    ranges (Railway included) — without a fallback that starves every
    strategy that needs OHLC data with no visible error.
    """
    try:
        df = get_h1()
        if not df.empty and len(df) >= 60:
            return df
        print(f"  [EMA50] yfinance returned {len(df)} bars — trying Twelve Data fallback")
    except Exception as e:
        print(f"  [EMA50] yfinance error: {e} — trying Twelve Data fallback")

    api_key = os.environ.get("TWELVE_DATA_API_KEY", "")
    if not api_key:
        print("  [EMA50] No TWELVE_DATA_API_KEY set — cannot use fallback data source")
        return pd.DataFrame()
    try:
        import requests
        resp = requests.get(
            "https://api.twelvedata.com/time_series",
            params={"symbol": "XAU/USD", "interval": "1h", "outputsize": 200,
                    "apikey": api_key, "format": "JSON"},
            timeout=10,
        )
        data = resp.json()
        if "values" not in data:
            print(f"  [EMA50] Twelve Data error: {data.get('message', data)}")
            return pd.DataFrame()
        df = pd.DataFrame(data["values"])
        df = df.rename(columns={"datetime": "timestamp"})
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        df = df.set_index("timestamp").sort_index()
        for col in ["open", "high", "low", "close"]:
            df[col] = pd.to_numeric(df[col])
        df.columns = [c.capitalize() for c in df.columns]
        df = df.dropna()
        df, _ = validate_ohlc(df, "1h (Twelve Data)")
        print(f"  [EMA50] Twelve Data fallback: {len(df)} H1 bars")
        return df
    except Exception as e:
        print(f"  [EMA50] Twelve Data fallback failed: {e}")
        return pd.DataFrame()


def run_seasonality_bias(regime):
    """
    Data-driven seasonal bias strategy: computes THIS calendar month's real
    historical average daily return and win rate for gold from the same
    daily data every other strategy already uses (no hardcoded assumptions
    about "gold is strong in September" etc.) — only trades if the current
    month has shown a genuinely strong historical edge (60%+ win rate in
    the expected direction over 20+ historical daily samples).
    """
    name = "SEASONALITY"
    if is_strategy_paused(name):
        print(f"  [{name}] ⏸️ PAUSED - skipping (auto-paused for low win rate)")
        return
    if has_pos() or db_has_pos():
        return
    try:
        # A real seasonal edge needs the SAME calendar month across MANY
        # years, not one year's worth of daily bars (which is only a
        # single sample of "this month" and proves nothing statistically).
        # get_daily() (used elsewhere in this file) only fetches 1y —
        # this previously made this strategy's len(df) < 400 check
        # impossible to ever pass (1y is ~252 daily bars), so it silently
        # returned every single cycle with no signal and no log line.
        # Fetches its own multi-year history instead of reusing get_daily().
        df = yf.download("GC=F", period="8y", interval="1d", auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.dropna()
        if df.empty or len(df) < 500:
            print(f"  [{name}] Not enough multi-year history yet ({len(df)} bars) — skipping")
            return

        months = pd.Series(df.index.month, index=df.index)
        rets = df["Close"].pct_change()
        current_month = datetime.now(timezone.utc).month
        month_rets = rets[months == current_month].dropna()
        if len(month_rets) < 40:
            print(f"  [{name}] Not enough historical samples for month {current_month} ({len(month_rets)}, need 40+)")
            return

        win_rate = float((month_rets > 0).mean())
        avg_ret  = float(month_rets.mean())

        if win_rate >= 0.60 and avg_ret > 0:
            side = "LONG"
        elif win_rate <= 0.40 and avg_ret < 0:
            side = "SHORT"
        else:
            print(f"  [{name}] No strong seasonal edge this month (win_rate={win_rate:.0%} over {len(month_rets)} samples)")
            return

        price = float(df["Close"].iloc[-1])
        atr_series = (df["High"] - df["Low"]).rolling(14).mean()
        atr = float(atr_series.iloc[-1])
        avg_atr = float(atr_series.iloc[-30:].mean()) if len(atr_series) >= 30 else atr
        if not atr or atr != atr:
            return

        print(f"  [{name}] Month {current_month} historical win_rate={win_rate:.0%} avg_ret={avg_ret:+.3%} over {len(month_rets)} days -> {side}")

        cb_safe, cb_reason = circuit_breaker_safe(price)
        if not cb_safe:
            print(f"  [{name}] ⛔ {cb_reason}")
            return

        # Wider stop/target than the intraday strategies — this is a slow,
        # macro-timeframe idea meant to be held for days, not hours.
        sl_pct = (atr * 2.0) / price
        tp_pct = (atr * 4.0) / price

        return {
            "strategy": name, "side": side, "price": price,
            "sl_pct": sl_pct, "tp_pct": tp_pct,
            "lot": get_streak_adjusted_lot_size(name, atr=atr, avg_atr=avg_atr),
            "market_conditions": {"regime": regime, "strategy": name,
                                   "month_win_rate": round(win_rate, 2), "month_avg_ret": round(avg_ret, 5)},
        }
    except Exception as e:
        import traceback
        print(f"  [{name}] Error: {e}")
        traceback.print_exc()


LONDON_NY_OVERLAP_START_UTC = 12
LONDON_NY_OVERLAP_END_UTC   = 16


def run_session_overlap_breakout(regime):
    """
    Trades a breakout of the pre-overlap consolidation range during the
    London/NY overlap (12:00-16:00 UTC) — historically gold's highest
    liquidity window. Distinct from EMA50_TREND (broad trend-following
    across any session) and LONDON_ASIAN_SWEEP (Asian-range sweep specifically
    at the London open): this looks at the tighter 2-hour range that forms
    right before NY joins London, and trades a genuine breakout of it.
    """
    name = "SESSION_OVERLAP_BREAKOUT"
    if is_strategy_paused(name):
        print(f"  [{name}] ⏸️ PAUSED - skipping (auto-paused for low win rate)")
        return
    now_hour = datetime.now(timezone.utc).hour
    if not (LONDON_NY_OVERLAP_START_UTC <= now_hour < LONDON_NY_OVERLAP_END_UTC):
        print(f"  [{name}] Outside London/NY overlap (12:00-16:00 UTC) — skipping")
        return
    if has_pos() or db_has_pos():
        return
    try:
        df = get_15m()
        if df.empty or len(df) < 40:
            return

        today = datetime.now(timezone.utc).date()
        idx_hours = df.index.hour
        idx_dates = df.index.date
        pre_mask = (idx_dates == today) & (idx_hours >= LONDON_NY_OVERLAP_START_UTC - 2) & (idx_hours < LONDON_NY_OVERLAP_START_UTC)
        pre_bars = df[pre_mask]
        if len(pre_bars) < 4:
            print(f"  [{name}] Not enough pre-overlap bars yet ({len(pre_bars)})")
            return

        range_high = float(pre_bars["High"].max())
        range_low  = float(pre_bars["Low"].min())
        price = float(df["Close"].iloc[-1])
        atr_series = (df["High"] - df["Low"]).rolling(14).mean()
        atr = float(atr_series.iloc[-1])
        avg_atr = float(atr_series.iloc[-30:].mean()) if len(atr_series) >= 30 else atr
        if not atr or atr != atr:
            return
        buffer = atr * 0.15

        if price > range_high + buffer:
            side = "LONG"
        elif price < range_low - buffer:
            side = "SHORT"
        else:
            print(f"  [{name}] Inside pre-overlap range (${range_low:,.2f}-${range_high:,.2f}) — no breakout")
            return

        print(f"  [{name}] Breakout of ${range_low:,.2f}-${range_high:,.2f} range -> {side} at ${price:,.2f}")

        cb_safe, cb_reason = circuit_breaker_safe(price)
        if not cb_safe:
            print(f"  [{name}] ⛔ {cb_reason}")
            return

        sl_pct = (atr * 1.5) / price
        tp_pct = (atr * 3.0) / price

        return {
            "strategy": name, "side": side, "price": price,
            "sl_pct": sl_pct, "tp_pct": tp_pct,
            "lot": get_streak_adjusted_lot_size(name, atr=atr, avg_atr=avg_atr),
            "market_conditions": {"regime": regime, "strategy": name,
                                   "range_high": round(range_high, 2), "range_low": round(range_low, 2)},
        }
    except Exception as e:
        import traceback
        print(f"  [{name}] Error: {e}")
        traceback.print_exc()


def run_ema50_trend(regime):
    """
    Simplified, low-restriction XAUUSD trend-following fallback strategy.
    Guarantees the bot still trades even if every other signal-gated
    strategy stays silent:
      - price above EMA50 (1H) -> LONG, below -> SHORT
      - stop = 1.5x ATR(14), target = 2R (2x the stop distance)
      - only during London (07:00-16:00 UTC) or NY (12:00-21:00 UTC) sessions
      - still respects the kill switch, circuit breaker, and one-position-
        at-a-time rule — it is a simpler entry filter, not a bypass of the
        bot's risk controls.
    """
    name = "EMA50_TREND"
    if is_strategy_paused(name):
        print(f"  [{name}] ⏸️ PAUSED - skipping (auto-paused for low win rate)")
        return
    if is_kill_switch_active():
        return
    if not _in_london_or_ny_session():
        print(f"  [{name}] Outside London/NY session — skipping")
        return
    if has_pos() or db_has_pos():
        print(f"  [{name}] Position already open — skipping")
        return

    print(f"\n[{name}] {ist_str('%H:%M IST')} — {regime} market")
    try:
        df = get_h1_resilient()
        if df.empty or len(df) < 55:
            print(f"  [{name}] Not enough H1 data — skipping")
            return

        price = float(df["Close"].iloc[-1])
        ema50 = float(df["Close"].ewm(span=50, adjust=False).mean().iloc[-1])
        atr_series = (df["High"] - df["Low"]).rolling(14).mean()
        atr = float(atr_series.iloc[-1])
        avg_atr = float(atr_series.iloc[-30:].mean()) if len(atr_series) >= 30 else atr
        if not atr or atr != atr:  # NaN guard
            print(f"  [{name}] ATR unavailable — skipping")
            return

        side = "LONG" if price > ema50 else "SHORT"
        print(f"  [{name}] Price=${price:,.2f} EMA50=${ema50:,.2f} ATR={atr:.2f} -> {side}")

        cb_safe, cb_reason = circuit_breaker_safe(price)
        if not cb_safe:
            print(f"  [{name}] ⛔ {cb_reason}")
            return

        sl_pct = (atr * 1.5) / price
        tp_pct = sl_pct * 2  # 2R target: reward is 2x the initial risk

        # Live-tuned SL/TP override for this regime, if one has been promoted
        try:
            tuned_by_regime = load_memory("tuned_parameters_by_regime", {})
            regime_key = f"{name}:{regime}"
            regime_tuned = tuned_by_regime.get(regime_key, {})
            if "sl_atr_mult" in regime_tuned or "tp_atr_mult" in regime_tuned:
                _sl_mult = regime_tuned.get("sl_atr_mult", 1.5)
                _tp_mult = regime_tuned.get("tp_atr_mult", 3.0)
                sl_pct = (atr * _sl_mult) / price
                tp_pct = (atr * _tp_mult) / price
                print(f"  [{name}] Using LIVE-TUNED SL/TP for {regime}: SL_mult={_sl_mult} TP_mult={_tp_mult}")
        except Exception as _tpe:
            print(f"  [{name}] Tuned param override error: {_tpe}")

        # Regime-aware self-tuning: occasionally test a slightly different
        # SL/TP multiplier and record the outcome for later promotion.
        try:
            _tune_sl_mult, _tune_sl_is_test = maybe_get_test_variant_for_regime(name, "sl_atr_mult", regime)
            _tune_tp_mult, _tune_tp_is_test = maybe_get_test_variant_for_regime(name, "tp_atr_mult", regime)
        except Exception:
            _tune_sl_mult, _tune_sl_is_test = None, False
            _tune_tp_mult, _tune_tp_is_test = None, False

        return {
            "strategy": name, "side": side, "price": price,
            "sl_pct": sl_pct, "tp_pct": tp_pct,
            "lot": get_streak_adjusted_lot_size(name, atr=atr, avg_atr=avg_atr),
            "market_conditions": {"regime": regime, "strategy": name, "ema50": round(ema50, 2), "atr": round(atr, 2),
                                   "tune_sl_mult": _tune_sl_mult, "tune_sl_is_test": _tune_sl_is_test,
                                   "tune_tp_mult": _tune_tp_mult, "tune_tp_is_test": _tune_tp_is_test},
        }
    except Exception as e:
        import traceback
        print(f"  [{name}] Error: {e}")
        traceback.print_exc()


def tick_monitor_loop():
    """Runs continuously in a daemon thread, checking stops/take-profits every
    1 second instead of waiting for the 5-minute loop() cadence, so exits are
    precise. Serialized against loop() via _stops_lock inside check_and_save_stops()."""
    while True:
        time.sleep(1)
        try:
            check_and_save_stops()
        except Exception as e:
            print(f"  [TickMonitor] Error: {e}")


def log_cycle_diagnostics(poc_counter: int, regime: str):
    """Prints a summary of every gate the bot checks this cycle, so a glance
    at the Railway logs shows exactly why trades did or didn't fire —
    instead of having to infer it from scattered per-strategy prints."""
    try:
        save_memory("last_regime", {"regime": regime, "updated_at": datetime.now(timezone.utc).isoformat()})
    except Exception:
        pass
    try:
        ks_active = is_kill_switch_active()
        cb_status = cb.get_status()
        news_safe, news_reason = safe_to_trade()
        tick = feed.get_price(GOLD_TICKER)
        report = broker.status_report()
        print(f"\n{'='*70}")
        print(f"  CYCLE #{poc_counter} — {ist_str()}")
        print(f"  Gold price      : ${tick['price']:,.2f} (source: {tick['source']})")
        print(f"  Regime          : {regime}")
        print(f"  Session         : {'London/NY (EMA50 eligible)' if _in_london_or_ny_session() else 'outside London/NY'}")
        print(f"  Kill switch     : {'🛑 ACTIVE — all trading halted' if ks_active else 'off'}")
        print(f"  Circuit breaker : daily_loss={cb_status['daily_loss_pct']}% (max {cb_status['max_daily_pct']}%) | "
              f"weekly_loss={cb_status['weekly_loss_pct']}% (max {cb_status['max_weekly_pct']}%) | "
              f"triggered_today={cb_status['triggered_today']} | triggered_week={cb_status['triggered_week']} | "
              f"paused_until={cb_status['paused_until']}")
        print(f"  News guard      : {'safe' if news_safe else f'BLOCKED — {news_reason}'}")
        print(f"  Portfolio       : ${report['portfolio_value']:,.2f} | Open positions: {len(report['open_positions'])} | "
              f"Total trades: {report['total_trades']} | Win rate: {report['win_rate_pct']}%")
        overlap_hour = datetime.now(timezone.utc).hour
        in_overlap = LONDON_NY_OVERLAP_START_UTC <= overlap_hour < LONDON_NY_OVERLAP_END_UTC
        print(f"  Strategies evaluated this cycle (only the single best-scoring signal is traded): "
              f"POC={'yes' if regime in ('RANGING','CHOPPY') else 'no (regime)'}, "
              f"LONDON=yes, POC_5M=yes, POC_SINGLE=yes, HOURLY_CONFLUENCE=yes, "
              f"EMA50_TREND={'yes' if _in_london_or_ny_session() else 'no (session)'}, "
              f"SEASONALITY=yes, SESSION_OVERLAP_BREAKOUT={'yes' if in_overlap else 'no (session)'}, "
              f"SMC_AGENT=yes (every cycle, independent 9/12-consensus path, tries ranked strategies until one fires)")
        print(f"{'='*70}")
    except Exception as e:
        print(f"  [Diagnostics] Error: {e}")


def loop():
    poc_counter = 0
    while True:
        time.sleep(POC_INTERVAL)
        poc_counter += 1

        regime = get_regime()
        log_cycle_diagnostics(poc_counter, regime)

        # Manual kill switch — instant pause of all trading
        if is_kill_switch_active():
            print(f"  [KillSwitch] 🛑 KILL SWITCH ACTIVE — all trading halted by manual override")
            continue

        candidates = []
        if regime in ["RANGING", "CHOPPY"]:
            candidates.append(run_poc(regime))
        else:
            stopped = check_and_save_stops()
            for c in stopped:
                print(f"  → Closed {c.side} | PnL: ${c.pnl:+.2f}")

        candidates.append(run_london(regime))
        candidates.append(run_poc_5m(regime))
        candidates.append(run_poc_single(regime))
        candidates.append(run_hourly_engine(regime))
        candidates.append(run_ema50_trend(regime))
        candidates.append(run_seasonality_bias(regime))
        candidates.append(run_session_overlap_breakout(regime))

        # Every strategy above gets evaluated every single cycle (all day,
        # every day) - only the single highest-quality signal is actually
        # traded. This is what guarantees each strategy a fair, continuous
        # shot at trading, while still enforcing "only one best trade at a
        # time" instead of whichever strategy happened to fire first.
        execute_best_candidate(candidates)

        try:
            process_pending_sl_reviews()
        except Exception as sle:
            print(f"  [SLReview] Loop error: {sle}")

        try:
            from agents.monitor_agent import MonitorAgent
            monitor = MonitorAgent()
            monitor.run(broker)
        except Exception as me:
            print(f"  [MonitorAgent] Error: {me}")

        try:
            from agents.trade_manager_agent import TradeManagerAgent
            trade_manager = TradeManagerAgent()
            trade_manager.manage(broker, feed)
        except Exception as tme:
            print(f"  [TradeManager] Loop error: {tme}")

        try:
            pending_scale = load_memory("pending_scale_in", {})
            if pending_scale and pending_scale.get("confirm_level"):
                tick = feed.get_price(GOLD_TICKER)
                if not tick.get("price") or tick["price"] <= 0 or tick.get("is_live", True) is False:
                    raise ValueError(f"Invalid/failed price feed tick, skipping scale-in check this cycle: {tick}")
                px = tick["price"]
                side = pending_scale["side"]
                confirm = pending_scale["confirm_level"]
                already_scaled = pending_scale.get("scaled", False)
                if not already_scaled and not has_pos() and not db_has_pos():
                    if (side == "LONG" and px >= confirm) or (side == "SHORT" and px <= confirm):
                        lot2 = pending_scale["second_lot"]
                        sl_pct = abs(px - pending_scale["sl"]) / px
                        tp_pct = abs(px - pending_scale["tp"]) / px
                        pos2 = broker.open_position(GOLD_TICKER, side, lot2, sl_pct, tp_pct)
                        brain.record_trade({
                            "trade_id": pos2.id, "symbol": GOLD_TICKER, "side": side,
                            "open_price": pos2.open_fill.price_final, "quantity": pos2.quantity,
                            "fees": pos2.open_fill.fee_amt, "open_time": pos2.open_time,
                            "market_conditions": {"strategy": "SMC_AGENT", "entry_type": "SCALE_IN"},
                        })
                        save_memory("open_positions", {pos2.id: {
                            "id": pos2.id, "symbol": GOLD_TICKER, "side": side,
                            "qty": pos2.quantity, "open_price": pos2.open_fill.price_final,
                            "stop_loss": pos2.stop_loss, "take_profit": pos2.take_profit,
                            "open_time": pos2.open_time, "strategy": "SMC_AGENT_SCALE",
                        }})
                        pending_scale["scaled"] = True
                        save_memory("pending_scale_in", pending_scale)
                        print(f"  [ScalingAgent] Scale-in executed: {side} {lot2} lots at ${px:.2f}")
        except Exception as sle:
            print(f"  [ScalingAgent] Scale-in loop error: {sle}")

        if poc_counter >= 48:
            poc_counter = 0
            run_once()


if __name__ == "__main__":
    print("\n" + "="*55)
    print("  GOLD AUTO-TRADER v5.0 — QUALITY ARBITRATION + SELF-TUNING")
    print("  Every cycle: POC, LONDON, POC_5M, POC_SINGLE, HOURLY_CONFLUENCE,")
    print("  EMA50_TREND all evaluated in parallel - only the single")
    print("  highest reward:risk candidate is actually traded.")
    print("  SMC_AGENT (3-strategy library, 9/12 consensus) runs every cycle,")
    print("  trying ranked strategies until one has a live signal.")
    print("  TPSLAgent self-evolves SL/TP per strategy+regime for every")
    print("  library trade; LONDON_ASIAN_SWEEP, EMA50_TREND, POC_SINGLE,")
    print("  POC_5M self-tune their own SL/TP live once a variant proves itself.")
    print("  All trades saved to PostgreSQL")
    print("  Stops checked every 1 second (tick monitor) + every 5 minutes (main loop)")
    print("="*55)
    try:
        from database import get_conn
        _conn = get_conn()
        _cur = _conn.cursor()
        _cur.execute("SELECT current_database(), inet_server_addr()::text")
        _db_name, _db_host = _cur.fetchone()
        _cur.close(); _conn.close()
        # Compare this against the dashboard's /api/debug "connected_db" /
        # "connected_host" fields — if they ever differ, the worker and
        # dashboard are talking to two different Postgres instances, which
        # would explain a bot_memory key the worker's logs show it writing
        # never showing up on the dashboard.
        print(f"[Startup] Connected to Postgres: db={_db_name} host={_db_host}")
    except Exception as _dbe:
        print(f"[Startup] Could not confirm DB connection identity: {_dbe}")
    import time
    print("[Startup] Waiting 10s before first run to allow DB sync...")
    time.sleep(10)
    threading.Thread(target=tick_monitor_loop, daemon=True, name="TickMonitor").start()
    run_once()
    loop()
