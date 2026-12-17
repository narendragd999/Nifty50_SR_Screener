from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


def round_tick(price: float, tick: float = 0.05) -> float:
    return round(round(price / tick) * tick, 2)


def compute_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high = df["High"]
    low = df["Low"]
    prev_close = df["Close"].shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()


def compute_adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high = df["High"]
    low = df["Low"]
    close = df["Close"]
    up = high.diff()
    dn = -low.diff()
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = pd.concat(
        [high - low, (high - close.shift(1)).abs(), (low - close.shift(1)).abs()],
        axis=1,
    ).max(axis=1)
    atr = tr.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    pdi = 100.0 * pd.Series(pdm, index=df.index).ewm(alpha=1.0 / period, adjust=False).mean() / atr
    mdi = 100.0 * pd.Series(mdm, index=df.index).ewm(alpha=1.0 / period, adjust=False).mean() / atr
    dx = 100.0 * (pdi - mdi).abs() / (pdi + mdi).replace(0.0, np.nan)
    return dx.ewm(alpha=1.0 / period, adjust=False).mean().fillna(0.0)


@dataclass
class StockSuggestion:
    symbol: str
    security: str
    signal: str  # "BUY" or "SELL"
    score: int
    ref_close: float
    entry_price: float
    target_price: float
    stop_loss: float
    target_pct: float
    sl_pct: float
    risk_reward: float
    atr14: float
    atr_pct: float
    rsi14: float
    vol_ratio: float
    ema9: float
    ema21: float
    ema50: float
    prev_high: float
    prev_low: float
    reasons: List[str]
    as_of_date: str

    def to_dict(self) -> Dict:
        return asdict(self)


