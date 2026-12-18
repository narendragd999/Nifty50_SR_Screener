from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import pandas as pd

from engine.market_data import fetch_intraday_5m_for_date, fetch_latest_intraday_5m, get_available_trading_dates
from engine.sectors import get_index_change_at, get_sector_data, get_sector_for_symbol


def round_tick(price: float, tick: float = 0.05) -> float:
    return round(round(price / tick) * tick, 2)


def _entry_window_bounds(entry_window: str) -> Tuple[str, str]:
    if entry_window == "AFTER_10_1300":
        return "10:00", "13:00"
    if entry_window == "MORNING_1300":
        return "09:45", "13:00"
    if entry_window == "BEFORE_12":
        return "09:45", "12:00"
    if entry_window == "MORNING_1230":
        return "09:45", "12:30"
    return "09:45", "14:30"


def _compute_daily_rsi14(prev_df: pd.DataFrame) -> float:
    close = prev_df["Close"].astype(float)
    if len(close) < 5:
        return 50.0
    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs = gain / loss.replace(0.0, 1e-9)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return float(rsi.iloc[-1])


def _compute_intraday_ema9_vwap(bars: pd.DataFrame) -> Tuple[pd.Series, pd.Series]:
    close = bars["Close"].astype(float)
    ema9 = close.ewm(span=9, adjust=False).mean()
    tp = (bars["High"].astype(float) + bars["Low"].astype(float) + close) / 3.0
    if "Volume" in bars.columns:
        vol = bars["Volume"].astype(float).fillna(0.0)
        vol = vol.where(vol > 0.0, 1.0)
    else:
        vol = pd.Series(1.0, index=bars.index)
    vwap = (tp * vol).cumsum() / vol.cumsum()
    return ema9, vwap


@dataclass
class SRTradeSuggestion:
    symbol: str
    security: str
    signal: str  # "BUY" or "SELL"
    setup_type: str
    status: str
    score: int
    prev_high: float
    prev_low: float
    prev_close: float
    prev_range: float
    prev_range_pct: float
    today_open: float
    today_high: float
    today_low: float
    ltp: float
    today_range_pct: float
    ref_level: float
    entry_price: float
    entry_distance_pct: float
    target_price: float
    stop_loss: float
    target_pct: float
    sl_pct: float
    risk_reward: float
    reasons: List[str]
    as_of_date: str
    sector: str = ""
    sector_chg_pct: Optional[float] = None
    nifty_chg_pct: Optional[float] = None

    def to_dict(self) -> Dict:
        return asdict(self)


def _compute_trade_levels(
    signal: str,
    entry_price: float,
    ref_level: float,
    prev_high: float,
    prev_low: float,
    sl_buffer_pct: float = 0.40,
    target_mode: str = "prev_hl",
    rr_mult: float = 1.5,
    today_high: Optional[float] = None,
    today_low: Optional[float] = None,
) -> Optional[Tuple[float, float, float, float, float, float]]:
    """
    Compute (entry_price, target_price, stop_loss, target_pct, sl_pct, risk_reward).
    Returns None if risk <= 0 or reward <= 0.
    """
    entry = round_tick(entry_price)
    if entry <= 0:
        return None

    if signal == "BUY":
        if target_mode == "fixed_05":
            sl = round_tick(entry * 0.995)
            risk = entry - sl
            if risk <= 0.05:
                return None
            target = round_tick(entry * 1.005)
        else:
            sl = round_tick(ref_level * (1.0 - sl_buffer_pct / 100.0))
            if sl >= entry:
                sl = round_tick(entry * (1.0 - sl_buffer_pct / 100.0))
            risk = entry - sl
            if risk <= 0.05:
                return None

            cap_high = prev_high
            if today_high is not None and (today_high - entry) >= 1.15 * risk:
                cap_high = min(prev_high, today_high)
            if target_mode == "prev_hl" and (cap_high - entry) >= 1.15 * risk:
                target = round_tick(cap_high)
            else:
                target = round_tick(entry + rr_mult * risk)

        reward = target - entry
        if reward <= 0:
            return None
    else:
        if target_mode == "fixed_05":
            sl = round_tick(entry * 1.005)
            risk = sl - entry
            if risk <= 0.05:
                return None
            target = round_tick(entry * 0.995)
        else:
            sl = round_tick(ref_level * (1.0 + sl_buffer_pct / 100.0))
            if sl <= entry:
                sl = round_tick(entry * (1.0 + sl_buffer_pct / 100.0))
            risk = sl - entry
            if risk <= 0.05:
                return None

            cap_low = prev_low
            if today_low is not None and (entry - today_low) >= 1.15 * risk:
                cap_low = max(prev_low, today_low)
            if target_mode == "prev_hl" and (entry - cap_low) >= 1.15 * risk:
                target = round_tick(cap_low)
            else:
                target = round_tick(entry - rr_mult * risk)

        if target <= 0:
            return None
        reward = entry - target
        if reward <= 0:
            return None

    target_pct = round((reward / entry) * 100.0, 2)
    sl_pct = round((risk / entry) * 100.0, 2)
    risk_reward = round(reward / risk, 2)
    return entry, target, sl, target_pct, sl_pct, risk_reward


