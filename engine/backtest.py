from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

import pandas as pd

from engine.market_data import fetch_intraday_5m_for_date, get_available_trading_dates
from engine.strategy import StockSuggestion, round_tick, score_stock


def _evaluate_with_5m(
    sug: StockSuggestion,
    bars: pd.DataFrame,
    day_close: float,
) -> Dict:
    """Chronologically replay 5m bars to determine exact Target vs SL hit and timestamp."""
    outcome = None
    hit_time = None
    exit_price = day_close

    for ts, bar in bars.iterrows():
        b_high = float(bar["High"])
        b_low = float(bar["Low"])
        if sug.signal == "BUY":
            hit_tgt = b_high >= sug.target_price
            hit_sl = b_low <= sug.stop_loss
        else:
            hit_tgt = b_low <= sug.target_price
            hit_sl = b_high >= sug.stop_loss

        # Conservative tie-break: if both touched in same 5m bar, assume SL hit first
        if hit_sl and hit_tgt:
            outcome = "FAILED"
            hit_time = ts.strftime("%H:%M")
            exit_price = sug.stop_loss
            break
        elif hit_sl:
            outcome = "FAILED"
            hit_time = ts.strftime("%H:%M")
            exit_price = sug.stop_loss
            break
        elif hit_tgt:
            outcome = "TARGET_ACHIEVED"
            hit_time = ts.strftime("%H:%M")
            exit_price = sug.target_price
            break

    if outcome is None:
        exit_price = round_tick(day_close)
        if sug.signal == "BUY":
            pnl = (exit_price - sug.entry_price) / sug.entry_price * 100.0
        else:
            pnl = (sug.entry_price - exit_price) / sug.entry_price * 100.0
        outcome = "EOD_PROFIT" if pnl > 0 else "EOD_LOSS"
        hit_time = "15:30 (EOD)"
    else:
        if outcome == "TARGET_ACHIEVED":
            pnl = sug.target_pct
        else:
            pnl = -sug.sl_pct

    return {
        "outcome": outcome,
        "hit_time": hit_time,
        "exit_price": round_tick(exit_price),
        "pnl_pct": round(pnl, 2),
        "resolution": "5m Intraday",
    }


def _evaluate_with_daily(
    sug: StockSuggestion,
    day_high: float,
    day_low: float,
    day_close: float,
) -> Dict:
    """Fallback evaluation using Daily High/Low/Close when 5m data is outside 60-day window."""
    if sug.signal == "BUY":
        hit_tgt = day_high >= sug.target_price
        hit_sl = day_low <= sug.stop_loss
    else:
        hit_tgt = day_low <= sug.target_price
        hit_sl = day_high >= sug.stop_loss

    if hit_sl and hit_tgt:
        # Conservative tie-break when both Target & SL are inside daily range
        outcome = "FAILED"
        exit_price = sug.stop_loss
        pnl = -sug.sl_pct
        note = "Daily OHLC (Both Touched)"
    elif hit_sl:
        outcome = "FAILED"
        exit_price = sug.stop_loss
        pnl = -sug.sl_pct
        note = "Daily OHLC"
    elif hit_tgt:
        outcome = "TARGET_ACHIEVED"
        exit_price = sug.target_price
        pnl = sug.target_pct
        note = "Daily OHLC"
    else:
        exit_price = round_tick(day_close)
        if sug.signal == "BUY":
            pnl = (exit_price - sug.entry_price) / sug.entry_price * 100.0
        else:
            pnl = (sug.entry_price - exit_price) / sug.entry_price * 100.0
        outcome = "EOD_PROFIT" if pnl > 0 else "EOD_LOSS"
        note = "Daily OHLC"

    return {
        "outcome": outcome,
        "hit_time": "EOD" if outcome.startswith("EOD") else "Intraday",
        "exit_price": round_tick(exit_price),
        "pnl_pct": round(pnl, 2),
        "resolution": note,
    }