def score_stock(
    symbol: str,
    security: str,
    hist: pd.DataFrame,
    entry_anchor: Optional[float] = None,
    direction_filter: str = "ALL",
    min_score: int = 45,
    target_atr_mult: float = 0.65,
    sl_atr_mult: float = 0.75,
    conviction_mode: bool = True,
    strategy_mode: str = "profit_2pct",
) -> Optional[StockSuggestion]:
    """
    Evaluate a single stock using strictly historical daily OHLCV (`hist`).
    `entry_anchor` is the Day-D Open price during backtesting (or None for live/next-session,
    which defaults to `last_close`).
    `strategy_mode`:
      - "swing_1m": 1-month positional pullback-in-uptrend (59% acc over 228d, fast <=1W goal)
      - "profit_2pct": intraday >= 2.0% target oriented (ATR% >= 3.0%, Vol >= 1.5x, ADX >= 22)
      - "high_conviction": intraday ~1% quick ATR target (ATR% >= 1.2%, Vol >= 1.4x, ADX >= 22)
      - "standard": broader multi-factor intraday scoring for more picks
    """
    if hist is None or len(hist) < 55:
        return None

    mode = strategy_mode.lower() if strategy_mode else ("high_conviction" if conviction_mode else "standard")

    close = hist["Close"]
    high = hist["High"]
    low = hist["Low"]
    vol = hist["Volume"]

    last_close = float(close.iloc[-1])
    last_open = float(hist["Open"].iloc[-1])
    last_high = float(high.iloc[-1])
    last_low = float(low.iloc[-1])
    last_vol = float(vol.iloc[-1])

    min_price = 30.0 if mode in ("swing_1m", "profit_2pct", "high_conviction") else 20.0
    if last_close < min_price:
        return None

    avg_vol20 = float(vol.iloc[-20:].mean())
    min_avg_vol = 100_000 if mode in ("swing_1m", "profit_2pct", "high_conviction") else 50_000
    if avg_vol20 < min_avg_vol:
        return None

    ema9 = float(close.ewm(span=9, adjust=False).mean().iloc[-1])
    ema21 = float(close.ewm(span=21, adjust=False).mean().iloc[-1])
    ema50 = float(close.ewm(span=50, adjust=False).mean().iloc[-1])
    ema200 = float(close.ewm(span=200, adjust=False).mean().iloc[-1]) if len(close) >= 200 else ema50
    rsi14 = float(compute_rsi(close, 14).iloc[-1])
    atr14 = float(compute_atr(hist, 14).iloc[-1])
    adx14 = float(compute_adx(hist, 14).iloc[-1])
    ret5 = float((last_close / float(close.iloc[-6]) - 1.0) * 100.0) if len(close) >= 6 else 0.0

    if mode == "swing_1m":
        if len(hist) < 205:
            return None
        if not (last_close > ema200 and ema50 > ema200):
            return None
        if last_close <= last_open:
            return None

        low20 = float(low.iloc[-20:].min())
        low50 = float(low.iloc[-50:].min())
        if low20 <= low50 * 1.01:
            return None  # Must be a Higher-Low structure above 50D low

        near_sup = (last_low <= low20 * 1.02) or (abs(last_low - ema50) / ema50 <= 0.015)
        if not near_sup or not (32.0 <= rsi14 <= 50.0):
            return None

        day_rng = last_high - last_low
        cpos = (last_close - last_low) / day_rng if day_rng > 0 else 0.5
        if cpos < 0.60:
            return None

        if direction_filter.upper() == "SELL":
            return None
        if entry_anchor is not None:
            gap_pct = (float(entry_anchor) - last_close) / last_close * 100.0
            if not (-1.0 <= gap_pct <= 1.5):
                return None

        atr_pct = (atr14 / last_close) * 100.0 if atr14 > 0 else 2.0
        vol_ratio = last_vol / avg_vol20 if avg_vol20 > 0 else 1.0
        dist_200 = (last_close - ema200) / ema200 * 100.0
        lwick = (min(last_open, last_close) - last_low) / day_rng if day_rng > 0 else 0.0
        score = int(min(100, round(52 + (52.0 - rsi14) * 1.2 + cpos * 18 + lwick * 18)))
        if score < min_score:
            return None

        entry = float(entry_anchor) if entry_anchor is not None else last_close
        entry_rounded = round_tick(entry)
        # 4.5% target (fast <= 1 week goal) with 5.0% closing-basis stop-loss over 1-month hold
        target_price = round_tick(entry_rounded * 1.045)
        stop_loss = round_tick(entry_rounded * 0.950)
        reasons = [
            f"Higher-Low Structure (>50D Low)",
            f"Support Bounce (20D Low / EMA50)",
            f"Strong Rejection ({cpos*100:.0f}% Range · RSI {rsi14:.1f})",
            f"1M Hold · Fast ≤1W Goal (+4.5%)",
        ]
        return StockSuggestion(
            symbol=symbol,
            security=security,
            signal="BUY",
            score=score,
            ref_close=round_tick(last_close),
            entry_price=entry_rounded,
            target_price=target_price,
            stop_loss=stop_loss,
            target_pct=4.5,
            sl_pct=5.0,
            risk_reward=0.9,
            atr14=round(atr14, 2),
            atr_pct=round(atr_pct, 2),
            rsi14=round(rsi14, 1),
            vol_ratio=round(vol_ratio, 2),
            ema9=round(ema9, 2),
            ema21=round(ema21, 2),
            ema50=round(ema50, 2),
            prev_high=round_tick(last_high),
            prev_low=round_tick(last_low),
            reasons=reasons,
            as_of_date=hist.index[-1].strftime("%Y-%m-%d"),
        )

    if np.isnan(atr14) or atr14 <= 0:
        return None

    atr_pct = (atr14 / last_close) * 100.0
    if mode == "profit_2pct":
        if atr_pct < 3.0 or atr_pct > 7.5:
            return None
    elif mode == "high_conviction":
        if atr_pct < 1.2:
            return None
    else:
        if atr_pct < 1.0:
            return None

    vol_ratio = last_vol / avg_vol20 if avg_vol20 > 0 else 1.0
    high10 = float(high.iloc[-10:].max())
    low10 = float(low.iloc[-10:].min())
    day_range = last_high - last_low
    close_pos = (last_close - last_low) / day_range if day_range > 0 else 0.5

    ranges7 = (high.iloc[-7:] - low.iloc[-7:]).values
    nr7 = bool(len(ranges7) == 7 and ranges7[-1] <= np.min(ranges7))

    if mode in ("profit_2pct", "high_conviction"):
        min_vol_req = 1.5 if mode == "profit_2pct" else 1.4
        if vol_ratio < min_vol_req or adx14 < 22.0:
            return None

        rsi_hi = 74.0 if mode == "profit_2pct" else 72.0
        rsi_lo_bear = 26.0 if mode == "profit_2pct" else 28.0
        ret_req = 1.5 if mode == "profit_2pct" else 1.0

        bull_ok = (
            ema9 > ema21 > ema50
            and 55.0 <= rsi14 <= rsi_hi
            and ret5 > ret_req
            and last_close >= high10 * 0.985
        )
        bear_ok = (
            ema9 < ema21 < ema50
            and rsi_lo_bear <= rsi14 <= 45.0
            and ret5 < -ret_req
            and last_close <= low10 * 1.015
        )

        dir_filter = direction_filter.upper()
        if dir_filter == "BUY" and not bull_ok:
            return None
        if dir_filter == "SELL" and not bear_ok:
            return None
        if not bull_ok and not bear_ok:
            return None

        signal = "BUY" if bull_ok else "SELL"
        if dir_filter == "SELL":
            signal = "SELL"

        if entry_anchor is not None:
            gap_pct = (float(entry_anchor) - last_close) / last_close * 100.0
            if signal == "BUY" and not (-0.3 <= gap_pct <= 1.2):
                return None
            if signal == "SELL" and not (-1.2 <= gap_pct <= 0.3):
                return None

        score = int(
            min(
                100,
                round(
                    52
                    + min(24, (vol_ratio - 1.0) * 11)
                    + min(14, (adx14 - 20) * 0.7)
                    + min(10, atr_pct * 1.8)
                ),
            )
        )
        reasons = [
            f"EMA Stack ({'9>21>50' if signal == 'BUY' else '9<21<50'})",
            f"ADX {adx14:.1f} · ATR {atr_pct:.1f}%",
            f"Vol Surge {vol_ratio:.2f}x",
            f"5D {ret5:+.1f}% · RSI {rsi14:.1f}",
        ]
        if score < min_score:
            return None

        entry = float(entry_anchor) if entry_anchor is not None else last_close
        if mode == "profit_2pct":
            raw_target_dist = max(entry * 0.020, min(entry * 0.045, target_atr_mult * atr14))
            raw_sl_dist = max(entry * 0.020, min(entry * 0.030, sl_atr_mult * atr14))
        else:
            raw_target_dist = max(entry * 0.006, min(entry * 0.040, target_atr_mult * atr14))
            raw_sl_dist = max(entry * 0.005, min(entry * 0.030, sl_atr_mult * atr14))

        target_price = round_tick(entry + raw_target_dist if signal == "BUY" else entry - raw_target_dist)
        stop_loss = round_tick(entry - raw_sl_dist if signal == "BUY" else entry + raw_sl_dist)
        entry_rounded = round_tick(entry)
        actual_target_dist = abs(target_price - entry_rounded)
        actual_sl_dist = abs(entry_rounded - stop_loss)
        if actual_sl_dist <= 0:
            return None

        return StockSuggestion(
            symbol=symbol,
            security=security,
            signal=signal,
            score=score,
            ref_close=round_tick(last_close),
            entry_price=entry_rounded,
            target_price=target_price,
            stop_loss=stop_loss,
            target_pct=round((actual_target_dist / entry_rounded) * 100.0, 2),
            sl_pct=round((actual_sl_dist / entry_rounded) * 100.0, 2),
            risk_reward=round(actual_target_dist / actual_sl_dist, 2),
            atr14=round(atr14, 2),
            atr_pct=round(atr_pct, 2),
            rsi14=round(rsi14, 1),
            vol_ratio=round(vol_ratio, 2),
            ema9=round(ema9, 2),
            ema21=round(ema21, 2),
            ema50=round(ema50, 2),
            prev_high=round_tick(last_high),
            prev_low=round_tick(last_low),
            reasons=reasons,
            as_of_date=hist.index[-1].strftime("%Y-%m-%d"),
        )

    # --- Bullish Scoring ---
    bull_score = 0
    bull_reasons: List[str] = []

    if ema9 > ema21 > ema50:
        bull_score += 22
        bull_reasons.append("Bullish EMA Stack (9>21>50)")
    elif ema9 > ema21:
        bull_score += 12
        bull_reasons.append("EMA9 > EMA21")

    if last_close > ema21:
        bull_score += 8

    if 55.0 <= rsi14 <= 72.0:
        bull_score += 18
        bull_reasons.append(f"RSI Momentum ({rsi14:.1f})")
    elif 50.0 <= rsi14 < 55.0:
        bull_score += 10

    if vol_ratio >= 1.8:
        bull_score += 20
        bull_reasons.append(f"High Volume Surge ({vol_ratio:.2f}x)")
    elif vol_ratio >= 1.3:
        bull_score += 12
        bull_reasons.append(f"Above-Avg Volume ({vol_ratio:.2f}x)")
    elif vol_ratio >= 1.05:
        bull_score += 5

    if last_close >= high10 * 0.99:
        bull_score += 15
        bull_reasons.append("Near 10D High Breakout")
    if close_pos >= 0.70:
        bull_score += 10
        bull_reasons.append("Strong Close Near High")

    if 1.5 <= atr_pct <= 5.5:
        bull_score += 10
    if nr7:
        bull_score += 5
        bull_reasons.append("NR7 Volatility Squeeze")

    # --- Bearish Scoring ---
    bear_score = 0
    bear_reasons: List[str] = []

    if ema9 < ema21 < ema50:
        bear_score += 22
        bear_reasons.append("Bearish EMA Stack (9<21<50)")
    elif ema9 < ema21:
        bear_score += 12
        bear_reasons.append("EMA9 < EMA21")

    if last_close < ema21:
        bear_score += 8

    if 28.0 <= rsi14 <= 45.0:
        bear_score += 18
        bear_reasons.append(f"Bearish RSI ({rsi14:.1f})")
    elif 45.0 < rsi14 <= 50.0:
        bear_score += 10

    if vol_ratio >= 1.8:
        bear_score += 20
        bear_reasons.append(f"High Volume Surge ({vol_ratio:.2f}x)")
    elif vol_ratio >= 1.3:
        bear_score += 12
        bear_reasons.append(f"Above-Avg Volume ({vol_ratio:.2f}x)")
    elif vol_ratio >= 1.05:
        bear_score += 5

    if last_close <= low10 * 1.01:
        bear_score += 15
        bear_reasons.append("Near 10D Low Breakdown")
    if close_pos <= 0.30:
        bear_score += 10
        bear_reasons.append("Weak Close Near Low")

    if 1.5 <= atr_pct <= 5.5:
        bear_score += 10
    if nr7:
        bear_score += 5
        bear_reasons.append("NR7 Volatility Squeeze")

    # Determine direction
    dir_filter = direction_filter.upper()
    if dir_filter == "BUY":
        signal, score, reasons = "BUY", bull_score, bull_reasons
    elif dir_filter == "SELL":
        signal, score, reasons = "SELL", bear_score, bear_reasons
    else:
        if bull_score >= bear_score:
            signal, score, reasons = "BUY", bull_score, bull_reasons
        else:
            signal, score, reasons = "SELL", bear_score, bear_reasons

    score = min(100, score)
    if score < min_score:
        return None

    entry = float(entry_anchor) if entry_anchor is not None else last_close

    # Guard against >4% overnight gap exhaustion when entry_anchor is provided
    if entry_anchor is not None:
        gap_pct = abs(entry - last_close) / last_close * 100.0
        if gap_pct > 4.0:
            return None

    raw_target_dist = max(entry * 0.007, min(entry * 0.045, target_atr_mult * atr14))
    raw_sl_dist = max(entry * 0.004, min(entry * 0.030, sl_atr_mult * atr14))

    if signal == "BUY":
        target_price = round_tick(entry + raw_target_dist)
        stop_loss = round_tick(entry - raw_sl_dist)
    else:
        target_price = round_tick(entry - raw_target_dist)
        stop_loss = round_tick(entry + raw_sl_dist)

    entry_rounded = round_tick(entry)
    actual_target_dist = abs(target_price - entry_rounded)
    actual_sl_dist = abs(entry_rounded - stop_loss)

    if actual_sl_dist <= 0:
        return None

    target_pct = round((actual_target_dist / entry_rounded) * 100.0, 2)
    sl_pct = round((actual_sl_dist / entry_rounded) * 100.0, 2)
    rr = round(actual_target_dist / actual_sl_dist, 2)

    if not reasons:
        reasons = [f"ATR Volatility {atr_pct:.1f}%", f"RSI {rsi14:.1f}"]

    return StockSuggestion(
        symbol=symbol,
        security=security,
        signal=signal,
        score=score,
        ref_close=round_tick(last_close),
        entry_price=entry_rounded,
        target_price=target_price,
        stop_loss=stop_loss,
        target_pct=target_pct,
        sl_pct=sl_pct,
        risk_reward=rr,
        atr14=round(atr14, 2),
        atr_pct=round(atr_pct, 2),
        rsi14=round(rsi14, 1),
        vol_ratio=round(vol_ratio, 2),
        ema9=round(ema9, 2),
        ema21=round(ema21, 2),
        ema50=round(ema50, 2),
        prev_high=round_tick(last_high),
        prev_low=round_tick(last_low),
        reasons=reasons[:4],
        as_of_date=hist.index[-1].strftime("%Y-%m-%d"),
    )