def _detect_sr_setup(
    prev_high: float,
    prev_low: float,
    prev_close: float,
    today_open: float,
    today_high: float,
    today_low: float,
    ltp: float,
    zone_tol_pct: float = 0.35,
    level_filter: str = "ALL",
    direction_filter: str = "ALL",
    sl_buffer_pct: float = 0.40,
    target_mode: str = "prev_hl",
    rr_mult: float = 1.5,
    setup_mode: str = "SR_ONLY",
    recent_high: Optional[float] = None,
    recent_low: Optional[float] = None,
    last_bar: Optional[Dict[str, float]] = None,
    prior_close: Optional[float] = None,
    prior_min_low: Optional[float] = None,
    prior_max_high: Optional[float] = None,
    vwap_ema_filter: bool = True,
    ema9_val: Optional[float] = None,
    vwap_val: Optional[float] = None,
) -> Optional[Dict]:
    """
    Detect whether the stock is:
      - Taking Support at Prev Low / Prev Close (BUY)
      - Taking Resistance at Prev High / Prev Close (SELL)
      - Trading Above Yesterday High (BUY Breakout)
      - Trading Below Yesterday Low (SELL Breakdown)
    """
    tol = zone_tol_pct / 100.0
    candidates: List[Dict] = []

    use_hl = level_filter in ("ALL", "HL_ONLY")
    use_close = level_filter in ("ALL", "CLOSE_ONLY")
    allow_sr = setup_mode in ("ALL", "SR_ONLY")
    allow_breakout = setup_mode in ("ALL", "BREAKOUT_ONLY")

    # 0A. Trading Above Yesterday High (BUY Breakout)
    if allow_breakout and direction_filter in ("ALL", "BUY") and ltp > prev_high * (1.0 + max(0.0005, tol * 0.15)):
        above_pct = ((ltp - prev_high) / prev_high) * 100.0
        levels = _compute_trade_levels(
            signal="BUY",
            entry_price=ltp,
            ref_level=prev_high,
            prev_high=prev_high,
            prev_low=prev_low,
            sl_buffer_pct=sl_buffer_pct,
            target_mode="rr",
            rr_mult=rr_mult,
        )
        if levels is not None:
            entry, target, sl, target_pct, sl_pct, rr = levels
            candle_bonus = 20 if ltp >= today_open else 8
            ext_penalty = min(20, int(max(0.0, above_pct - 1.5) * 8))
            score = max(45, min(96, 62 + candle_bonus + min(14, int(above_pct * 8)) - ext_penalty))
            candidates.append(
                {
                    "signal": "BUY",
                    "setup_type": "Breakout @ Above Prev High",
                    "status": f"+{above_pct:.2f}% ABOVE PREV HIGH",
                    "score": score,
                    "ref_level": round_tick(prev_high),
                    "entry_price": entry,
                    "target_price": target,
                    "stop_loss": sl,
                    "target_pct": target_pct,
                    "sl_pct": sl_pct,
                    "risk_reward": rr,
                    "reasons": [
                        f"Trading +{above_pct:.2f}% above Yesterday High (₹{prev_high:.2f})",
                        f"Prev High now acts as breakout support (SL ₹{sl:.2f})",
                        f"LTP ₹{ltp:.2f} ({'bullish' if ltp >= today_open else 'holding'} above PDH)",
                    ],
                }
            )

    # 0B. Trading Below Yesterday Low (SELL Breakdown)
    if allow_breakout and direction_filter in ("ALL", "SELL") and ltp < prev_low * (1.0 - max(0.0005, tol * 0.15)):
        below_pct = ((prev_low - ltp) / prev_low) * 100.0
        levels = _compute_trade_levels(
            signal="SELL",
            entry_price=ltp,
            ref_level=prev_low,
            prev_high=prev_high,
            prev_low=prev_low,
            sl_buffer_pct=sl_buffer_pct,
            target_mode="rr",
            rr_mult=rr_mult,
        )
        if levels is not None:
            entry, target, sl, target_pct, sl_pct, rr = levels
            candle_bonus = 20 if ltp <= today_open else 8
            ext_penalty = min(20, int(max(0.0, below_pct - 1.5) * 8))
            score = max(45, min(96, 62 + candle_bonus + min(14, int(below_pct * 8)) - ext_penalty))
            candidates.append(
                {
                    "signal": "SELL",
                    "setup_type": "Breakdown @ Below Prev Low",
                    "status": f"-{below_pct:.2f}% BELOW PREV LOW",
                    "score": score,
                    "ref_level": round_tick(prev_low),
                    "entry_price": entry,
                    "target_price": target,
                    "stop_loss": sl,
                    "target_pct": target_pct,
                    "sl_pct": sl_pct,
                    "risk_reward": rr,
                    "reasons": [
                        f"Trading -{below_pct:.2f}% below Yesterday Low (₹{prev_low:.2f})",
                        f"Prev Low now acts as breakdown resistance (SL ₹{sl:.2f})",
                        f"LTP ₹{ltp:.2f} ({'bearish' if ltp <= today_open else 'holding'} below PDL)",
                    ],
                }
            )

    # 1. Support check (BUY) - use recent 15m (last 3 bars) low for current-time S/R test
    sr_low = recent_low if recent_low is not None else today_low
    sr_high = recent_high if recent_high is not None else today_high

    if allow_sr and direction_filter in ("ALL", "BUY"):
        ema_vwap_buy_ok = True
        if vwap_ema_filter:
            if ema9_val is not None and ltp < ema9_val:
                ema_vwap_buy_ok = False
            elif vwap_val is not None and vwap_val > ltp and ((vwap_val - ltp) / ltp) < 0.004:
                ema_vwap_buy_ok = False
        approached_from_above = (
            ema_vwap_buy_ok
            and today_open >= prev_low * (1.0 - tol * 0.25)
            and (prior_close is None or prior_close >= prev_low * (1.0 - tol * 0.25))
            and (prior_min_low is None or prior_min_low >= prev_low * (1.0 - tol * 0.15))
        )
        supp_low = (
            use_hl
            and approached_from_above
            and sr_low <= prev_low * (1.0 + tol)
            and sr_low >= prev_low * (1.0 - tol)
            and ltp >= prev_low * (1.0 - tol * 0.4)
        )
        supp_close = (
            use_close
            and approached_from_above
            and sr_low <= prev_close * (1.0 + tol)
            and sr_low >= prev_close * (1.0 - tol)
            and ltp >= prev_close * (1.0 - tol * 0.4)
        )

        if supp_low or supp_close:
            if supp_low and supp_close:
                setup_type = "Support @ Prev Low & Close"
                ref_level = min(prev_low, prev_close)
                confluence_bonus = 18
            elif supp_low:
                setup_type = "Support @ Prev Low"
                ref_level = prev_low
                confluence_bonus = 10
            else:
                setup_type = "Support @ Prev Close"
                ref_level = prev_close
                confluence_bonus = 8

            entry_anchor = max(ltp, ref_level)
            levels = _compute_trade_levels(
                signal="BUY",
                entry_price=entry_anchor,
                ref_level=ref_level,
                prev_high=prev_high,
                prev_low=prev_low,
                sl_buffer_pct=sl_buffer_pct,
                target_mode=target_mode,
                rr_mult=rr_mult,
                today_high=today_high,
                today_low=today_low,
            )
            if levels is not None:
                entry, target, sl, target_pct, sl_pct, rr = levels
                dist_pct = abs(sr_low - ref_level) / ref_level * 100.0
                precision_score = max(0, int(24 - (dist_pct / max(zone_tol_pct, 0.05)) * 16))
                bounce_ok = ltp > ref_level * 1.0005
                candle_bonus = 14 if ltp >= today_open else 4
                rr_bonus = min(15, int(min(rr, 2.0) * 7.5))

                is_green_bar = True
                lower_wick_ok = False
                if last_bar is not None:
                    bo, bh, bl, bc = last_bar["open"], last_bar["high"], last_bar["low"], last_bar["close"]
                    is_green_bar = bc > bo
                    lower_wick_ok = (min(bo, bc) - bl) > max(0.05, (bh - bl) * 0.35)
                prior_break = today_low < ref_level * (1.0 - tol * 1.25)
                confirm_bonus = 14 if (is_green_bar or lower_wick_ok) else -16
                break_penalty = -10 if (prior_break and not is_green_bar) else 0

                if bounce_ok and (is_green_bar or lower_wick_ok):
                    status = "BOUNCED ✓"
                elif not is_green_bar and not lower_wick_ok:
                    status = "WAIT CONFIRM"
                else:
                    status = "AT SUPPORT"

                score = max(35, min(98, 22 + precision_score + confluence_bonus + candle_bonus + rr_bonus + confirm_bonus + break_penalty))
                confirm_note = (
                    "5m candle: bullish/wick bounce confirmed"
                    if (is_green_bar or lower_wick_ok)
                    else "⚠ 5m candle still red — wait for green reversal"
                )
                reasons = [
                    f"Tested {setup_type} (₹{ref_level:.2f} ±{zone_tol_pct:.2f}%)",
                    f"Recent 15m Low ₹{sr_low:.2f} · {confirm_note}",
                    f"LTP ₹{ltp:.2f} ({'green' if ltp >= today_open else 'recovering'} intraday)",
                ]
                candidates.append(
                    {
                        "signal": "BUY",
                        "setup_type": setup_type,
                        "status": status,
                        "score": score,
                        "ref_level": round_tick(ref_level),
                        "entry_price": entry,
                        "target_price": target,
                        "stop_loss": sl,
                        "target_pct": target_pct,
                        "sl_pct": sl_pct,
                        "risk_reward": rr,
                        "reasons": reasons,
                    }
                )

    # 2. Resistance check (SELL)
    if allow_sr and direction_filter in ("ALL", "SELL"):
        ema_vwap_sell_ok = True
        if vwap_ema_filter:
            if ema9_val is not None and ltp > ema9_val:
                ema_vwap_sell_ok = False
            elif vwap_val is not None and vwap_val < ltp and ((ltp - vwap_val) / ltp) < 0.004:
                ema_vwap_sell_ok = False
        approached_from_below = (
            ema_vwap_sell_ok
            and today_open <= prev_high * (1.0 + tol * 0.25)
            and (prior_close is None or prior_close <= prev_high * (1.0 + tol * 0.25))
            and (prior_max_high is None or prior_max_high <= prev_high * (1.0 + tol * 0.15))
        )
        res_high = (
            use_hl
            and approached_from_below
            and sr_high >= prev_high * (1.0 - tol)
            and sr_high <= prev_high * (1.0 + tol)
            and ltp <= prev_high * (1.0 + tol * 0.4)
        )
        res_close = (
            use_close
            and approached_from_below
            and sr_high >= prev_close * (1.0 - tol)
            and sr_high <= prev_close * (1.0 + tol)
            and ltp <= prev_close * (1.0 + tol * 0.4)
        )

        if res_high or res_close:
            if res_high and res_close:
                setup_type = "Resistance @ Prev High & Close"
                ref_level = max(prev_high, prev_close)
                confluence_bonus = 18
            elif res_high:
                setup_type = "Resistance @ Prev High"
                ref_level = prev_high
                confluence_bonus = 10
            else:
                setup_type = "Resistance @ Prev Close"
                ref_level = prev_close
                confluence_bonus = 8

            entry_anchor = min(ltp, ref_level)
            levels = _compute_trade_levels(
                signal="SELL",
                entry_price=entry_anchor,
                ref_level=ref_level,
                prev_high=prev_high,
                prev_low=prev_low,
                sl_buffer_pct=sl_buffer_pct,
                target_mode=target_mode,
                rr_mult=rr_mult,
                today_high=today_high,
                today_low=today_low,
            )
            if levels is not None:
                entry, target, sl, target_pct, sl_pct, rr = levels
                dist_pct = abs(sr_high - ref_level) / ref_level * 100.0
                precision_score = max(0, int(24 - (dist_pct / max(zone_tol_pct, 0.05)) * 16))
                reject_ok = ltp < ref_level * 0.9995
                candle_bonus = 14 if ltp <= today_open else 4
                rr_bonus = min(15, int(min(rr, 2.0) * 7.5))

                is_red_bar = True
                upper_wick_ok = False
                if last_bar is not None:
                    bo, bh, bl, bc = last_bar["open"], last_bar["high"], last_bar["low"], last_bar["close"]
                    is_red_bar = bc < bo
                    upper_wick_ok = (bh - max(bo, bc)) > max(0.05, (bh - bl) * 0.35)
                prior_break = today_high > ref_level * (1.0 + tol * 1.25)
                confirm_bonus = 14 if (is_red_bar or upper_wick_ok) else -16
                break_penalty = -10 if (prior_break and not is_red_bar) else 0

                if reject_ok and (is_red_bar or upper_wick_ok):
                    status = "REJECTED ✓"
                elif not is_red_bar and not upper_wick_ok:
                    status = "WAIT CONFIRM"
                else:
                    status = "AT RESISTANCE"

                score = max(35, min(98, 22 + precision_score + confluence_bonus + candle_bonus + rr_bonus + confirm_bonus + break_penalty))
                confirm_note = (
                    "5m candle: bearish/wick rejection confirmed"
                    if (is_red_bar or upper_wick_ok)
                    else "⚠ 5m candle still green — wait for red rejection"
                )
                reasons = [
                    f"Tested {setup_type} (₹{ref_level:.2f} ±{zone_tol_pct:.2f}%)",
                    f"Recent 15m High ₹{sr_high:.2f} · {confirm_note}",
                    f"LTP ₹{ltp:.2f} ({'red' if ltp <= today_open else 'fading'} intraday)",
                ]
                candidates.append(
                    {
                        "signal": "SELL",
                        "setup_type": setup_type,
                        "status": status,
                        "score": score,
                        "ref_level": round_tick(ref_level),
                        "entry_price": entry,
                        "target_price": target,
                        "stop_loss": sl,
                        "target_pct": target_pct,
                        "sl_pct": sl_pct,
                        "risk_reward": rr,
                        "reasons": reasons,
                    }
                )

    if not candidates:
        return None
    candidates.sort(key=lambda c: c["score"], reverse=True)
    return candidates[0]


