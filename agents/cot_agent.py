"""
Agent 16 — Commitment of Traders (COT) Agent
Reads the CFTC's free weekly Commitment of Traders report for COMEX gold
futures. Large speculators (the report's "non-commercial" category) are
the closest free proxy available for real institutional/"smart money"
positioning - completely different in kind from every other agent in this
bot, which all read price action, news, or technical structure. If large
specs have been aggressively adding to net-long positions for several
weeks while price stalls or falls, that's a classic early accumulation
signal institutions leave behind well before it shows up on a price chart.

Data source: CFTC Socrata API (publicreporting.cftc.gov), dataset 6dca-aqww
(Legacy, Futures Only). Free, no API key, updated weekly (Fridays, for the
prior Tuesday's data) - so this is cached for a day rather than refetched
every cycle.
Self-evolving: learns which week-over-week positioning changes actually
predict wins, same pattern as every other agent in this bot.
"""
import requests
from datetime import datetime, timezone
from database import load_memory, save_memory

COT_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
GOLD_MARKET_NAME = "GOLD - COMMODITY EXCHANGE INC."
CACHE_SECONDS = 24 * 3600  # COT data only updates weekly - no reason to refetch every cycle


class COTAgent:
    name = "COT_AGENT"

    def analyze(self) -> dict:
        result = {"bias": "NEUTRAL", "net_position": 0, "net_change": 0,
                  "net_pct_of_oi": 0.0, "confidence": 0, "reason": "", "report_date": None}
        try:
            cached = self._get_cached()
            if cached:
                return cached

            params = {
                "market_and_exchange_names": GOLD_MARKET_NAME,
                "$order": "report_date_as_yyyy_mm_dd DESC",
                "$limit": 1,
            }
            resp = requests.get(COT_URL, params=params, timeout=15,
                                 headers={"Accept": "application/json"})
            if resp.status_code != 200:
                result["reason"] = f"CFTC API returned HTTP {resp.status_code} — not blocking, will retry next cycle"
                return result
            if not resp.text.strip():
                result["reason"] = "CFTC API returned an empty response — not blocking, will retry next cycle"
                return result
            try:
                data = resp.json()
            except ValueError as je:
                result["reason"] = f"CFTC API returned non-JSON response ({je}) — not blocking, will retry next cycle"
                return result
            if not data:
                result["reason"] = "No COT data returned — not blocking"
                return result

            row = data[0]
            long_pos  = int(row.get("noncomm_positions_long_all", 0))
            short_pos = int(row.get("noncomm_positions_short_all", 0))
            long_chg  = int(row.get("change_in_noncomm_long_all", 0))
            short_chg = int(row.get("change_in_noncomm_short_all", 0))
            open_int  = int(row.get("open_interest_all", 0) or 0)

            net_position = long_pos - short_pos
            net_change   = long_chg - short_chg
            net_pct      = (net_position / open_int * 100) if open_int else 0

            threshold = self._get_evolved_threshold()

            if net_change > threshold:
                result["bias"]   = "BULLISH"
                result["reason"] = f"Large speculators added {net_change:+,} net long contracts this week — smart money accumulating longs"
            elif net_change < -threshold:
                result["bias"]   = "BEARISH"
                result["reason"] = f"Large speculators added {abs(net_change):,} net short contracts this week — smart money accumulating shorts"
            else:
                result["reason"] = f"Large speculator positioning roughly flat this week ({net_change:+,} contracts)"

            result["net_position"]  = net_position
            result["net_change"]    = net_change
            result["net_pct_of_oi"] = round(net_pct, 1)
            result["confidence"]    = min(100, int(abs(net_change) / 100))
            result["report_date"]   = str(row.get("report_date_as_yyyy_mm_dd", ""))[:10]

            self._cache(result)
        except Exception as e:
            result["reason"] = f"COT check error: {e} — not blocking"
        return result

    def _get_cached(self):
        try:
            cached = load_memory("cot_agent_cache", None)
            if cached and cached.get("cached_at"):
                cached_at = datetime.fromisoformat(cached["cached_at"])
                if (datetime.now(timezone.utc) - cached_at).total_seconds() < CACHE_SECONDS:
                    return cached["data"]
        except Exception:
            pass
        return None

    def _cache(self, result: dict):
        try:
            save_memory("cot_agent_cache", {"data": result, "cached_at": datetime.now(timezone.utc).isoformat()})
        except Exception:
            pass

    def _get_evolved_threshold(self) -> float:
        try:
            memory = load_memory("cot_agent_evolution", {"threshold": 5000})
            return float(memory.get("threshold", 5000))
        except Exception:
            return 5000

    def evolve(self, net_change: float, bias: str, outcome: str):
        """Self-evolution: adjusts the net-change threshold based on which weekly swings actually predicted wins."""
        try:
            memory = load_memory("cot_agent_evolution", {"threshold": 5000, "samples": []})
            samples = memory.get("samples", [])
            samples.append({"net_change": net_change, "bias": bias, "outcome": outcome,
                             "time": datetime.now(timezone.utc).isoformat()})
            samples = samples[-100:]

            if len(samples) >= 20:
                threshold = memory["threshold"]
                strong = [s for s in samples if abs(s["net_change"]) >= threshold]
                weak   = [s for s in samples if abs(s["net_change"]) < threshold]
                if len(strong) >= 8 and len(weak) >= 8:
                    strong_win = sum(1 for s in strong if s["outcome"] == "WIN") / len(strong)
                    weak_win   = sum(1 for s in weak if s["outcome"] == "WIN") / len(weak)
                    old = memory["threshold"]
                    if strong_win > weak_win + 0.15:
                        memory["threshold"] = min(20000, memory["threshold"] + 1000)
                    elif weak_win > strong_win + 0.15:
                        memory["threshold"] = max(1000, memory["threshold"] - 1000)
                    if memory["threshold"] != old:
                        print(f"  [COTAgent] Self-evolved threshold: {old:,.0f} → {memory['threshold']:,.0f} contracts")

            memory["samples"] = samples
            save_memory("cot_agent_evolution", memory)
        except Exception as e:
            print(f"  [COTAgent] Evolution error: {e}")