def generate_live_suggestions(
    universe: List[Dict[str, str]],
    data_map: Dict[str, pd.DataFrame],
    top_n: int = 10,
    direction: str = "ALL",
    min_score: int = 45,
    target_atr_mult: float = 0.65,
    sl_atr_mult: float = 0.75,
    conviction_mode: bool = True,
    strategy_mode: str = "swing_1m",
) -> Tuple[List[Dict], Optional[str]]:
    """Generate ranked intraday suggestions using all available data up to the latest session."""
    suggestions: List[StockSuggestion] = []
    latest_date: Optional[str] = None

    for item in universe:
        sym = item["symbol"]
        df = data_map.get(sym)
        if df is None or df.empty:
            continue
        dt_str = df.index[-1].strftime("%Y-%m-%d")
        if latest_date is None or dt_str > latest_date:
            latest_date = dt_str

        sug = score_stock(
            symbol=sym,
            security=item["security"],
            hist=df,
            entry_anchor=None,
            direction_filter=direction,
            min_score=min_score,
            target_atr_mult=target_atr_mult,
            sl_atr_mult=sl_atr_mult,
            conviction_mode=conviction_mode,
            strategy_mode=strategy_mode,
        )
        if sug is not None:
            suggestions.append(sug)

    suggestions.sort(key=lambda s: (s.score, s.vol_ratio), reverse=True)
    return [s.to_dict() for s in suggestions[:top_n]], latest_date