def screen_nifty50_sr(
    universe: List[Dict[str, str]],
    daily_map: Dict[str, pd.DataFrame],
    intraday_map: Optional[Dict[str, pd.DataFrame]] = None,
    zone_tol_pct: float = 0.35,
    min_range_pct: float = 0.75,
    max_range_pct: float = 6.0,
    level_filter: str = "ALL",
    direction: str = "ALL",
    sl_buffer_pct: float = 0.40,
    target_mode: str = "prev_hl",
    rr_mult: float = 1.5,
    setup_mode: str = "ALL",
    near_entry_pct: Optional[float] = None,
    entry_window: str = "BEFORE_12",
    vwap_ema_filter: bool = True,
    daily_trend_filter: bool = True,
    sector_filter: str = "ALL",
    sector_align: bool = False,
    price_action: bool = True,
) -> Tuple[List[Dict], str]:
    """
    Screen Nifty 50 stocks taking support on Previous Day Low/Close or
    resistance on Previous Day High/Close with range filters for intraday trade.
    """
    results: List[SRTradeSuggestion] = []
    latest_date_str = ""
    start_hm, end_hm = _entry_window_bounds(entry_window)
    sec_daily, sec_intra = get_sector_data()

    for item in universe:
        sym = item["symbol"]
        sec_key = get_sector_for_symbol(sym)
        if sector_filter != "ALL" and sec_key != sector_filter:
            continue
        df = daily_map.get(sym)
        if df is None or len(df) < 3:
            continue

        # Determine current session OHLC (prefer intraday 5m for the latest trading day)
        intra_df = intraday_map.get(sym) if intraday_map else None
        if intra_df is not None and not intra_df.empty:
            intra_last_date = pd.Timestamp(intra_df.index[-1].date())
            day_bars = intra_df[intra_df.index.normalize() == intra_last_date]
            latest_hm = day_bars.index[-1].strftime("%H:%M")
            if entry_window != "ALL" and (latest_hm < start_hm or latest_hm > end_hm):
                session_date_str = intra_last_date.strftime("%Y-%m-%d")
                if session_date_str > latest_date_str:
                    latest_date_str = session_date_str
                continue
            today_open = float(day_bars["Open"].iloc[0])
            today_high = float(day_bars["High"].max())
            today_low = float(day_bars["Low"].min())
            ltp = float(day_bars["Close"].iloc[-1])
            recent_bars = day_bars.iloc[-3:]
            recent_high = float(recent_bars["High"].max())
            recent_low = float(recent_bars["Low"].min())
            last_5m = day_bars.iloc[-1]
            last_bar = {
                "open": float(last_5m["Open"]),
                "high": float(last_5m["High"]),
                "low": float(last_5m["Low"]),
                "close": float(last_5m["Close"]),
            }
            prior_close = float(day_bars["Close"].iloc[-2]) if len(day_bars) >= 2 else None
            earlier_bars = day_bars.iloc[:-3]
            prior_min_low = float(earlier_bars["Low"].min()) if not earlier_bars.empty else None
            prior_max_high = float(earlier_bars["High"].max()) if not earlier_bars.empty else None
            ema9_s, vwap_s = _compute_intraday_ema9_vwap(day_bars)
            ema9_val = float(ema9_s.iloc[-1])
            vwap_val = float(vwap_s.iloc[-1])
            session_ts = intra_last_date
        else:
            last_row = df.iloc[-1]
            today_open = float(last_row["Open"])
            today_high = float(last_row["High"])
            today_low = float(last_row["Low"])
            ltp = float(last_row["Close"])
            recent_high = today_high
            recent_low = today_low
            last_bar = None
            prior_close = None
            prior_min_low = None
            prior_max_high = None
            ema9_val = None
            vwap_val = None
            session_ts = df.index[-1]

        prev_df = df[df.index < session_ts]
        if prev_df.empty:
            continue

        prev_row = prev_df.iloc[-1]
        prev_high = float(prev_row["High"])
        prev_low = float(prev_row["Low"])
        prev_close = float(prev_row["Close"])
        if prev_close <= 0:
            continue

        daily_ema20 = float(prev_df["Close"].ewm(span=20, adjust=False).mean().iloc[-1])
        eff_direction = direction
        if daily_trend_filter:
            daily_rsi = _compute_daily_rsi14(prev_df)
            if prev_close > daily_ema20 and daily_rsi <= 65.0:
                allowed_dir = "BUY"
            elif prev_close < daily_ema20 and daily_rsi >= 35.0:
                allowed_dir = "SELL"
            else:
                continue
            if direction != "ALL" and direction != allowed_dir:
                continue
            eff_direction = allowed_dir

        prev_range = prev_high - prev_low
        prev_range_pct = (prev_range / prev_close) * 100.0
        if not (min_range_pct <= prev_range_pct <= max_range_pct):
            continue

        today_range_pct = ((today_high - today_low) / prev_close) * 100.0
        session_date_str = session_ts.strftime("%Y-%m-%d")
        if session_date_str > latest_date_str:
            latest_date_str = session_date_str

        match = _detect_sr_setup(
            prev_high=prev_high,
            prev_low=prev_low,
            prev_close=prev_close,
            today_open=today_open,
            today_high=today_high,
            today_low=today_low,
            ltp=ltp,
            zone_tol_pct=zone_tol_pct,
            level_filter=level_filter,
            direction_filter=eff_direction,
            sl_buffer_pct=sl_buffer_pct,
            target_mode=target_mode,
            rr_mult=rr_mult,
            setup_mode=setup_mode,
            recent_high=recent_high,
            recent_low=recent_low,
            last_bar=last_bar,
            prior_close=prior_close,
            prior_min_low=prior_min_low,
            prior_max_high=prior_max_high,
            vwap_ema_filter=vwap_ema_filter,
            ema9_val=ema9_val,
            vwap_val=vwap_val,
        )
        if match is None:
            continue

        ref_lvl = match["ref_level"]
        entry_dist_pct = round(abs(ltp - ref_lvl) / ref_lvl * 100.0, 2) if ref_lvl > 0 else 0.0
        is_active = (
            match["stop_loss"] < ltp < match["target_price"]
            if match["signal"] == "BUY"
            else match["target_price"] < ltp < match["stop_loss"]
        )
        if near_entry_pct is not None and near_entry_pct > 0:
            if not is_active or entry_dist_pct > near_entry_pct:
                continue

        latest_hm_for_sec = day_bars.index[-1].strftime("%H:%M") if (intra_df is not None and not intra_df.empty) else None
        sec_chg = get_index_change_at(sec_key, session_date_str, latest_hm_for_sec, sec_daily, sec_intra)
        n50_chg = get_index_change_at("NIFTY50", session_date_str, latest_hm_for_sec, sec_daily, sec_intra)
        if sector_align:
            if sec_chg is None:
                continue
            if match["signal"] == "BUY" and sec_chg <= 0:
                continue
            if match["signal"] == "SELL" and sec_chg >= 0:
                continue

        results.append(
            SRTradeSuggestion(
                symbol=sym,
                security=item["security"],
                signal=match["signal"],
                setup_type=match["setup_type"],
                status=match["status"],
                score=match["score"],
                prev_high=round_tick(prev_high),
                prev_low=round_tick(prev_low),
                prev_close=round_tick(prev_close),
                prev_range=round_tick(prev_range),
                prev_range_pct=round(prev_range_pct, 2),
                today_open=round_tick(today_open),
                today_high=round_tick(today_high),
                today_low=round_tick(today_low),
                ltp=round_tick(ltp),
                today_range_pct=round(today_range_pct, 2),
                ref_level=ref_lvl,
                entry_price=match["entry_price"],
                entry_distance_pct=entry_dist_pct,
                target_price=match["target_price"],
                stop_loss=match["stop_loss"],
                target_pct=match["target_pct"],
                sl_pct=match["sl_pct"],
                risk_reward=match["risk_reward"],
                reasons=match["reasons"],
                as_of_date=session_date_str,
                sector=sec_key,
                sector_chg_pct=sec_chg,
                nifty_chg_pct=n50_chg,
            )
        )

    results.sort(key=lambda r: (r.score, r.risk_reward, -r.entry_distance_pct), reverse=True)
    return [r.to_dict() for r in results], latest_date_str