def run_backtest_for_date(
    target_date_str: str,
    universe: List[Dict[str, str]],
    data_map: Dict[str, pd.DataFrame],
    top_n: int = 10,
    direction: str = "ALL",
    min_score: int = 45,
    target_atr_mult: float = 0.65,
    sl_atr_mult: float = 0.75,
    conviction_mode: bool = True,
    strategy_mode: str = "swing_1m",
) -> Dict:
    """Run a zero-lookahead intraday backtest for `target_date_str` (YYYY-MM-DD)."""
    try:
        target_dt = datetime.strptime(target_date_str, "%Y-%m-%d").date()
    except ValueError:
        return {"valid_trading_day": False, "message": "Invalid date format. Use YYYY-MM-DD."}

    available_dates = get_available_trading_dates(data_map)
    if target_date_str not in available_dates:
        # Find nearest prior and next dates
        prior = [d for d in available_dates if d < target_date_str][-5:]
        nxt = [d for d in available_dates if d > target_date_str][:3]
        return {
            "valid_trading_day": False,
            "date": target_date_str,
            "message": f"{target_date_str} is not an NSE trading day (weekend, market holiday, or outside loaded history).",
            "nearest_dates": prior + nxt,
        }

    target_ts = pd.Timestamp(target_dt)
    candidates: List[tuple[StockSuggestion, pd.Series]] = []

    for item in universe:
        sym = item["symbol"]
        df = data_map.get(sym)
        if df is None or target_ts not in df.index:
            continue

        hist = df[df.index < target_ts]
        day_row = df.loc[target_ts]
        day_open = float(day_row["Open"])

        sug = score_stock(
            symbol=sym,
            security=item["security"],
            hist=hist,
            entry_anchor=day_open,
            direction_filter=direction,
            min_score=min_score,
            target_atr_mult=target_atr_mult,
            sl_atr_mult=sl_atr_mult,
            conviction_mode=conviction_mode,
            strategy_mode=strategy_mode,
        )
        if sug is not None:
            candidates.append((sug, day_row))

    candidates.sort(key=lambda x: (x[0].score, x[0].vol_ratio), reverse=True)
    selected = candidates[:top_n]

    selected_symbols = [sug.symbol for sug, _ in selected]
    is_swing = strategy_mode.lower() == "swing_1m"
    intraday_map = {} if is_swing else fetch_intraday_5m_for_date(selected_symbols, target_dt)

    results: List[Dict] = []
    target_achieved = 0
    failed = 0
    eod_profit = 0
    eod_loss = 0
    fast_1w_hits = 0
    pnl_list: List[float] = []

    for sug, day_row in selected:
        day_open = float(day_row["Open"])
        day_high = float(day_row["High"])
        day_low = float(day_row["Low"])
        day_close = float(day_row["Close"])
        day_vol = int(day_row["Volume"])

        if is_swing:
            full_df = data_map[sug.symbol]
            future_df = full_df[full_df.index >= target_ts].iloc[:22]
            outcome = None
            hit_time = None
            exit_price = float(future_df["Close"].iloc[-1])
            for k, (fts, fbar) in enumerate(future_df.iterrows(), start=1):
                if float(fbar["High"]) >= sug.target_price:
                    outcome = "TARGET_ACHIEVED"
                    exit_price = sug.target_price
                    hit_time = f"Day {k} (≤1W)" if k <= 5 else f"Day {k}"
                    if k <= 5:
                        fast_1w_hits += 1
                    pnl = sug.target_pct
                    break
                if float(fbar["Close"]) <= sug.stop_loss:
                    outcome = "FAILED"
                    exit_price = round_tick(float(fbar["Close"]))
                    hit_time = f"Day {k} Close"
                    pnl = round((exit_price - sug.entry_price) / sug.entry_price * 100.0, 2)
                    break
            if outcome is None:
                exit_price = round_tick(float(future_df["Close"].iloc[-1]))
                pnl = round((exit_price - sug.entry_price) / sug.entry_price * 100.0, 2)
                outcome = "EOD_PROFIT" if pnl > 0 else "EOD_LOSS"
                hit_time = f"Day {len(future_df)} Hold"
            eval_res = {
                "outcome": outcome,
                "hit_time": hit_time,
                "exit_price": exit_price,
                "pnl_pct": round(pnl, 2),
                "resolution": f"1M Swing ({len(future_df)}D)",
            }
        else:
            bars_5m = intraday_map.get(sug.symbol)
            if bars_5m is not None and not bars_5m.empty:
                eval_res = _evaluate_with_5m(sug, bars_5m, day_close)
            else:
                eval_res = _evaluate_with_daily(sug, day_high, day_low, day_close)

        outcome = eval_res["outcome"]
        if outcome == "TARGET_ACHIEVED":
            target_achieved += 1
        elif outcome == "FAILED":
            failed += 1
        elif outcome == "EOD_PROFIT":
            eod_profit += 1
        else:
            eod_loss += 1

        pnl_list.append(eval_res["pnl_pct"])

        row_dict = sug.to_dict()
        row_dict.update(
            {
                "day_open": round_tick(day_open),
                "day_high": round_tick(day_high),
                "day_low": round_tick(day_low),
                "day_close": round_tick(day_close),
                "day_volume": day_vol,
                "outcome": outcome,
                "hit_time": eval_res["hit_time"],
                "exit_price": eval_res["exit_price"],
                "pnl_pct": eval_res["pnl_pct"],
                "resolution": eval_res["resolution"],
            }
        )
        results.append(row_dict)

    total_suggested = len(results)
    decided_count = target_achieved + failed
    target_accuracy_pct = round((target_achieved / decided_count * 100.0), 1) if decided_count > 0 else 0.0
    strict_target_pct = round((target_achieved / total_suggested * 100.0), 1) if total_suggested > 0 else 0.0
    overall_win_rate_pct = (
        round(((target_achieved + eod_profit) / total_suggested * 100.0), 1) if total_suggested > 0 else 0.0
    )
    avg_pnl_pct = round(sum(pnl_list) / len(pnl_list), 2) if pnl_list else 0.0
    total_pnl_pct = round(sum(pnl_list), 2) if pnl_list else 0.0

    best_pick = max(results, key=lambda r: r["pnl_pct"]) if results else None
    worst_pick = min(results, key=lambda r: r["pnl_pct"]) if results else None

    return {
        "valid_trading_day": True,
        "date": target_date_str,
        "summary": {
            "total_suggested": total_suggested,
            "target_achieved": target_achieved,
            "failed": failed,
            "eod_profit": eod_profit,
            "eod_loss": eod_loss,
            "fast_1w_hits": fast_1w_hits,
            "decided_count": decided_count,
            "target_accuracy_pct": target_accuracy_pct,
            "strict_target_pct": strict_target_pct,
            "overall_win_rate_pct": overall_win_rate_pct,
            "avg_pnl_pct": avg_pnl_pct,
            "total_pnl_pct": total_pnl_pct,
            "best_pick": {
                "symbol": best_pick["symbol"],
                "pnl_pct": best_pick["pnl_pct"],
                "signal": best_pick["signal"],
            }
            if best_pick
            else None,
            "worst_pick": {
                "symbol": worst_pick["symbol"],
                "pnl_pct": worst_pick["pnl_pct"],
                "signal": worst_pick["signal"],
            }
            if worst_pick
            else None,
        },
        "results": results,
    }
