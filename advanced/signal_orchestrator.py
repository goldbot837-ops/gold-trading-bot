"""
Central Signal Orchestrator for GoldBot.

Single coordination layer bringing together:
- Market Data Contract (`advanced/data_contract.py`)
- Advanced Deterministic Scorer (`advanced/board.py` & `advanced/evidence.py`)
- Macro & Intermarket Layer (`advanced/macro.py`)
- Precision SMC & ICT Models (`advanced/ict.py`)
- Multi-Agent Adapter Consensus (`advanced/agent_adapter.py`)
- Fundamental & News Guard (`advanced/fundamentals.py`)
- LLM Qualitative Reasoning (`advanced/merge.py`)

Outputs ONE canonical SignalContract for referee & execution gateway processing.
"""

import logging
from datetime import datetime, timezone
from typing import Dict, Any, Tuple

from .data_contract import MarketDataContract
from .contract import SignalContract
from .agent_adapter import get_agent_consensus
from .macro import fetch_macro_context
from .ict import analyze_ict_precision
from .snapshot import build_indicator_snapshot
from .board import compute_board
from .fundamentals import fundamental_context

log = logging.getLogger(__name__)


def orchestrate_signal(symbol: str = "XAU/USD", chart_bytes: bytes = None) -> Tuple[SignalContract, Dict[str, Any]]:
    """Execute full Signal Orchestration and return (SignalContract, full_raw_result)."""
    # 1. Market Data & Data Integrity Contract
    from .market import get_market_context
    frames, warnings = get_market_context(symbol)
    data_contract = MarketDataContract.from_market_context(symbol, frames, warnings)

    # 2. Multi-Agent Consensus
    agent_res = get_agent_consensus(symbol)

    # 3. Macro & Intermarket Layer
    macro_snap = fetch_macro_context()

    # 4. Precision SMC & ICT Layer
    frame_1h = frames.get("1h", {}).get("df")
    ict_snap = analyze_ict_precision(frame_1h) if frame_1h is not None else {}

    # 5. Fundamental & News Blackout Check
    news_ctx = fundamental_context()

    # 6. Advanced Deterministic Indicator Snapshot & Signal Board
    snap = build_indicator_snapshot(frames)
    board = compute_board(snap, instrument=symbol)

    # Attach agent consensus, macro & ict to board payload
    board["agent_consensus"] = agent_res
    board["macro"] = macro_snap
    board["ict"] = ict_snap

    # 7. LLM Reasoning Authority (Qualitative only, NEVER level override)
    from .merge import merge_board
    llm_signal = merge_board(board, llm_decision=None)

    # 8. Assemble Canonical Signal Contract
    contract = SignalContract.from_board_payload(board=board, signal=llm_signal, source="unified")
    contract.agent_consensus = agent_res
    contract.macro_context = macro_snap
    contract.ict_context = ict_snap
    contract.news_status = news_ctx

    raw_result = {
        "ok": True,
        "contract": contract.to_dict(),
        "board": board,
        "signal": llm_signal,
        "data_contract": data_contract.to_dict(),
        "agent_consensus": agent_res,
        "macro": macro_snap,
        "ict": ict_snap
    }

    return contract, raw_result