def _simulate_5m_sr_trade(
    bars: pd.DataFrame,
    prev_high: float,
    prev_low: float,
    prev_close: float,
    zone_tol_pct: float,
    level_filter: str,
    direction_filter: str,
    sl_buffer_pct: float,
    target_mode: str,
    rr_mult: float,
    setup_mode: str = "ALL",
    entry_window: str = "BEFORE_12",
    vwap_ema_filter: bool = True,
    price_action: bool = True,
    double_pattern: bool = False,
    extra_highs: Optional[List[float]] = None,
    extra_lows: Optional[List[float]] = None,
) -> Optional[Dict]:
    """
    Chronologically replay 5m bars for a historical day:
      1. Scan bars within entry_window for the first S/R test or Prev High/Low breakout/breakdown.
      2. Replay subsequent bars to determine exact Target / SL / EOD exit & time.
    """
    if bars is None or len(bars) < 3:
        return None

    start_hm, end_hm = _entry_window_bounds(entry_window)
    ema9_series, vwap_series = _compute_intraday_ema9_vwap(bars)
    tol = zone_tol_pct / 100.0
    use_hl = level_filter in ("ALL", "HL_ONLY")
    use_close = level_filter in ("ALL", "CLOSE_ONLY")
    allow_sr = setup_mode in ("ALL", "SR_ONLY")
    allow_breakout = setup_mode in ("ALL", "BREAKOUT_ONLY")

    entry_idx: Optional[int] = None
    trade_meta: Optional[Dict] = None
    first_sup_touches: Dict[float, int] = {}
    first_res_touches: Dict[float, int] = {}
    sup_candidates: List[Tuple[str, float]] = [("Prev Low", prev_low)] + [
        ("Swing Low", float(v))
        for v in (extra_lows or [])
        if float(v) <= prev_low and abs(float(v) - prev_low) / prev_low > 0.0025
    ]
    res_candidates: List[Tuple[str, float]] = [("Prev High", prev_high)] + [
        ("Swing High", float(v))
        for v in (extra_highs or [])
        if float(v) >= prev_high and abs(float(v) - prev_high) / prev_high > 0.0025
    ]

    for idx in range(len(bars) - 1):
        ts = bars.index[idx]
        hm = ts.strftime("%H:%M")
        if not double_pattern and hm < start_hm:
            continue
        if hm > end_hm:
            break

        b_open = float(bars["Open"].iloc[idx])
        b_high = float(bars["High"].iloc[idx])
        b_low = float(bars["Low"].iloc[idx])
        b_close = float(bars["Close"].iloc[idx])
        bar_range = max(b_high - b_low, 1e-6)

        # 0A. Above Prev High Breakout (BUY)
        if allow_breakout and direction_filter in ("ALL", "BUY") and b_close > prev_high * (1.0 + max(0.0005, tol * 0.15)) and b_close >= b_open:
            levels = _compute_trade_levels(
                signal="BUY",
                entry_price=b_close,
                ref_level=prev_high,
                prev_high=prev_high,
                prev_low=prev_low,
                sl_buffer_pct=sl_buffer_pct,
                target_mode="rr",
                rr_mult=rr_mult,
            )
            if levels is not None:
                entry, target, sl, target_pct, sl_pct, rr = levels
                entry_idx = idx
                trade_meta = {
                    "signal": "BUY",
                    "setup_type": "Breakout @ Above Prev High",
                    "ref_level": round_tick(prev_high),
                    "entry_time": ts.strftime("%H:%M"),
                    "entry_price": entry,
                    "target_price": target,
                    "stop_loss": sl,
                    "target_pct": target_pct,
                    "sl_pct": sl_pct,
                    "risk_reward": rr,
                }
                break

        # 0B. Below Prev Low Breakdown (SELL)
        if allow_breakout and direction_filter in ("ALL", "SELL") and b_close < prev_low * (1.0 - max(0.0005, tol * 0.15)) and b_close <= b_open:
            levels = _compute_trade_levels(
                signal="SELL",
                entry_price=b_close,
                ref_level=prev_low,
                prev_high=prev_high,
                prev_low=prev_low,
                sl_buffer_pct=sl_buffer_pct,
                target_mode="rr",
                rr_mult=rr_mult,
            )
            if levels is not None:
                entry, target, sl, target_pct, sl_pct, rr = levels
                entry_idx = idx
                trade_meta = {
                    "signal": "SELL",
                    "setup_type": "Breakdown @ Below Prev Low",
                    "ref_level": round_tick(prev_low),
                    "entry_time": ts.strftime("%H:%M"),
                    "entry_price": entry,
                    "target_price": target,
                    "stop_loss": sl,
                    "target_pct": target_pct,
                    "sl_pct": sl_pct,
                    "risk_reward": rr,
                }
                break

        # Check Support (BUY) — must approach from above (not rising up from below PDL)
        day_open_5m = float(bars["Open"].iloc[0])
        prev_bar_close = float(bars["Close"].iloc[idx - 1]) if idx > 0 else b_open
        prior_min_low_5m = float(bars["Low"].iloc[:idx].min()) if idx > 0 else b_low
        prior_max_high_5m = float(bars["High"].iloc[:idx].max()) if idx > 0 else b_high
        ema9_i = float(ema9_series.iloc[idx])
        vwap_i = float(vwap_series.iloc[idx])
        if allow_sr and direction_filter in ("ALL", "BUY"):
            ema_vwap_buy = (
                not vwap_ema_filter
                or (b_close >= ema9_i and (vwap_i <= b_close or (vwap_i - b_close) / b_close >= 0.004))
            )
            from_above_low = (
                ema_vwap_buy
                and day_open_5m >= prev_low * (1.0 - tol * 0.25)
                and prev_bar_close >= prev_low * (1.0 - tol * 0.25)
                and b_open >= prev_low * (1.0 - tol * 0.25)
                and prior_min_low_5m >= prev_low * (1.0 - tol * 0.15)
            )
            from_above_close = (
                day_open_5m >= prev_close * (1.0 - tol * 0.25)
                and prev_bar_close >= prev_close * (1.0 - tol * 0.25)
                and b_open >= prev_close * (1.0 - tol * 0.25)
                and prior_min_low_5m >= prev_close * (1.0 - tol * 0.15)
            )
            supp_low = (
                use_hl
                and from_above_low
                and b_low <= prev_low * (1.0 + tol)
                and b_low >= prev_low * (1.0 - tol)
                and b_close >= prev_low * (1.0 - tol * 0.25)
            )
            supp_close = (
                use_close
                and from_above_close
                and b_low <= prev_close * (1.0 + tol)
                and b_low >= prev_close * (1.0 - tol)
                and b_close >= prev_close * (1.0 - tol * 0.25)
            )
            if price_action:
                bullish_confirm = (b_close > b_open) and ((b_close - b_low) / bar_range >= 0.45)
            else:
                bullish_confirm = (b_close >= b_open) or ((b_close - b_low) / bar_range >= 0.45)

            if double_pattern and use_hl:
                matched_sup = None
                prev_rng_hl = max(prev_high - prev_low, 1e-6)
                close_pos_in_prev = (prev_close - prev_low) / prev_rng_hl
                for lbl, lvl in sup_candidates:
                    fa = (
                        day_open_5m >= lvl
                        and b_open >= lvl * (1.0 - tol * 0.20)
                        and prior_min_low_5m >= lvl * 0.9995
                        and close_pos_in_prev >= 0.15
                    )
                    if not (fa and lvl * (1.0 - tol) <= b_low <= lvl * (1.0 + tol) and b_close >= lvl * (1.0 - tol * 0.25)):
                        continue
                    if lvl not in first_sup_touches:
                        first_sup_touches[lvl] = idx
                        continue
                    f_idx = first_sup_touches[lvl]
                    mid_high = float(bars["High"].iloc[f_idx:idx].max())
                    if (
                        hm >= start_hm
                        and (idx - f_idx) >= 3
                        and (mid_high - lvl) / lvl >= 0.0020
                        and abs(b_close - lvl) / lvl <= tol
                        and bullish_confirm
                    ):
                        matched_sup = (lbl, lvl)
                        break
                if matched_sup is not None:
                    lbl, ref_level = matched_sup
                    setup_type = f"Double Bottom Support @ {lbl}"
                    levels = _compute_trade_levels(
                        signal="BUY",
                        entry_price=b_close,
                        ref_level=ref_level,
                        prev_high=prev_high,
                        prev_low=prev_low,
                        sl_buffer_pct=sl_buffer_pct,
                        target_mode=target_mode,
                        rr_mult=rr_mult,
                    )
                    if levels is not None:
                        entry, target, sl, target_pct, sl_pct, rr = levels
                        entry_idx = idx
                        trade_meta = {
                            "signal": "BUY",
                            "setup_type": setup_type,
                            "ref_level": round_tick(ref_level),
                            "entry_time": ts.strftime("%H:%M"),
                            "entry_price": entry,
                            "target_price": target,
                            "stop_loss": sl,
                            "target_pct": target_pct,
                            "sl_pct": sl_pct,
                            "risk_reward": rr,
                        }
                        break

            if not double_pattern and (supp_low or supp_close) and bullish_confirm:
                if supp_low and supp_close:
                    setup_type = "Support @ Prev Low & Close"
                    ref_level = min(prev_low, prev_close)
                elif supp_low:
                    setup_type = "Support @ Prev Low"
                    ref_level = prev_low
                else:
                    setup_type = "Support @ Prev Close"
                    ref_level = prev_close

                levels = _compute_trade_levels(
                    signal="BUY",
                    entry_price=b_close,
                    ref_level=ref_level,
                    prev_high=prev_high,
                    prev_low=prev_low,
                    sl_buffer_pct=sl_buffer_pct,
                    target_mode=target_mode,
                    rr_mult=rr_mult,
                )
                if levels is not None:
                    entry, target, sl, target_pct, sl_pct, rr = levels
                    entry_idx = idx
                    trade_meta = {
                        "signal": "BUY",
                        "setup_type": setup_type,
                        "ref_level": round_tick(ref_level),
                        "entry_time": ts.strftime("%H:%M"),
                        "entry_price": entry,
                        "target_price": target,
                        "stop_loss": sl,
                        "target_pct": target_pct,
                        "sl_pct": sl_pct,
                        "risk_reward": rr,
                    }
                    break

        # Check Resistance (SELL) — must approach from below (not dropping down from above PDH)
        if allow_sr and direction_filter in ("ALL", "SELL"):
            ema_vwap_sell = (
                not vwap_ema_filter
                or (b_close <= ema9_i and (vwap_i >= b_close or (b_close - vwap_i) / b_close >= 0.004))
            )
            from_below_high = (
                ema_vwap_sell
                and day_open_5m <= prev_high * (1.0 + tol * 0.25)
                and prev_bar_close <= prev_high * (1.0 + tol * 0.25)
                and b_open <= prev_high * (1.0 + tol * 0.25)
                and prior_max_high_5m <= prev_high * (1.0 + tol * 0.15)
            )
            from_below_close = (
                day_open_5m <= prev_close * (1.0 + tol * 0.25)
                and prev_bar_close <= prev_close * (1.0 + tol * 0.25)
                and b_open <= prev_close * (1.0 + tol * 0.25)
                and prior_max_high_5m <= prev_close * (1.0 + tol * 0.15)
            )
            res_high = (
                use_hl
                and from_below_high
                and b_high >= prev_high * (1.0 - tol)
                and b_high <= prev_high * (1.0 + tol)
                and b_close <= prev_high * (1.0 + tol * 0.25)
            )
            res_close = (
                use_close
                and from_below_close
                and b_high >= prev_close * (1.0 - tol)
                and b_high <= prev_close * (1.0 + tol)
                and b_close <= prev_close * (1.0 + tol * 0.25)
            )
            if price_action:
                bearish_confirm = (b_close < b_open) and ((b_high - b_close) / bar_range >= 0.45)
            else:
                bearish_confirm = (b_close <= b_open) or ((b_high - b_close) / bar_range >= 0.45)

            if double_pattern and use_hl:
                matched_res = None
                prev_rng_hl = max(prev_high - prev_low, 1e-6)
                close_from_top_in_prev = (prev_high - prev_close) / prev_rng_hl
                for lbl, lvl in res_candidates:
                    fb = (
                        day_open_5m <= lvl
                        and b_open <= lvl * (1.0 + tol * 0.20)
                        and prior_max_high_5m <= lvl * 1.0005
                        and close_from_top_in_prev >= 0.15
                    )
                    if not (fb and lvl * (1.0 - tol) <= b_high <= lvl * (1.0 + tol) and b_close <= lvl * (1.0 + tol * 0.25)):
                        continue
                    if lvl not in first_res_touches:
                        first_res_touches[lvl] = idx
                        continue
                    f_idx = first_res_touches[lvl]
                    mid_low = float(bars["Low"].iloc[f_idx:idx].min())
                    if (
                        hm >= start_hm
                        and (idx - f_idx) >= 3
                        and (lvl - mid_low) / lvl >= 0.0020
                        and abs(b_close - lvl) / lvl <= tol
                        and bearish_confirm
                    ):
                        matched_res = (lbl, lvl)
                        break
                if matched_res is not None:
                    lbl, ref_level = matched_res
                    setup_type = f"Reverse Resistance (Double Top) @ {lbl}"
                    levels = _compute_trade_levels(
                        signal="SELL",
                        entry_price=b_close,
                        ref_level=ref_level,
                        prev_high=prev_high,
                        prev_low=prev_low,
                        sl_buffer_pct=sl_buffer_pct,
                        target_mode=target_mode,
                        rr_mult=rr_mult,
                    )
                    if levels is not None:
                        entry, target, sl, target_pct, sl_pct, rr = levels
                        entry_idx = idx
                        trade_meta = {
                            "signal": "SELL",
                            "setup_type": setup_type,
                            "ref_level": round_tick(ref_level),
                            "entry_time": ts.strftime("%H:%M"),
                            "entry_price": entry,
                            "target_price": target,
                            "stop_loss": sl,
                            "target_pct": target_pct,
                            "sl_pct": sl_pct,
                            "risk_reward": rr,
                        }
                        break

            if not double_pattern and (res_high or res_close) and bearish_confirm:
                if res_high and res_close:
                    setup_type = "Resistance @ Prev High & Close"
                    ref_level = max(prev_high, prev_close)
                elif res_high:
                    setup_type = "Resistance @ Prev High"
                    ref_level = prev_high
                else:
                    setup_type = "Resistance @ Prev Close"
                    ref_level = prev_close

                levels = _compute_trade_levels(
                    signal="SELL",
                    entry_price=b_close,
                    ref_level=ref_level,
                    prev_high=prev_high,
                    prev_low=prev_low,
                    sl_buffer_pct=sl_buffer_pct,
                    target_mode=target_mode,
                    rr_mult=rr_mult,
                )
                if levels is not None:
                    entry, target, sl, target_pct, sl_pct, rr = levels
                    entry_idx = idx
                    trade_meta = {
                        "signal": "SELL",
                        "setup_type": setup_type,
                        "ref_level": round_tick(ref_level),
                        "entry_time": ts.strftime("%H:%M"),
                        "entry_price": entry,
                        "target_price": target,
                        "stop_loss": sl,
                        "target_pct": target_pct,
                        "sl_pct": sl_pct,
                        "risk_reward": rr,
                    }
                    break

    if entry_idx is None or trade_meta is None:
        return None

    # Replay subsequent bars for Exit
    outcome = None
    exit_time = None
    exit_price = float(bars["Close"].iloc[-1])

    for j in range(entry_idx + 1, len(bars)):
        ts_j = bars.index[j]
        j_high = float(bars["High"].iloc[j])
        j_low = float(bars["Low"].iloc[j])

        if trade_meta["signal"] == "BUY":
            hit_tgt = j_high >= trade_meta["target_price"]
            hit_sl = j_low <= trade_meta["stop_loss"]
        else:
            hit_tgt = j_low <= trade_meta["target_price"]
            hit_sl = j_high >= trade_meta["stop_loss"]

        if hit_sl and hit_tgt:
            outcome = "FAILED"
            exit_time = ts_j.strftime("%H:%M")
            exit_price = trade_meta["stop_loss"]
            break
        elif hit_sl:
            outcome = "FAILED"
            exit_time = ts_j.strftime("%H:%M")
            exit_price = trade_meta["stop_loss"]
            break
        elif hit_tgt:
            outcome = "TARGET_ACHIEVED"
            exit_time = ts_j.strftime("%H:%M")
            exit_price = trade_meta["target_price"]
            break

    if outcome is None:
        exit_price = round_tick(float(bars["Close"].iloc[-1]))
        if trade_meta["signal"] == "BUY":
            pnl = (exit_price - trade_meta["entry_price"]) / trade_meta["entry_price"] * 100.0
        else:
            pnl = (trade_meta["entry_price"] - exit_price) / trade_meta["entry_price"] * 100.0
        outcome = "EOD_PROFIT" if pnl > 0 else "EOD_LOSS"
        exit_time = "15:30 (EOD)"
    else:
        pnl = trade_meta["target_pct"] if outcome == "TARGET_ACHIEVED" else -trade_meta["sl_pct"]

    trade_meta.update(
        {
            "outcome": outcome,
            "hit_time": exit_time,
            "exit_price": round_tick(exit_price),
            "pnl_pct": round(pnl, 2),
            "resolution": "5m Intraday",
        }
    )
    return trade_meta


