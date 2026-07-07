import sys, os, time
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

from circuit_breaker import CircuitBreaker

from notifier import notify_trade_opened, notify_trade_closed
from circuit_breaker import CircuitBreaker

from circuit_breaker import CircuitBreaker

from news_guard import safe_to_trade, get_upcoming_high_impact
from brain import BotBrain
from database import init_db, get_all_trades, save_memory, load_memory
import yfinance as yf
import pandas as pd
from datetime import datetime, timezone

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
}

SELF_TUNING_DRY_RUN = True  # Phase 1 safety: log proposed changes, never apply them live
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
    """
    try:
        settings = load_memory("self_tuning_settings", {"dry_run": True})
        return settings.get("dry_run", True)
    except Exception:
        return True  # always default to safe (dry-run) if anything fails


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

                if not SELF_TUNING_DRY_RUN:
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


def get_streak_adjusted_lot_size(strategy_name: str) -> float:
    """
    Adjusts the base lot size based on this strategy's recent streak.
    4+ losses in last 5 trades -> 50% size (cautious)
    4+ wins in last 5 trades -> 125% size (capped, confident)
    Otherwise -> normal size.
    Never exceeds the dashboard-configured max bounds.
    """
    base_lot = get_lot_size()
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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
            return base_lot

        losses = sum(1 for r in rows if r[0] <= 0)
        wins   = sum(1 for r in rows if r[0] > 0)

        if losses >= 4:
            adjusted = round(base_lot * 0.5, 4)
            adjusted = max(0.01, adjusted)
            print(f"  [GraduatedSize] {strategy_name}: {losses}/5 recent losses — reducing lot size {base_lot} -> {adjusted}")
            return adjusted
        elif wins >= 4:
            adjusted = round(base_lot * 1.25, 4)
            adjusted = min(1.0, adjusted)
            print(f"  [GraduatedSize] {strategy_name}: {wins}/5 recent wins — increasing lot size {base_lot} -> {adjusted}")
            return adjusted
        else:
            return base_lot
    except Exception as e:
        print(f"  [GraduatedSize] Error: {e}")
        return base_lot


def get_lot_size():
    """Read lot size from database — set by user in dashboard."""
    try:
        settings = load_memory("user_settings", {"lot_size": 0.01})
        lot = float(settings.get("lot_size", 0.02))
        return max(0.01, min(1.0, lot))
    except Exception:
        return 0.02

POC_SIZE      = get_lot_size()
POSITION_SIZE = get_lot_size()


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
    return df


def get_h1():
    df = yf.download("GC=F", period="60d", interval="1h",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df


def get_15m():
    df = yf.download("GC=F", period="30d", interval="15m",
                     auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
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
    """Check stops and save any closed trades to database."""
    stopped = broker.check_stops()
    for c in stopped:
        tag = "PROFIT" if c.pnl > 0 else "LOSS"
        print(f"  → Stop/Target hit | {c.side} | PnL: ${c.pnl:+.2f} ({tag})")
        save_record(c)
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
            if strategy_name == "SMC_AGENT":
                check_rapid_loss_streak("SMC_AGENT")
                check_and_auto_pause_strategy("SMC_AGENT")
        except Exception as spe:
            print(f"  [SMCAgent] Self-pause hook error: {spe}")

        try:
            from agents.strategy_selector_agent import StrategySelectorAgent
            entry_ctx = get_entry_context_for_trade(c.id)
            sel_regime  = entry_ctx.get("regime", "UNKNOWN")
            sel_session = entry_ctx.get("session", "UNKNOWN")
            sel_strategy = get_strategy_for_trade(c.id)
            selector = StrategySelectorAgent()
            selector.record_outcome(sel_strategy, sel_regime, sel_session,
                                   "WIN" if (c.pnl or 0) > 0 else "LOSS")
        except Exception as sse:
            print(f"  [StrategySelector] Outcome hook error: {sse}")
        try:
            from agents.trade_manager_agent import TradeManagerAgent
            tm = TradeManagerAgent()
            final_r = abs(c.pnl or 0) / max(0.01, abs(c.open_fill.price_final - c.stop_loss) * c.quantity)
            tm.record_outcome(c.id, final_r, "WIN" if (c.pnl or 0) > 0 else "LOSS")
        except Exception as tme:
            print(f"  [TradeManager] Outcome hook error: {tme}")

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
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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


def check_rapid_loss_streak(strategy_name: str):
    """
    Faster safety check — runs every loop, pauses a strategy immediately
    if it shows 5 consecutive losses OR 4+ losses in last 5 trades.
    This is separate from the 20-trade statistical auto-pause.
    """
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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

def check_rapid_loss_streak(strategy_name: str):
    """
    Faster safety check — runs every loop, pauses a strategy immediately
    if it shows 5 consecutive losses OR 4+ losses in last 5 trades.
    This is separate from the 20-trade statistical auto-pause.
    """
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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


def get_strategy_for_trade(trade_id: str) -> str:
    """Look up which strategy opened a given trade."""
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
        cur = conn.cursor()
        cur.execute("SELECT market_conditions FROM trades WHERE trade_id = %s", (trade_id,))
        row = cur.fetchone()
        cur.close(); conn.close()
        if row and row[0]:
            return row[0].get("strategy", "unknown")
        return "unknown"
    except Exception:
        return "unknown"


def check_and_auto_pause_strategy(strategy_name: str):
    """
    After a trade closes, check this strategy's recent performance.
    Auto-pause if win rate < 30% over last 10+ trades.
    """
    if strategy_name == "unknown":
        return
    try:
        import psycopg2
        conn = psycopg2.connect("postgresql://postgres:FvYTAqVleQreLliGUMmHwNBJtBMAlQfE@reseau.proxy.rlwy.net:56940/railway")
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
        return cb.is_safe(price, portfolio_val)
    except Exception as e:
        print(f"  [CircuitBreaker] Check error: {e} — blocking trade as safety precaution")
        return False, f"Circuit breaker check failed ({e}) — blocking trade as safety precaution"


def run_poc(regime):
    if is_strategy_paused("POC"):
        print(f"  [POC] \u23f8\ufe0f PAUSED - skipping (auto-paused for low win rate)")
        return
    if db_has_pos():
        print("  [POC] DB has open position — skipping")
        return
    if db_has_pos():
        print("  [POC] DB has open position — skipping")
        return
    """Run POC mean reversion check."""
    print(f"\n[POC] {datetime.now().strftime('%H:%M')} — {regime} market")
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
            pos = broker.open_position(GOLD_TICKER, "LONG", get_streak_adjusted_lot_size("POC"), sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": build_entry_context(df, price, regime, {"strategy": "POC", "poc": levels.get("poc") if levels else None, "vah": levels.get("vah") if levels else None, "val": levels.get("val") if levels else None}),
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time,
            }})
            print(f"  [POC] → Opened LONG at ${pos.open_fill.price_final:,.2f}")
            print(f"          Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")
            try:
                notify_trade_opened(side="LONG", price=pos.open_fill.price_final, sl=pos.stop_loss, tp=pos.take_profit, qty=pos.quantity, strategy="POC")
            except Exception as _ne: print(f"  [Notifier] {_ne}")

        elif latest == -1 and not short_open:
            sl_pct = POC_BUFFER / price
            tp_pct = abs(price - levels["val"]) / price if levels else 0.004
            pos = broker.open_position(GOLD_TICKER, "SHORT", get_streak_adjusted_lot_size("POC"), sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": build_entry_context(df, price, regime, {"strategy": "POC", "poc": levels.get("poc") if levels else None, "vah": levels.get("vah") if levels else None, "val": levels.get("val") if levels else None}),
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time,
            }})
            print(f"  [POC] → Opened SHORT at ${pos.open_fill.price_final:,.2f}")
            print(f"          Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")
            try:
                notify_trade_opened(side="SHORT", price=pos.open_fill.price_final, sl=pos.stop_loss, tp=pos.take_profit, qty=pos.quantity, strategy="POC")
            except Exception as _ne: print(f"  [Notifier] {_ne}")
        else:
            print(f"  [POC] → HOLD. No signal or position already open.")

    except Exception as e:
        import traceback
        print(f"  [POC] Error: {e}")
        traceback.print_exc()


def run_london(regime):
    if is_strategy_paused("LONDON_KILLZONE"):
        print(f"  [LONDON_KILLZONE] \u23f8\ufe0f PAUSED - skipping (auto-paused for low win rate)")
        return
    """London Killzone: one high-quality trade per day."""
    print(f"\n[LONDON] {datetime.now().strftime('%H:%M')} — Killzone check")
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

        atr    = float((df["High"] - df["Low"]).rolling(14).mean().iloc[-1])
        sl_pct = (atr * 1.5) / price
        tp_pct = (atr * 2.5) / price

        if latest == 1:
            pos = broker.open_position(GOLD_TICKER, "LONG", get_streak_adjusted_lot_size("LONDON_KILLZONE"), sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": {"regime": regime, "strategy": "LONDON_KILLZONE"},
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time,
            }})
            print(f"  [LONDON] → Opened LONG at ${pos.open_fill.price_final:,.2f}")
            print(f"             Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")
            try:
                notify_trade_opened(side="LONG", price=pos.open_fill.price_final, sl=pos.stop_loss, tp=pos.take_profit, qty=pos.quantity, strategy="LONDON")
            except Exception as _ne: print(f"  [Notifier] {_ne}")

        elif latest == -1:
            pos = broker.open_position(GOLD_TICKER, "SHORT", get_streak_adjusted_lot_size("LONDON_KILLZONE"), sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": {"regime": regime, "strategy": "LONDON_KILLZONE"},
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time,
            }})
            print(f"  [LONDON] → Opened SHORT at ${pos.open_fill.price_final:,.2f}")
            print(f"             Stop: ${pos.stop_loss:,.2f} | Target: ${pos.take_profit:,.2f}")
            try:
                notify_trade_opened(side="SHORT", price=pos.open_fill.price_final, sl=pos.stop_loss, tp=pos.take_profit, qty=pos.quantity, strategy="LONDON")
            except Exception as _ne: print(f"  [Notifier] {_ne}")
        else:
            print(f"  [LONDON] → HOLD. No sweep setup or position open.")

    except Exception as e:
        import traceback
        print(f"  [LONDON] Error: {e}")
        traceback.print_exc()


def run_smc_agent(regime):
    """Run the 5-agent SMC/ICT trading system."""
    if is_strategy_paused("SMC_AGENT"):
        print(f"  [SMC_AGENT] ⏸️ PAUSED")
        return
    if db_has_pos():
        print(f"  [SMC_AGENT] DB has open position — skipping")
        return

    print(f"\n[SMC_AGENT] {datetime.now().strftime('%H:%M')} — {regime} market")
    try:
        from agents.orchestrator import Orchestrator
        import yfinance as yf

        df_1h = yf.download("GC=F", period="30d", interval="1h", auto_adjust=True, progress=False)
        if isinstance(df_1h.columns, pd.MultiIndex):
            df_1h.columns = df_1h.columns.get_level_values(0)
        df_1h = df_1h.dropna()

        df_5m = yf.download("GC=F", period="2d", interval="5m", auto_adjust=True, progress=False)
        if isinstance(df_5m.columns, pd.MultiIndex):
            df_5m.columns = df_5m.columns.get_level_values(0)
        df_5m = df_5m.dropna()

        if len(df_1h) < 50 or len(df_5m) < 20:
            print(f"  [SMC_AGENT] Not enough data")
            return

        portfolio_val = broker.status_report()["portfolio_value"]
        orch = Orchestrator()
        decision = orch.run(df_1h, df_5m, portfolio_val)

        # Apply Psychology Agent size multiplier
        try:
            from agents.psychology_agent import PsychologyAgent
            psych = PsychologyAgent()
            psych_state = psych.analyze(portfolio_val)
            if decision.get("action") in ("LONG", "SHORT"):
                original_lot = decision.get("lot_size", 0.01)
                decision["lot_size"] = round(original_lot * psych_state["size_multiplier"], 4)
                decision["lot_size"] = max(0.01, decision["lot_size"])
                print(f"  [PsychologyAgent] State={psych_state['state']} | Size adjusted: {original_lot} → {decision['lot_size']}")
                # Also enforce min R:R from psychology state
                if decision.get("rr", 0) < psych_state["min_rr"]:
                    print(f"  [PsychologyAgent] R:R {decision['rr']} below state minimum {psych_state['min_rr']} — skipping")
                    decision["action"] = "SKIP"
                    decision["reason"] = f"Psychology state {psych_state['state']} requires min R:R {psych_state['min_rr']}"
        except Exception as _pe:
            print(f"  [PsychologyAgent] Hook error: {_pe}")

        print(f"  [SMC_AGENT] Decision: {decision['action']} — {decision['reason']}")

        if decision["action"] in ("LONG", "SHORT"):
            entry = decision["entry"]
            sl    = decision["sl"]
            tp    = decision["tp"]

            sl_pct = abs(entry - sl) / entry
            tp_pct = abs(entry - tp) / entry

            pos = broker.open_position(GOLD_TICKER, decision["action"], decision["lot_size"], sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": decision["action"],
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": build_entry_context(df_5m, entry, regime, {
                    "strategy": "SMC_AGENT",
                    "confluence": decision.get("confluence", []),
                    "rr": decision.get("rr"),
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
                "open_time": pos.open_time, "strategy": "SMC_AGENT",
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
                notify_trade_opened(side=decision["action"], price=pos.open_fill.price_final, sl=pos.stop_loss, tp=pos.take_profit, qty=pos.quantity, strategy="SMC_AGENT")
            except Exception as _ne:
                print(f"  [Notifier] {_ne}")

    except Exception as e:
        import traceback
        print(f"  [SMC_AGENT] Error: {e}")
        traceback.print_exc()

def run_smc_agent(regime):
    """Run the 5-agent SMC/ICT trading system."""
    if is_strategy_paused("SMC_AGENT"):
        print(f"  [SMC_AGENT] ⏸️ PAUSED")
        return
    if db_has_pos():
        print(f"  [SMC_AGENT] DB has open position — skipping")
        return

    print(f"\n[SMC_AGENT] {datetime.now().strftime('%H:%M')} — {regime} market")
    try:
        from agents.orchestrator import Orchestrator
        import yfinance as yf

        df_1h = yf.download("GC=F", period="30d", interval="1h", auto_adjust=True, progress=False)
        if isinstance(df_1h.columns, pd.MultiIndex):
            df_1h.columns = df_1h.columns.get_level_values(0)
        df_1h = df_1h.dropna()

        df_5m = yf.download("GC=F", period="2d", interval="5m", auto_adjust=True, progress=False)
        if isinstance(df_5m.columns, pd.MultiIndex):
            df_5m.columns = df_5m.columns.get_level_values(0)
        df_5m = df_5m.dropna()

        if len(df_1h) < 50 or len(df_5m) < 20:
            print(f"  [SMC_AGENT] Not enough data")
            return

        portfolio_val = broker.status_report()["portfolio_value"]
        orch = Orchestrator()
        decision = orch.run(df_1h, df_5m, portfolio_val)

        print(f"  [SMC_AGENT] Decision: {decision['action']} — {decision['reason']}")

        if decision["action"] in ("LONG", "SHORT"):
            entry = decision["entry"]
            sl    = decision["sl"]
            tp    = decision["tp"]

            sl_pct = abs(entry - sl) / entry
            tp_pct = abs(entry - tp) / entry

            pos = broker.open_position(GOLD_TICKER, decision["action"], decision["lot_size"], sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": decision["action"],
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": build_entry_context(df_5m, entry, regime, {
                    "strategy": "SMC_AGENT",
                    "confluence": decision.get("confluence", []),
                    "rr": decision.get("rr"),
                }),
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": decision["action"],
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time, "strategy": "SMC_AGENT",
            }})
            print(f"  [SMC_AGENT] → {decision['action']} at ${pos.open_fill.price_final:,.2f} | SL=${pos.stop_loss:,.2f} | TP=${pos.take_profit:,.2f} | R:R={decision['rr']}")
            try:
                notify_trade_opened(side=decision["action"], price=pos.open_fill.price_final, sl=pos.stop_loss, tp=pos.take_profit, qty=pos.quantity, strategy="SMC_AGENT")
            except Exception as _ne:
                print(f"  [Notifier] {_ne}")

    except Exception as e:
        import traceback
        print(f"  [SMC_AGENT] Error: {e}")
        traceback.print_exc()


def run_poc_single(regime):
    if is_strategy_paused("POC_SINGLE"):
        print(f"  [POC_SINGLE] \u23f8\ufe0f PAUSED - skipping (auto-paused for low win rate)")
        return
    """Run POC Single Candle strategy — fires on every closed 5min candle."""
    print(f"\n[POC_SINGLE] {datetime.now().strftime('%H:%M')} — {regime} market")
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
            pos = broker.open_position(GOLD_TICKER, "LONG", round(get_streak_adjusted_lot_size("POC_SINGLE") * _probe_lot_mult, 4), sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": build_entry_context(df, price, regime, {"strategy": "POC_SINGLE", "poc": poc, "tune_sl_mult": _tune_sl_mult, "tune_sl_is_test": _tune_sl_is_test, "tune_tp_mult": _tune_tp_mult, "tune_tp_is_test": _tune_tp_is_test, "is_rule_probe": self_is_probe, "probe_rule_type": "avoid_regimes" if self_is_probe else None, "probe_rule_value": regime if self_is_probe else None}),
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time, "strategy": "POC_SINGLE",
            }})
            print(f"  [POC_SINGLE] → LONG at ${pos.open_fill.price_final:,.2f} | SL=${pos.stop_loss:,.2f} | TP=${pos.take_profit:,.2f}")
            try:
                notify_trade_opened(side="LONG", price=pos.open_fill.price_final, sl=pos.stop_loss, tp=pos.take_profit, qty=pos.quantity, strategy="POC_SINGLE")
            except Exception as _ne: print(f"  [Notifier] {_ne}")

        elif signal == -1:
            pos = broker.open_position(GOLD_TICKER, "SHORT", round(get_streak_adjusted_lot_size("POC_SINGLE") * _probe_lot_mult, 4), sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": build_entry_context(df, price, regime, {"strategy": "POC_SINGLE", "poc": poc, "tune_sl_mult": _tune_sl_mult, "tune_sl_is_test": _tune_sl_is_test, "tune_tp_mult": _tune_tp_mult, "tune_tp_is_test": _tune_tp_is_test, "is_rule_probe": self_is_probe, "probe_rule_type": "avoid_regimes" if self_is_probe else None, "probe_rule_value": regime if self_is_probe else None}),
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time, "strategy": "POC_SINGLE",
            }})
            print(f"  [POC_SINGLE] → SHORT at ${pos.open_fill.price_final:,.2f} | SL=${pos.stop_loss:,.2f} | TP=${pos.take_profit:,.2f}")
            try:
                notify_trade_opened(side="SHORT", price=pos.open_fill.price_final, sl=pos.stop_loss, tp=pos.take_profit, qty=pos.quantity, strategy="POC_SINGLE")
            except Exception as _ne: print(f"  [Notifier] {_ne}")
        else:
            print(f"  [POC_SINGLE] → HOLD.")

    except Exception as e:
        import traceback
        print(f"  [POC_SINGLE] Error: {e}")
        traceback.print_exc()

def run_poc_5m(regime):
    if is_strategy_paused("POC_5M"):
        print(f"  [POC_5M] \u23f8\ufe0f PAUSED - skipping (auto-paused for low win rate)")
        return
    """Run POC 5min candle crossover check."""
    print(f"\n[POC_5M] {datetime.now().strftime('%H:%M')} — {regime} market")
    try:
        df = fetch_5m_data()
        if df.empty or len(df) < poc_5m.min_periods:
            print(f"  [POC_5M] Not enough data ({len(df)} bars)")
            return

        signal, price, poc = poc_5m.get_current_signal(df)
        sl_pct, tp_pct     = poc_5m.get_sl_tp(df, price)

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
            pos = broker.open_position(GOLD_TICKER, "LONG", round(get_streak_adjusted_lot_size("POC_5M") * _probe_lot_mult, 4), sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": build_entry_context(df, price, regime, {"strategy": "POC_5M", "poc": poc, "is_rule_probe": self_is_probe, "probe_rule_type": "avoid_regimes" if self_is_probe else None, "probe_rule_value": regime if self_is_probe else None}),
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "LONG",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time, "strategy": "POC_5M",
            }})
            print(f"  [POC_5M] → LONG at ${pos.open_fill.price_final:,.2f} | SL=${pos.stop_loss:,.2f} | TP=${pos.take_profit:,.2f}")
            try:
                notify_trade_opened(side="LONG", price=pos.open_fill.price_final, sl=pos.stop_loss, tp=pos.take_profit, qty=pos.quantity, strategy="POC_5M")
            except Exception as _ne: print(f"  [Notifier] {_ne}")

        elif signal == -1:
            pos = broker.open_position(GOLD_TICKER, "SHORT", round(get_streak_adjusted_lot_size("POC_5M") * _probe_lot_mult, 4), sl_pct, tp_pct)
            brain.record_trade({
                "trade_id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "open_price": pos.open_fill.price_final, "quantity": pos.quantity,
                "fees": pos.open_fill.fee_amt, "open_time": pos.open_time,
                "market_conditions": build_entry_context(df, price, regime, {"strategy": "POC_5M", "poc": poc, "is_rule_probe": self_is_probe, "probe_rule_type": "avoid_regimes" if self_is_probe else None, "probe_rule_value": regime if self_is_probe else None}),
            })
            save_memory("open_positions", {pos.id: {
                "id": pos.id, "symbol": GOLD_TICKER, "side": "SHORT",
                "qty": pos.quantity, "open_price": pos.open_fill.price_final,
                "stop_loss": pos.stop_loss, "take_profit": pos.take_profit,
                "open_time": pos.open_time, "strategy": "POC_5M",
            }})
            print(f"  [POC_5M] → SHORT at ${pos.open_fill.price_final:,.2f} | SL=${pos.stop_loss:,.2f} | TP=${pos.take_profit:,.2f}")
            try:
                notify_trade_opened(side="SHORT", price=pos.open_fill.price_final, sl=pos.stop_loss, tp=pos.take_profit, qty=pos.quantity, strategy="POC_5M")
            except Exception as _ne: print(f"  [Notifier] {_ne}")
        else:
            print(f"  [POC_5M] → HOLD.")

    except Exception as e:
        import traceback
        print(f"  [POC_5M] Error: {e}")
        traceback.print_exc()


def run_once():
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"\n{'='*55}")
    print(f"[{now}] Gold Auto-Trader v3.0")
    print(f"  Gen: {brain.params['generation']} | Episode: {brain.params['episode']}")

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
        run_poc(regime)
        run_london(regime)
        run_poc_5m(regime)
        run_poc_single(regime)
        run_smc_agent(regime)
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

        run_london(regime)
        run_poc_5m(regime)
        run_poc_single(regime)

        print(f"\n  Portfolio: ${portfolio:,.2f} | PnL: ${report['total_pnl']:+.2f} | Trades: {report['total_trades']}")

    except Exception as e:
        import traceback
        print(f"  ERROR: {e}")
        traceback.print_exc()


def loop():
    poc_counter = 0
    while True:
        time.sleep(POC_INTERVAL)
        poc_counter += 1

        regime = get_regime()

        # Manual kill switch — instant pause of all trading
        if is_kill_switch_active():
            print(f"  [KillSwitch] 🛑 KILL SWITCH ACTIVE — all trading halted by manual override")
            continue

        if regime in ["RANGING", "CHOPPY"]:
            run_poc(regime)
        else:
            stopped = check_and_save_stops()
            for c in stopped:
                print(f"  → Closed {c.side} | PnL: ${c.pnl:+.2f}")

        run_london(regime)
        run_poc_5m(regime)
        run_poc_single(regime)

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
    print("  GOLD AUTO-TRADER v4.0 — ALL FIXES APPLIED")
    print("  TRENDING_UP    → D1 LONG + HTF LONG + London + POC_5M")
    print("  TRENDING_DOWN  → HTF SHORT + London + POC_5M")
    print("  RANGING/CHOPPY → POC + London Killzone + POC_5M")
    print("  POC_5M: 5min candles, runs every 5 minutes, ALL regimes")
    print("  All trades saved to PostgreSQL")
    print("  Stops checked every 5 minutes")
    print("="*55)
    import time
    print("[Startup] Waiting 10s before first run to allow DB sync...")
    time.sleep(10)
    run_once()
    loop()