def run_sr_backtest_for_date(
    target_date_str: str,
    universe: List[Dict[str, str]],
    daily_map: Dict[str, pd.DataFrame],
    zone_tol_pct: float = 0.35,
    min_range_pct: float = 0.75,
    max_range_pct: float = 6.0,
    level_filter: str = "ALL",
    direction: str = "ALL",
    sl_buffer_pct: float = 0.40,
    target_mode: str = "prev_hl",
    rr_mult: float = 1.5,
    setup_mode: str = "ALL",
    entry_window: str = "BEFORE_12",
    vwap_ema_filter: bool = True,
    daily_trend_filter: bool = True,
    sector_filter: str = "ALL",
    sector_align: bool = False,
    price_action: bool = True,
    double_pattern: bool = False,
) -> Dict:
    """Run a zero-lookahead Nifty 50 Previous-Day S/R intraday backtest for `target_date_str`."""
    try:
        target_dt = datetime.strptime(target_date_str, "%Y-%m-%d").date()
    except ValueError:
        return {"valid_trading_day": False, "message": "Invalid date format. Use YYYY-MM-DD."}

    available_dates = get_available_trading_dates(daily_map)
    if target_date_str not in available_dates:
        prior = [d for d in available_dates if d < target_date_str][-5:]
        nxt = [d for d in available_dates if d > target_date_str][:3]
        return {
            "valid_trading_day": False,
            "date": target_date_str,
            "message": f"{target_date_str} is not an NSE trading day (weekend, market holiday, or outside loaded history).",
            "nearest_dates": prior + nxt,
        }

    target_ts = pd.Timestamp(target_dt)
    symbols = [u["symbol"] for u in universe]
    intraday_map = fetch_intraday_5m_for_date(symbols, target_dt)
    using_5m = len(intraday_map) > 0
    sec_daily, sec_intra = get_sector_data()

    rows: List[Dict] = []

    for item in universe:
        sym = item["symbol"]
        sec_key = get_sector_for_symbol(sym)
        if sector_filter != "ALL" and sec_key != sector_filter:
            continue
        df = daily_map.get(sym)
        if df is None or target_ts not in df.index:
            continue

        prev_df = df[df.index < target_ts]
        if prev_df.empty:
            continue

        prev_row = prev_df.iloc[-1]
        prev_high = float(prev_row["High"])
        prev_low = float(prev_row["Low"])
        prev_close = float(prev_row["Close"])
        if prev_close <= 0:
            continue

        daily_ema20 = float(prev_df["Close"].ewm(span=20, adjust=False).mean().iloc[-1])
        eff_direction = direction
        if daily_trend_filter:
            daily_rsi = _compute_daily_rsi14(prev_df)
            if prev_close > daily_ema20 and daily_rsi <= 65.0:
                allowed_dir = "BUY"
            elif prev_close < daily_ema20 and daily_rsi >= 35.0:
                allowed_dir = "SELL"
            else:
                continue
            if direction != "ALL" and direction != allowed_dir:
                continue
            eff_direction = allowed_dir

        prev_range = prev_high - prev_low
        prev_range_pct = (prev_range / prev_close) * 100.0
        if not (min_range_pct <= prev_range_pct <= max_range_pct):
            continue

        day_row = df.loc[target_ts]
        day_open = float(day_row["Open"])
        day_high = float(day_row["High"])
        day_low = float(day_row["Low"])
        day_close = float(day_row["Close"])

        bars = intraday_map.get(sym)
        if bars is not None and not bars.empty:
            sim = _simulate_5m_sr_trade(
                bars=bars,
                prev_high=prev_high,
                prev_low=prev_low,
                prev_close=prev_close,
                zone_tol_pct=zone_tol_pct,
                level_filter=level_filter,
                direction_filter=eff_direction,
                sl_buffer_pct=sl_buffer_pct,
                target_mode=target_mode,
                rr_mult=rr_mult,
                setup_mode=setup_mode,
                entry_window=entry_window,
                vwap_ema_filter=vwap_ema_filter,
                price_action=price_action,
                double_pattern=double_pattern,
            )
            if sim is None:
                continue
        else:
            # Cannot evaluate 5m entry window or tight 0.50% 1:1 intraday order without 5m bars
            if entry_window != "ALL" or target_mode == "fixed_05":
                continue
            # Daily OHLC fallback for dates outside 5m window
            match = _detect_sr_setup(
                prev_high=prev_high,
                prev_low=prev_low,
                prev_close=prev_close,
                today_open=day_open,
                today_high=day_high,
                today_low=day_low,
                ltp=day_close,
                zone_tol_pct=zone_tol_pct,
                level_filter=level_filter,
                direction_filter=eff_direction,
                sl_buffer_pct=sl_buffer_pct,
                target_mode=target_mode,
                rr_mult=rr_mult,
                setup_mode=setup_mode,
            )
            if match is None:
                continue

            if match["signal"] == "BUY":
                hit_tgt = day_high >= match["target_price"]
                hit_sl = day_low <= match["stop_loss"]
            else:
                hit_tgt = day_low <= match["target_price"]
                hit_sl = day_high >= match["stop_loss"]

            if hit_sl and hit_tgt:
                outcome = "FAILED"
                exit_price = match["stop_loss"]
                pnl = -match["sl_pct"]
                note = "Daily OHLC (Both Touched)"
            elif hit_sl:
                outcome = "FAILED"
                exit_price = match["stop_loss"]
                pnl = -match["sl_pct"]
                note = "Daily OHLC"
            elif hit_tgt:
                outcome = "TARGET_ACHIEVED"
                exit_price = match["target_price"]
                pnl = match["target_pct"]
                note = "Daily OHLC"
            else:
                exit_price = round_tick(day_close)
                if match["signal"] == "BUY":
                    pnl = (exit_price - match["entry_price"]) / match["entry_price"] * 100.0
                else:
                    pnl = (match["entry_price"] - exit_price) / match["entry_price"] * 100.0
                outcome = "EOD_PROFIT" if pnl > 0 else "EOD_LOSS"
                note = "Daily OHLC"

            sim = {
                "signal": match["signal"],
                "setup_type": match["setup_type"],
                "ref_level": match["ref_level"],
                "entry_time": "Intraday",
                "entry_price": match["entry_price"],
                "target_price": match["target_price"],
                "stop_loss": match["stop_loss"],
                "target_pct": match["target_pct"],
                "sl_pct": match["sl_pct"],
                "risk_reward": match["risk_reward"],
                "outcome": outcome,
                "hit_time": "EOD" if outcome.startswith("EOD") else "Intraday",
                "exit_price": round_tick(exit_price),
                "pnl_pct": round(pnl, 2),
                "resolution": note,
            }

        entry_hm = sim.get("entry_time")
        hm_arg = entry_hm if (entry_hm and ":" in str(entry_hm)) else None
        sec_chg = get_index_change_at(sec_key, target_date_str, hm_arg, sec_daily, sec_intra)
        n50_chg = get_index_change_at("NIFTY50", target_date_str, hm_arg, sec_daily, sec_intra)
        if sector_align:
            if sec_chg is None:
                continue
            if sim["signal"] == "BUY" and sec_chg <= 0:
                continue
            if sim["signal"] == "SELL" and sec_chg >= 0:
                continue

        ref_lvl = sim.get("ref_level") or prev_low
        ref_dist_pct = abs(sim["entry_price"] - ref_lvl) / ref_lvl * 100.0 if ref_lvl > 0 else 0.35
        ema_dist_pct = abs(prev_close - daily_ema20) / daily_ema20 * 100.0 if daily_ema20 > 0 else 2.0
        sl_score = 50
        if sim.get("entry_time", "00:00") >= "10:00":
            sl_score += 15
        if ref_dist_pct <= 0.25:
            sl_score += 15
        elif ref_dist_pct <= 0.35:
            sl_score += 8
        if prev_range_pct >= 1.5:
            sl_score += 10
        if ema_dist_pct <= 2.0:
            sl_score += 10
        sl_score = min(98, sl_score)

        rows.append(
            {
                "symbol": sym,
                "security": item["security"],
                "sector": sec_key,
                "sector_chg_pct": sec_chg,
                "nifty_chg_pct": n50_chg,
                "prev_high": round_tick(prev_high),
                "prev_low": round_tick(prev_low),
                "prev_close": round_tick(prev_close),
                "prev_range_pct": round(prev_range_pct, 2),
                "day_open": round_tick(day_open),
                "day_high": round_tick(day_high),
                "day_low": round_tick(day_low),
                "day_close": round_tick(day_close),
                "score": sl_score,
                "reasons": [
                    f"{sim.get('setup_type', 'S/R')} @ {sim.get('entry_time', '')} (Dist {ref_dist_pct:.2f}%)",
                    f"EMA20 Dist {ema_dist_pct:.2f}% · Prev Range {prev_range_pct:.2f}%",
                ],
                **sim,
            }
        )

    total = len(rows)
    targets = sum(1 for r in rows if r["outcome"] == "TARGET_ACHIEVED")
    failed = sum(1 for r in rows if r["outcome"] == "FAILED")
    eod_profit = sum(1 for r in rows if r["outcome"] == "EOD_PROFIT")
    eod_loss = sum(1 for r in rows if r["outcome"] == "EOD_LOSS")
    wins = targets + eod_profit
    accuracy_pct = round((wins / total) * 100.0, 1) if total > 0 else 0.0
    strict_target_pct = round((targets / total) * 100.0, 1) if total > 0 else 0.0
    avg_pnl = round(sum(r["pnl_pct"] for r in rows) / total, 2) if total > 0 else 0.0
    net_pnl = round(sum(r["pnl_pct"] for r in rows), 2)

    return {
        "valid_trading_day": True,
        "date": target_date_str,
        "resolution_mode": "5-Minute Intraday Candles" if using_5m else "Daily OHLC (Outside 55-Day 5m Window)",
        "summary": {
            "total_suggested": total,
            "targets_achieved": targets,
            "failed_sl": failed,
            "eod_profit": eod_profit,
            "eod_loss": eod_loss,
            "accuracy_pct": accuracy_pct,
            "strict_target_pct": strict_target_pct,
            "avg_pnl_pct": avg_pnl,
            "net_pnl_pct": net_pnl,
        },
        "results": rows,
    }


def run_sr_backtest_range(
    start_date_str: str,
    end_date_str: str,
    universe: List[Dict[str, str]],
    daily_map: Dict[str, pd.DataFrame],
    zone_tol_pct: float = 0.35,
    min_range_pct: float = 0.75,
    max_range_pct: float = 6.0,
    level_filter: str = "HL_ONLY",
    direction: str = "ALL",
    sl_buffer_pct: float = 0.40,
    target_mode: str = "fixed_05",
    rr_mult: float = 1.5,
    setup_mode: str = "SR_ONLY",
    entry_window: str = "BEFORE_12",
    vwap_ema_filter: bool = True,
    daily_trend_filter: bool = True,
    sector_filter: str = "ALL",
    sector_align: bool = False,
    price_action: bool = True,
    double_pattern: bool = False,
) -> Dict:
    """Run Nifty 50 S/R backtest across all trading dates in [start_date_str, end_date_str]."""
    if start_date_str > end_date_str:
        start_date_str, end_date_str = end_date_str, start_date_str

    available_dates = get_available_trading_dates(daily_map)
    range_dates = [d for d in available_dates if start_date_str <= d <= end_date_str]
    if not range_dates:
        return {
            "valid_trading_day": False,
            "date": f"{start_date_str} → {end_date_str}",
            "message": f"No NSE trading days found between {start_date_str} and {end_date_str}.",
            "nearest_dates": available_dates[-5:],
        }

    # Cap to last 60 trading days in range so UI stays responsive
    range_dates = range_dates[-60:]
    all_rows: List[Dict] = []
    resolutions = set()

    for d_str in range_dates:
        rep = run_sr_backtest_for_date(
            target_date_str=d_str,
            universe=universe,
            daily_map=daily_map,
            zone_tol_pct=zone_tol_pct,
            min_range_pct=min_range_pct,
            max_range_pct=max_range_pct,
            level_filter=level_filter,
            direction=direction,
            sl_buffer_pct=sl_buffer_pct,
            target_mode=target_mode,
            rr_mult=rr_mult,
            setup_mode=setup_mode,
            entry_window=entry_window,
            vwap_ema_filter=vwap_ema_filter,
            daily_trend_filter=daily_trend_filter,
            sector_filter=sector_filter,
            sector_align=sector_align,
            price_action=price_action,
            double_pattern=double_pattern,
        )
        if not rep.get("valid_trading_day"):
            continue
        resolutions.add(rep.get("resolution_mode", ""))
        for r in rep.get("results", []):
            item = dict(r)
            item["date"] = d_str
            all_rows.append(item)

    total = len(all_rows)
    targets = sum(1 for r in all_rows if r["outcome"] == "TARGET_ACHIEVED")
    failed = sum(1 for r in all_rows if r["outcome"] == "FAILED")
    eod_profit = sum(1 for r in all_rows if r["outcome"] == "EOD_PROFIT")
    eod_loss = sum(1 for r in all_rows if r["outcome"] == "EOD_LOSS")
    wins = targets + eod_profit
    accuracy_pct = round((wins / total) * 100.0, 1) if total > 0 else 0.0
    strict_target_pct = round((targets / total) * 100.0, 1) if total > 0 else 0.0
    avg_pnl = round(sum(r["pnl_pct"] for r in all_rows) / total, 2) if total > 0 else 0.0
    net_pnl = round(sum(r["pnl_pct"] for r in all_rows), 2)

    all_rows.sort(key=lambda r: (r["date"], r.get("entry_time", "")), reverse=True)

    return {
        "valid_trading_day": True,
        "is_range": True,
        "date": f"{range_dates[0]} → {range_dates[-1]}",
        "start_date": range_dates[0],
        "end_date": range_dates[-1],
        "days_tested": len(range_dates),
        "resolution_mode": " / ".join(sorted(resolutions)) if resolutions else "5-Minute Intraday Candles",
        "summary": {
            "total_suggested": total,
            "targets_achieved": targets,
            "failed_sl": failed,
            "eod_profit": eod_profit,
            "eod_loss": eod_loss,
            "accuracy_pct": accuracy_pct,
            "strict_target_pct": strict_target_pct,
            "avg_pnl_pct": avg_pnl,
            "net_pnl_pct": net_pnl,
        },
        "results": all_rows,
    }


def get_nifty50_movers_for_slot(
    universe: List[Dict[str, str]],
    daily_map: Dict[str, pd.DataFrame],
    target_date_str: Optional[str] = None,
    time_slot: Optional[str] = None,
    top_n: int = 10,
) -> Dict:
    """
    Compute Top Gainers & Top Losers among Nifty 50 stocks at a specific 5-minute
    interval (`HH:MM`) on either the current trading day or a historical date.
    """
    available_dates = get_available_trading_dates(daily_map)
    if not available_dates:
        return {"valid": False, "message": "No daily market data loaded."}

    symbols = [u["symbol"] for u in universe]
    latest_5m_map = fetch_latest_intraday_5m(symbols)
    latest_5m_date_str = ""
    for df5 in latest_5m_map.values():
        if df5 is not None and not df5.empty:
            d_s = df5.index[-1].strftime("%Y-%m-%d")
            if d_s > latest_5m_date_str:
                latest_5m_date_str = d_s

    chosen_date = target_date_str or latest_5m_date_str or available_dates[-1]
    try:
        target_dt = datetime.strptime(chosen_date, "%Y-%m-%d").date()
    except ValueError:
        return {"valid": False, "message": "Invalid date format. Use YYYY-MM-DD."}

    target_ts = pd.Timestamp(target_dt)

    # Prefer latest 5m cache if chosen_date is in latest_5m_map, else fetch historical 5m for that date
    intraday_for_day: Dict[str, pd.DataFrame] = {}
    if latest_5m_map:
        for sym, df5 in latest_5m_map.items():
            if df5 is not None and not df5.empty:
                day_bars = df5[df5.index.normalize() == target_ts]
                if not day_bars.empty:
                    intraday_for_day[sym] = day_bars

    if not intraday_for_day:
        intraday_for_day = fetch_intraday_5m_for_date(symbols, target_dt)

    if not intraday_for_day:
        return {
            "valid": False,
            "date": chosen_date,
            "message": f"No 5-minute intraday data available for {chosen_date} (only last ~55 trading days have 5m bars).",
            "nearest_dates": available_dates[-10:][::-1],
        }

    # Collect all 5m HH:MM slots
    slot_set = set()
    for day_bars in intraday_for_day.values():
        for ts in day_bars.index:
            slot_set.add(ts.strftime("%H:%M"))
    available_slots = sorted(slot_set)
    if not available_slots:
        return {"valid": False, "date": chosen_date, "message": f"No 5m slots found for {chosen_date}."}

    if time_slot and time_slot in available_slots:
        selected_slot = time_slot
    elif time_slot:
        le_slots = [s for s in available_slots if s <= time_slot]
        selected_slot = le_slots[-1] if le_slots else available_slots[0]
    else:
        selected_slot = available_slots[-1]

    movers: List[Dict] = []
    for item in universe:
        sym = item["symbol"]
        day_bars = intraday_for_day.get(sym)
        df = daily_map.get(sym)
        if day_bars is None or day_bars.empty or df is None:
            continue

        prev_df = df[df.index < target_ts]
        if prev_df.empty:
            continue
        prev_close = float(prev_df["Close"].iloc[-1])
        if prev_close <= 0:
            continue

        # Bars up to selected_slot
        hm_series = day_bars.index.strftime("%H:%M")
        upto = day_bars[hm_series <= selected_slot]
        if upto.empty:
            continue

        bar = upto.iloc[-1]
        price = float(bar["Close"])
        bar_open = float(bar["Open"])
        bar_high = float(bar["High"])
        bar_low = float(bar["Low"])
        slot_vol = int(bar["Volume"]) if "Volume" in bar and pd.notna(bar["Volume"]) else 0
        day_open = float(upto["Open"].iloc[0])
        high_till = float(upto["High"].max())
        low_till = float(upto["Low"].min())

        chg_abs = price - prev_close
        chg_pct = (chg_abs / prev_close) * 100.0
        slot_chg_pct = ((price - bar_open) / bar_open) * 100.0 if bar_open > 0 else 0.0

        movers.append(
            {
                "symbol": sym,
                "security": item["security"],
                "slot": upto.index[-1].strftime("%H:%M"),
                "price": round_tick(price),
                "prev_close": round_tick(prev_close),
                "change_abs": round(chg_abs, 2),
                "change_pct": round(chg_pct, 2),
                "slot_chg_pct": round(slot_chg_pct, 2),
                "day_open": round_tick(day_open),
                "high_till": round_tick(high_till),
                "low_till": round_tick(low_till),
                "bar_high": round_tick(bar_high),
                "bar_low": round_tick(bar_low),
                "volume": slot_vol,
            }
        )

    movers_desc = sorted(movers, key=lambda x: x["change_pct"], reverse=True)
    movers_asc = sorted(movers, key=lambda x: x["change_pct"])

    return {
        "valid": True,
        "date": chosen_date,
        "selected_slot": selected_slot,
        "available_slots": available_slots,
        "total_stocks": len(movers),
        "gainers": movers_desc[:top_n],
        "losers": movers_asc[:top_n],
        "advancers": sum(1 for m in movers if m["change_pct"] > 0),
        "decliners": sum(1 for m in movers if m["change_pct"] < 0),
    }
