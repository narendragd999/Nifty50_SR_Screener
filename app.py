from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd
from fastapi import Body, FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from engine.backtest import run_backtest_for_date
from engine.market_data import (
    clear_cache,
    fetch_daily_data,
    fetch_intraday_5m_for_date,
    fetch_latest_intraday_5m,
    fetch_nifty50_daily_data,
    get_available_trading_dates,
    get_latest_intraday_cache_meta,
    load_nifty50_universe,
    load_universe,
)
from engine.nifty50_sr import (
    get_nifty50_movers_for_slot,
    run_sr_backtest_for_date,
    run_sr_backtest_range,
    screen_nifty50_sr,
)
from engine.notifier import (
    get_public_telegram_config,
    notify_new_setups,
    save_telegram_config,
    send_test_telegram,
)
from engine.sectors import get_live_sector_snapshots, get_sector_for_symbol
from engine.strategy import generate_live_suggestions
from engine.trade_log import (
    clear_trade_log,
    delete_trade_entry,
    evaluate_open_trades,
    get_trade_log,
    log_screener_setups,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="NSE Intraday Equity Suggestions & Backtest", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_STATE: Dict[str, object] = {
    "universe": None,
    "data_map": None,
    "n50_universe": None,
    "n50_data_map": None,
}


def _get_universe() -> List[Dict[str, str]]:
    if _STATE["universe"] is None:
        _STATE["universe"] = load_universe()
    return _STATE["universe"]  # type: ignore[return-value]


def _get_data_map(force_refresh: bool = False) -> Dict[str, pd.DataFrame]:
    if force_refresh or _STATE["data_map"] is None:
        universe = _get_universe()
        _STATE["data_map"] = fetch_daily_data(universe, force_refresh=force_refresh)
    return _STATE["data_map"]  # type: ignore[return-value]


def _get_n50_universe() -> List[Dict[str, str]]:
    if _STATE["n50_universe"] is None:
        _STATE["n50_universe"] = load_nifty50_universe()
    return _STATE["n50_universe"]  # type: ignore[return-value]


def _get_n50_data_map(force_refresh: bool = False) -> Dict[str, pd.DataFrame]:
    if force_refresh or _STATE["n50_data_map"] is None:
        universe = _get_n50_universe()
        _STATE["n50_data_map"] = fetch_nifty50_daily_data(universe, force_refresh=force_refresh)
    return _STATE["n50_data_map"]  # type: ignore[return-value]


@app.get("/")
def serve_suggestions_page():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/backtest")
def serve_backtest_page():
    return FileResponse(str(STATIC_DIR / "backtest.html"))


@app.get("/tradelog")
def serve_tradelog_page():
    return FileResponse(str(STATIC_DIR / "tradelog.html"))


@app.get("/movers")
def serve_movers_page():
    return FileResponse(str(STATIC_DIR / "movers.html"))


@app.get("/near-sr")
def serve_near_sr_page():
    return FileResponse(str(STATIC_DIR / "near_sr.html"))


@app.get("/indices")
def serve_indices_page():
    return FileResponse(str(STATIC_DIR / "indices.html"))


@app.get("/api/universe")
def api_universe():
    universe = _get_universe()
    return {"count": len(universe), "stocks": universe}


@app.get("/api/trading-dates")
def api_trading_dates():
    data_map = _get_data_map()
    dates = get_available_trading_dates(data_map)
    return {
        "count": len(dates),
        "min_date": dates[0] if dates else None,
        "max_date": dates[-1] if dates else None,
        "recent_dates": dates[-15:][::-1] if dates else [],
        "dates": dates,
    }


@app.get("/api/suggestions")
def api_suggestions(
    top_n: int = Query(10, ge=1, le=50),
    direction: str = Query("ALL", pattern="^(ALL|BUY|SELL)$"),
    min_score: int = Query(45, ge=0, le=100),
    target_atr_mult: float = Query(0.65, ge=0.25, le=2.5),
    sl_atr_mult: float = Query(0.75, ge=0.2, le=2.0),
    conviction: bool = Query(True),
    strategy_mode: str = Query("swing_1m", pattern="^(swing_1m|profit_2pct|high_conviction|standard)$"),
):
    universe = _get_universe()
    data_map = _get_data_map()
    suggestions, latest_date = generate_live_suggestions(
        universe=universe,
        data_map=data_map,
        top_n=top_n,
        direction=direction,
        min_score=min_score,
        target_atr_mult=target_atr_mult,
        sl_atr_mult=sl_atr_mult,
        conviction_mode=conviction,
        strategy_mode=strategy_mode,
    )
    return {
        "universe_count": len(universe),
        "loaded_tickers": len(data_map),
        "as_of_date": latest_date,
        "count": len(suggestions),
        "suggestions": suggestions,
    }


@app.get("/api/backtest")
def api_backtest(
    date: str = Query(..., description="Historical trading date YYYY-MM-DD"),
    top_n: int = Query(10, ge=1, le=50),
    direction: str = Query("ALL", pattern="^(ALL|BUY|SELL)$"),
    min_score: int = Query(45, ge=0, le=100),
    target_atr_mult: float = Query(0.65, ge=0.25, le=2.5),
    sl_atr_mult: float = Query(0.75, ge=0.2, le=2.0),
    conviction: bool = Query(True),
    strategy_mode: str = Query("swing_1m", pattern="^(swing_1m|profit_2pct|high_conviction|standard)$"),
):
    universe = _get_universe()
    data_map = _get_data_map()
    report = run_backtest_for_date(
        target_date_str=date,
        universe=universe,
        data_map=data_map,
        top_n=top_n,
        direction=direction,
        min_score=min_score,
        target_atr_mult=target_atr_mult,
        sl_atr_mult=sl_atr_mult,
        conviction_mode=conviction,
        strategy_mode=strategy_mode,
    )
    return JSONResponse(content=report)


@app.post("/api/cache/refresh")
def api_refresh_cache():
    clear_cache()
    _STATE["data_map"] = None
    _STATE["n50_data_map"] = None
    data_map = _get_data_map(force_refresh=True)
    dates = get_available_trading_dates(data_map)
    return {
        "status": "ok",
        "loaded_tickers": len(data_map),
        "latest_date": dates[-1] if dates else None,
    }


@app.get("/api/nifty50/trading-dates")
def api_nifty50_trading_dates():
    data_map = _get_n50_data_map()
    dates = get_available_trading_dates(data_map)
    return {
        "count": len(dates),
        "min_date": dates[0] if dates else None,
        "max_date": dates[-1] if dates else None,
        "recent_dates": dates[-15:][::-1] if dates else [],
        "dates": dates,
    }


@app.get("/api/nifty50/screener")
def api_nifty50_screener(
    zone_tol_pct: float = Query(0.20, ge=0.05, le=2.0),
    min_range_pct: float = Query(0.75, ge=0.0, le=5.0),
    max_range_pct: float = Query(6.0, ge=1.0, le=20.0),
    level_filter: str = Query("HL_ONLY", pattern="^(ALL|HL_ONLY|CLOSE_ONLY)$"),
    direction: str = Query("ALL", pattern="^(ALL|BUY|SELL)$"),
    sl_buffer_pct: float = Query(0.40, ge=0.10, le=2.0),
    target_mode: str = Query("fixed_05", pattern="^(prev_hl|rr|fixed_05)$"),
    rr_mult: float = Query(1.5, ge=1.0, le=4.0),
    setup_mode: str = Query("SR_ONLY", pattern="^(ALL|SR_ONLY|BREAKOUT_ONLY)$"),
    near_entry_pct: Optional[float] = Query(0.50, ge=0.0, le=5.0),
    entry_window: str = Query("AFTER_10_1300", pattern="^(AFTER_10_1300|MORNING_1300|BEFORE_12|MORNING_1230|ALL)$"),
    vwap_ema_filter: bool = Query(False),
    daily_trend_filter: bool = Query(True),
    sector_filter: str = Query("ALL"),
    sector_align: bool = Query(False),
    price_action: bool = Query(True),
    use_intraday: bool = Query(True),
    auto_log: bool = Query(True),
    force_refresh: bool = Query(False),
):
    universe = _get_n50_universe()
    daily_map = _get_n50_data_map()
    intraday_map = (
        fetch_latest_intraday_5m([u["symbol"] for u in universe], force_refresh=force_refresh)
        if use_intraday
        else None
    )
    results, latest_date = screen_nifty50_sr(
        universe=universe,
        daily_map=daily_map,
        intraday_map=intraday_map,
        zone_tol_pct=zone_tol_pct,
        min_range_pct=min_range_pct,
        max_range_pct=max_range_pct,
        level_filter=level_filter,
        direction=direction,
        sl_buffer_pct=sl_buffer_pct,
        target_mode=target_mode,
        rr_mult=rr_mult,
        setup_mode=setup_mode,
        near_entry_pct=near_entry_pct if near_entry_pct and near_entry_pct > 0 else None,
        entry_window=entry_window,
        vwap_ema_filter=vwap_ema_filter,
        daily_trend_filter=daily_trend_filter,
        sector_filter=sector_filter,
        sector_align=sector_align,
        price_action=price_action,
    )
    logged_new = 0
    evaluated_cnt = 0
    notified_count = 0
    confirmed_results = [
        r for r in results
        if r.get("status") != "WAIT CONFIRM" and int(r.get("score", 0)) >= 65
    ]
    if auto_log and confirmed_results:
        logged_new = log_screener_setups(confirmed_results, source="SCREENER")
        evaluated_cnt = evaluate_open_trades(daily_map=daily_map)
    if confirmed_results:
        notified_count = notify_new_setups(confirmed_results)
    cache_meta = get_latest_intraday_cache_meta()
    return {
        "universe_count": len(universe),
        "loaded_tickers": len(daily_map),
        "intraday_tickers": len(intraday_map) if intraday_map else 0,
        "as_of_date": latest_date,
        "fetched_at": cache_meta["fetched_at"],
        "cache_remaining_seconds": cache_meta["remaining_seconds"],
        "count": len(results),
        "logged_new": logged_new,
        "evaluated_cnt": evaluated_cnt,
        "notified_count": notified_count,
        "suggestions": results,
    }


_CHART_60D_CACHE: Dict[str, tuple] = {}


_WATCHLIST_INDICES = [
    {"symbol": "SENSEX", "name": "BSE SENSEX", "yf_ticker": "^BSESN"},
    {"symbol": "NIFTY50", "name": "NIFTY 50", "yf_ticker": "^NSEI"},
    {"symbol": "NIFTYBANK", "name": "NIFTY BANK", "yf_ticker": "^NSEBANK"},
    {"symbol": "NIFTYFINSERVICE", "name": "NIFTY FIN SERVICE", "yf_ticker": "NIFTY_FIN_SERVICE.NS"},
    {"symbol": "NIFTYNEXT50", "name": "NIFTY NEXT 50", "yf_ticker": "^NSMIDCP"},
    {"symbol": "NIFTYMIDSELECT", "name": "NIFTY MID SELECT", "yf_ticker": "NIFTY_MID_SELECT.NS"},
    {"symbol": "CRUDEOIL", "name": "CRUDEOIL FUT", "yf_ticker": "CL=F"},
    {"symbol": "USDINR", "name": "USDINR FUT", "yf_ticker": "INR=X"},
]
_WATCHLIST_YF_MAP = {w["symbol"]: w["yf_ticker"] for w in _WATCHLIST_INDICES}


@app.get("/api/nifty50/chart/{symbol}")
def api_nifty50_chart(
    symbol: str,
    days: int = Query(3, ge=1, le=999),
    tf: str = Query("5m", pattern="^(5m|15m|1d|1mo)$"),
    date: Optional[str] = Query(None, description="Optional end trading date YYYY-MM-DD"),
    live: bool = Query(False, description="Refresh latest intraday bars live"),
):
    import time
    import yfinance as yf

    sym = symbol.strip().upper()
    is_watchlist_idx = (
        sym in _WATCHLIST_YF_MAP
        or sym.startswith("^")
        or "." in sym
        or "=" in sym
    )
    yf_ticker = _WATCHLIST_YF_MAP.get(
        sym,
        sym if (sym.startswith("^") or "." in sym or "=" in sym) else f"{sym}.NS",
    )

    # Daily / Monthly candles from full available daily history
    if tf in ("1d", "1mo"):
        daily_map = _get_n50_data_map()
        ddf = daily_map.get(sym)
        if (ddf is None or ddf.empty) and is_watchlist_idx:
            try:
                ddf = yf.download(tickers=yf_ticker, period="2y", interval="1d", auto_adjust=True, progress=False)
                if isinstance(ddf.columns, pd.MultiIndex):
                    ddf.columns = ddf.columns.get_level_values(0)
            except Exception:
                ddf = None
        if ddf is None or ddf.empty:
            return JSONResponse(status_code=404, content={"error": f"No daily data for {sym}"})
        sub = ddf.copy()
        if date:
            try:
                target_ts = pd.Timestamp(pd.Timestamp(date).date())
                sub = sub[sub.index <= target_ts]
            except Exception:
                pass
        if sub.empty:
            return JSONResponse(status_code=404, content={"error": f"No daily data for {sym} up to {date}"})

        if tf == "1mo":
            sub = sub.resample("ME").agg(
                {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
            ).dropna(subset=["Close"])

        candles = []
        for ts, row in sub.iterrows():
            o, h, l, c = float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"])
            v = float(row["Volume"]) if "Volume" in row and pd.notna(row["Volume"]) else 0.0
            if pd.isna(o) or pd.isna(h) or pd.isna(l) or pd.isna(c):
                continue
            candles.append(
                {
                    "time": ts.strftime("%Y-%m") if tf == "1mo" else ts.strftime("%Y-%m-%d"),
                    "date": ts.strftime("%Y-%m-%d"),
                    "day_label": ts.strftime("%b %y") if tf == "1mo" else ts.strftime("%d %b"),
                    "hm": "",
                    "tf": tf,
                    "open": round(o, 2),
                    "high": round(h, 2),
                    "low": round(l, 2),
                    "close": round(c, 2),
                    "volume": int(v),
                }
            )
        return {"symbol": sym, "tf": tf, "days": len(candles), "count": len(candles), "candles": candles}

    # 5m / 15m intraday candles (up to 60 days max available from Yahoo Finance)
    df = None
    now = time.time()
    cached_entry = _CHART_60D_CACHE.get(sym)
    ttl = 10 if live else 300
    if cached_entry and (now - cached_entry[0]) < ttl:
        df = cached_entry[1]
    elif live and cached_entry and cached_entry[1] is not None and not cached_entry[1].empty:
        # Fast incremental 1d 5m merge onto cached 60d dataframe
        try:
            fresh = yf.download(tickers=yf_ticker, period="1d", interval="5m", auto_adjust=True, progress=False)
            if fresh is not None and not fresh.empty:
                if isinstance(fresh.columns, pd.MultiIndex):
                    fresh.columns = fresh.columns.get_level_values(0)
                if getattr(fresh.index, "tz", None) is not None:
                    fresh.index = fresh.index.tz_convert("Asia/Kolkata").tz_localize(None)
                fresh = fresh[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
                if not fresh.empty:
                    merged = pd.concat([cached_entry[1], fresh])
                    merged = merged[~merged.index.duplicated(keep="last")].sort_index()
                    df = merged
                    _CHART_60D_CACHE[sym] = (now, df)
        except Exception:
            df = cached_entry[1]

    if df is None:
        if days <= 5 and not date and not is_watchlist_idx:
            intraday_map = fetch_latest_intraday_5m([sym])
            df = intraday_map.get(sym)
        if df is None or df.empty or days > 5 or date or is_watchlist_idx:
            try:
                raw = yf.download(
                    tickers=yf_ticker,
                    period="60d",
                    interval="5m",
                    auto_adjust=True,
                    progress=False,
                )
                if raw is not None and not raw.empty:
                    if isinstance(raw.columns, pd.MultiIndex):
                        raw.columns = raw.columns.get_level_values(0)
                    if getattr(raw.index, "tz", None) is not None:
                        raw.index = raw.index.tz_convert("Asia/Kolkata").tz_localize(None)
                    raw = raw[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
                    if not raw.empty:
                        df = raw
                        _CHART_60D_CACHE[sym] = (now, df)
            except Exception:
                pass

    if (df is None or df.empty) and not date and not is_watchlist_idx:
        intraday_map = fetch_latest_intraday_5m([sym])
        df = intraday_map.get(sym)

    selected_dates = None
    if date and df is not None and not df.empty:
        try:
            target_ts = pd.Timestamp(pd.Timestamp(date).date())
            avail = sorted(df.index.normalize().unique())
            up_to = [d for d in avail if d <= target_ts]
            if up_to:
                selected_dates = set(up_to[-days:])
                df = df[df.index.normalize().isin(selected_dates)]
            else:
                df = None
        except Exception:
            pass

    if (df is None or df.empty) and date:
        try:
            hist_map = fetch_intraday_5m_for_date([sym], pd.Timestamp(date).date())
            df = hist_map.get(sym)
            selected_dates = None
        except Exception:
            pass

    if df is None or df.empty:
        return JSONResponse(status_code=404, content={"error": f"No 5m intraday data for {sym}"})

    unique_dates = sorted(df.index.normalize().unique())
    if selected_dates is None:
        selected_dates = set(unique_dates[-days:])
    sub = df[df.index.normalize().isin(selected_dates)]

    candles = []
    for ts, row in sub.iterrows():
        o = float(row["Open"])
        h = float(row["High"])
        l = float(row["Low"])
        c = float(row["Close"])
        v = float(row["Volume"]) if "Volume" in row and pd.notna(row["Volume"]) else 0.0
        if pd.isna(o) or pd.isna(h) or pd.isna(l) or pd.isna(c):
            continue
        candles.append(
            {
                "time": ts.strftime("%Y-%m-%d %H:%M"),
                "date": ts.strftime("%Y-%m-%d"),
                "day_label": ts.strftime("%d %b"),
                "hm": ts.strftime("%H:%M"),
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(c, 2),
                "volume": int(v),
            }
        )

    return {
        "symbol": sym,
        "days": len(selected_dates),
        "count": len(candles),
        "candles": candles,
    }


@app.get("/api/nifty50/backtest")
def api_nifty50_backtest(
    date: Optional[str] = Query(None, description="Historical trading date YYYY-MM-DD"),
    start_date: Optional[str] = Query(None, description="Range start YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="Range end YYYY-MM-DD"),
    zone_tol_pct: float = Query(0.20, ge=0.05, le=2.0),
    min_range_pct: float = Query(0.75, ge=0.0, le=5.0),
    max_range_pct: float = Query(6.0, ge=1.0, le=20.0),
    level_filter: str = Query("HL_ONLY", pattern="^(ALL|HL_ONLY|CLOSE_ONLY)$"),
    direction: str = Query("ALL", pattern="^(ALL|BUY|SELL)$"),
    sl_buffer_pct: float = Query(0.40, ge=0.10, le=2.0),
    target_mode: str = Query("fixed_05", pattern="^(prev_hl|rr|fixed_05)$"),
    rr_mult: float = Query(1.5, ge=1.0, le=4.0),
    setup_mode: str = Query("ALL", pattern="^(ALL|SR_ONLY|BREAKOUT_ONLY)$"),
    entry_window: str = Query("AFTER_10_1300", pattern="^(AFTER_10_1300|MORNING_1300|BEFORE_12|MORNING_1230|ALL)$"),
    vwap_ema_filter: bool = Query(False),
    daily_trend_filter: bool = Query(True),
    sector_filter: str = Query("ALL"),
    sector_align: bool = Query(False),
    price_action: bool = Query(True),
):
    universe = _get_n50_universe()
    daily_map = _get_n50_data_map()
    if start_date and end_date:
        report = run_sr_backtest_range(
            start_date_str=start_date,
            end_date_str=end_date,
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
        )
        return JSONResponse(content=report)
    report = run_sr_backtest_for_date(
        target_date_str=date or "",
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
    )
    return JSONResponse(content=report)


@app.get("/api/nifty50/sectors")
def api_nifty50_sectors(force_refresh: bool = Query(False)):
    snapshots = get_live_sector_snapshots(force_refresh=force_refresh)
    return {"sectors": list(snapshots.values()), "map": snapshots}


@app.get("/api/nifty50/near-sr")
def api_nifty50_near_sr(
    max_dist_pct: float = Query(0.75, ge=0.0, le=20.0),
    level_filter: str = Query("ALL", pattern="^(ALL|HL_ONLY|HIGH_ONLY|LOW_ONLY|CLOSE_ONLY)$"),
    force_refresh: bool = Query(False),
):
    from engine.nifty50_sr import round_tick

    universe = _get_n50_universe()
    daily_map = _get_n50_data_map(force_refresh=force_refresh)
    intraday_map = fetch_latest_intraday_5m([u["symbol"] for u in universe], force_refresh=force_refresh)

    rows = []
    as_of_date = ""
    for item in universe:
        sym = item["symbol"]
        ddf = daily_map.get(sym)
        if ddf is None or len(ddf) < 2:
            continue

        ibars = intraday_map.get(sym)
        latest_daily_dt = ddf.index[-1].date()
        today_bars = None
        if ibars is not None and not ibars.empty:
            last_intra_dt = ibars.index[-1].date()
            today_bars = ibars[ibars.index.date == last_intra_dt]
            as_of_date = last_intra_dt.strftime("%Y-%m-%d")
            if last_intra_dt == latest_daily_dt:
                prev_row = ddf.iloc[-2]
            elif last_intra_dt > latest_daily_dt:
                prev_row = ddf.iloc[-1]
            else:
                prev_row = ddf.iloc[-2]
        else:
            prev_row = ddf.iloc[-2]
            as_of_date = latest_daily_dt.strftime("%Y-%m-%d")

        prev_high = round_tick(float(prev_row["High"]))
        prev_low = round_tick(float(prev_row["Low"]))
        prev_close = round_tick(float(prev_row["Close"]))
        prev_range = round_tick(prev_high - prev_low)
        prev_range_pct = round((prev_range / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

        if today_bars is not None and not today_bars.empty:
            today_open = round_tick(float(today_bars["Open"].iloc[0]))
            today_high = round_tick(float(today_bars["High"].max()))
            today_low = round_tick(float(today_bars["Low"].min()))
            ltp = round_tick(float(today_bars["Close"].iloc[-1]))
            last_bar_time = today_bars.index[-1].strftime("%H:%M")
        else:
            cur_row = ddf.iloc[-1]
            today_open = round_tick(float(cur_row["Open"]))
            today_high = round_tick(float(cur_row["High"]))
            today_low = round_tick(float(cur_row["Low"]))
            ltp = round_tick(float(cur_row["Close"]))
            last_bar_time = "EOD"

        day_chg_pct = round(((ltp - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

        candidates = []
        if level_filter in ("ALL", "HL_ONLY", "HIGH_ONLY") and prev_high > 0:
            candidates.append(("Prev High", prev_high, abs(ltp - prev_high) / prev_high * 100.0))
        if level_filter in ("ALL", "HL_ONLY", "LOW_ONLY") and prev_low > 0:
            candidates.append(("Prev Low", prev_low, abs(ltp - prev_low) / prev_low * 100.0))
        if level_filter in ("ALL", "CLOSE_ONLY") and prev_close > 0:
            candidates.append(("Prev Close", prev_close, abs(ltp - prev_close) / prev_close * 100.0))

        if not candidates:
            continue

        nearest_name, nearest_val, nearest_dist = min(candidates, key=lambda c: c[2])
        nearest_dist_r = round(nearest_dist, 2)
        if max_dist_pct > 0 and nearest_dist_r > max_dist_pct:
            continue

        if today_bars is not None and len(today_bars) >= 4:
            approach_px = float(today_bars["Close"].iloc[-4:-1].mean())
        elif today_bars is not None and len(today_bars) >= 2:
            approach_px = float(today_bars["Close"].iloc[0])
        else:
            approach_px = today_open

        # Bottom -> Up = Resistance (SELL); Top -> Bottom = Support (BUY)
        if approach_px < nearest_val:
            sr_zone = f"RESISTANCE ({nearest_name})"
            signal = "SELL"
        else:
            sr_zone = f"SUPPORT ({nearest_name})"
            signal = "BUY"

        dist_high_pct = round(((ltp - prev_high) / prev_high) * 100.0, 2) if prev_high > 0 else 0.0
        dist_low_pct = round(((ltp - prev_low) / prev_low) * 100.0, 2) if prev_low > 0 else 0.0
        dist_close_pct = round(((ltp - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

        rows.append(
            {
                "symbol": sym,
                "security": item.get("security", sym),
                "sector": get_sector_for_symbol(sym),
                "signal": signal,
                "sr_zone": sr_zone,
                "nearest_name": nearest_name,
                "ref_level": nearest_val,
                "nearest_dist_pct": nearest_dist_r,
                "prev_high": prev_high,
                "prev_low": prev_low,
                "prev_close": prev_close,
                "prev_range": prev_range,
                "prev_range_pct": prev_range_pct,
                "today_open": today_open,
                "today_high": today_high,
                "today_low": today_low,
                "ltp": ltp,
                "day_chg_pct": day_chg_pct,
                "dist_high_pct": dist_high_pct,
                "dist_low_pct": dist_low_pct,
                "dist_close_pct": dist_close_pct,
                "last_bar_time": last_bar_time,
            }
        )

    rows.sort(key=lambda r: r["nearest_dist_pct"])
    meta = get_latest_intraday_cache_meta()
    return {
        "as_of_date": as_of_date,
        "count": len(rows),
        "universe_count": len(universe),
        "fetched_at": meta.get("fetched_at", ""),
        "stocks": rows,
    }


@app.get("/api/nifty50/watchlist-indices")
def api_nifty50_watchlist_indices(
    symbols: Optional[str] = Query(None, description="Optional comma-separated extra symbols/tickers"),
    force_refresh: bool = Query(False),
):
    import yfinance as yf
    from engine.nifty50_sr import round_tick

    entries = list(_WATCHLIST_INDICES)
    known = {w["symbol"] for w in entries}
    known_yf = {w["yf_ticker"] for w in entries}
    if symbols:
        for raw_s in symbols.split(","):
            s = raw_s.strip().upper()
            if not s or s in known or s in known_yf:
                continue
            yt = _WATCHLIST_YF_MAP.get(
                s,
                s if (s.startswith("^") or "." in s or "=" in s) else f"{s}.NS",
            )
            entries.append({"symbol": s, "name": s.lstrip("^"), "yf_ticker": yt})
            known.add(s)

    tickers = [w["yf_ticker"] for w in entries]
    raw = yf.download(
        tickers=tickers,
        period="5d",
        interval="5m",
        group_by="ticker",
        auto_adjust=True,
        threads=True,
        progress=False,
    )
    items = []
    for w in entries:
        sym = w["symbol"]
        yt = w["yf_ticker"]
        try:
            df = raw[yt].copy() if isinstance(raw.columns, pd.MultiIndex) else raw.copy()
            if getattr(df.index, "tz", None) is not None:
                df.index = df.index.tz_convert("Asia/Kolkata").tz_localize(None)
            df = df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
            if df.empty:
                continue
            dates = sorted(df.index.normalize().unique())
            cur_dt = dates[-1]
            cur_df = df[df.index.normalize() == cur_dt]
            prev_df = df[df.index.normalize() == dates[-2]] if len(dates) >= 2 else cur_df
            ltp = round_tick(float(cur_df["Close"].iloc[-1]))
            prev_close = round_tick(float(prev_df["Close"].iloc[-1]))
            prev_high = round_tick(float(prev_df["High"].max()))
            prev_low = round_tick(float(prev_df["Low"].min()))
            high_till = round_tick(float(cur_df["High"].max()))
            low_till = round_tick(float(cur_df["Low"].min()))
            chg_pct = round((ltp - prev_close) / prev_close * 100.0, 2) if prev_close > 0 else 0.0
            slot_hm = cur_df.index[-1].strftime("%H:%M")
            bar_open = float(cur_df["Open"].iloc[-1])
            slot_chg_pct = round((ltp - bar_open) / bar_open * 100.0, 2) if bar_open > 0 else 0.0
            items.append(
                {
                    "symbol": sym,
                    "security": w["name"],
                    "yf_ticker": yt,
                    "price": ltp,
                    "prev_close": prev_close,
                    "prev_high": prev_high,
                    "prev_low": prev_low,
                    "high_till": high_till,
                    "low_till": low_till,
                    "change_pct": chg_pct,
                    "slot_chg_pct": slot_chg_pct,
                    "slot": slot_hm,
                    "date": cur_dt.strftime("%Y-%m-%d"),
                    "_side": "GAINER" if chg_pct >= 0 else "LOSER",
                    "_is_index": True,
                }
            )
        except Exception:
            continue
    return {"count": len(items), "indices": items}


@app.get("/api/nifty50/pattern-alerts")
def api_nifty50_pattern_alerts(
    tol_pct: float = Query(0.30, ge=0.05, le=1.5),
    min_rev_pct: float = Query(0.20, ge=0.0, le=3.0),
    force_refresh: bool = Query(False),
):
    """
    Detect Double-Bottom Support Bounces (tested Prev Low & reversed up) and
    Reverse Resistance High Rejections (tested Prev High & reversed down).
    """
    from engine.nifty50_sr import round_tick

    universe = _get_n50_universe()
    daily_map = _get_n50_data_map(force_refresh=force_refresh)
    intraday_map = fetch_latest_intraday_5m([u["symbol"] for u in universe], force_refresh=force_refresh)

    support_bounces = []
    resistance_reversals = []
    as_of_date = ""

    for item in universe:
        sym = item["symbol"]
        ddf = daily_map.get(sym)
        ibars = intraday_map.get(sym)
        if ddf is None or len(ddf) < 2 or ibars is None or ibars.empty:
            continue

        last_intra_dt = ibars.index[-1].date()
        today_bars = ibars[ibars.index.date == last_intra_dt]
        if today_bars.empty:
            continue

        as_of_date = last_intra_dt.strftime("%Y-%m-%d")
        latest_daily_dt = ddf.index[-1].date()
        prev_row = ddf.iloc[-1] if last_intra_dt > latest_daily_dt else ddf.iloc[-2]

        prev_high = round_tick(float(prev_row["High"]))
        prev_low = round_tick(float(prev_row["Low"]))
        prev_close = round_tick(float(prev_row["Close"]))
        if prev_high <= 0 or prev_low <= 0 or prev_close <= 0:
            continue

        today_open = round_tick(float(today_bars["Open"].iloc[0]))
        today_high = round_tick(float(today_bars["High"].max()))
        today_low = round_tick(float(today_bars["Low"].min()))
        ltp = round_tick(float(today_bars["Close"].iloc[-1]))
        last_hm = today_bars.index[-1].strftime("%H:%M")
        day_chg_pct = round((ltp - prev_close) / prev_close * 100.0, 2)

        low_idx = today_bars["Low"].idxmin()
        high_idx = today_bars["High"].idxmax()
        low_touch_hm = low_idx.strftime("%H:%M")
        high_touch_hm = high_idx.strftime("%H:%M")

        # 1. Double-Bottom Support Bounce @ Prev Low (must hold at/above Prev Low, max -0.08% wick)
        low_diff_pct = (today_low - prev_low) / prev_low * 100.0
        bounce_pct = (ltp - today_low) / today_low * 100.0 if today_low > 0 else 0.0
        if (
            -0.08 <= low_diff_pct <= tol_pct
            and today_open >= prev_low * (1.0 - 0.0008)
            and bounce_pct >= min_rev_pct
        ):
            support_bounces.append(
                {
                    "symbol": sym,
                    "security": item.get("security", sym),
                    "sector": get_sector_for_symbol(sym),
                    "pattern": "SUPPORT_BOUNCE",
                    "signal": "BUY",
                    "setup_type": f"Double-Bottom Support @ Prev Low ({low_touch_hm})",
                    "ref_level": prev_low,
                    "prev_high": prev_high,
                    "prev_low": prev_low,
                    "prev_close": prev_close,
                    "touch_price": today_low,
                    "touch_time": low_touch_hm,
                    "touch_diff_pct": round(low_diff_pct, 2),
                    "move_pct": round(bounce_pct, 2),
                    "ltp": ltp,
                    "day_chg_pct": day_chg_pct,
                    "last_bar_time": last_hm,
                }
            )

        # 2. Reverse Resistance High Rejection @ Prev High (must stay at/below Prev High, max +0.08% wick)
        high_diff_pct = (today_high - prev_high) / prev_high * 100.0
        rev_pct = (today_high - ltp) / today_high * 100.0 if today_high > 0 else 0.0
        if (
            -tol_pct <= high_diff_pct <= 0.08
            and today_open <= prev_high * (1.0 + 0.0008)
            and rev_pct >= min_rev_pct
        ):
            resistance_reversals.append(
                {
                    "symbol": sym,
                    "security": item.get("security", sym),
                    "sector": get_sector_for_symbol(sym),
                    "pattern": "RESISTANCE_REVERSAL",
                    "signal": "SELL",
                    "setup_type": f"Reverse Resistance @ Prev High ({high_touch_hm})",
                    "ref_level": prev_high,
                    "prev_high": prev_high,
                    "prev_low": prev_low,
                    "prev_close": prev_close,
                    "touch_price": today_high,
                    "touch_time": high_touch_hm,
                    "touch_diff_pct": round(high_diff_pct, 2),
                    "move_pct": round(rev_pct, 2),
                    "ltp": ltp,
                    "day_chg_pct": day_chg_pct,
                    "last_bar_time": last_hm,
                }
            )

    support_bounces.sort(key=lambda r: (abs(r["touch_diff_pct"]), -r["move_pct"]))
    resistance_reversals.sort(key=lambda r: (abs(r["touch_diff_pct"]), -r["move_pct"]))

    return {
        "as_of_date": as_of_date,
        "support_count": len(support_bounces),
        "resistance_count": len(resistance_reversals),
        "support_bounces": support_bounces,
        "resistance_reversals": resistance_reversals,
    }


@app.get("/api/nifty50/movers")
def api_nifty50_movers(
    date: Optional[str] = Query(None, description="Trading date YYYY-MM-DD (defaults to latest)"),
    time_slot: Optional[str] = Query(None, description="5-minute slot HH:MM (defaults to latest)"),
    top_n: int = Query(10, ge=3, le=50),
):
    universe = _get_n50_universe()
    daily_map = _get_n50_data_map()
    data = get_nifty50_movers_for_slot(
        universe=universe,
        daily_map=daily_map,
        target_date_str=date or None,
        time_slot=time_slot or None,
        top_n=top_n,
    )
    return JSONResponse(content=data)


@app.post("/api/nifty50/cache/refresh")
def api_nifty50_refresh_cache():
    clear_cache()
    _STATE["n50_data_map"] = None
    daily_map = _get_n50_data_map(force_refresh=True)
    dates = get_available_trading_dates(daily_map)
    return {
        "status": "ok",
        "loaded_tickers": len(daily_map),
        "latest_date": dates[-1] if dates else None,
    }


@app.get("/api/nifty50/tradelog")
def api_nifty50_tradelog(
    date: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    outcome: str = Query("ALL"),
    direction: str = Query("ALL"),
    source: str = Query("ALL"),
    evaluate: bool = Query(True),
):
    if evaluate:
        daily_map = _get_n50_data_map()
        evaluate_open_trades(daily_map=daily_map)
    return get_trade_log(
        trade_date=date or None,
        start_date=start_date or None,
        end_date=end_date or None,
        outcome=outcome,
        direction=direction,
        source=source,
    )


@app.post("/api/nifty50/tradelog/evaluate")
def api_nifty50_tradelog_evaluate():
    daily_map = _get_n50_data_map()
    updated = evaluate_open_trades(daily_map=daily_map)
    return {"status": "ok", "updated": updated}


@app.post("/api/nifty50/tradelog/generate")
def api_nifty50_tradelog_generate(payload: Optional[Dict] = Body(default=None)):
    universe = _get_n50_universe()
    daily_map = _get_n50_data_map()
    dates = get_available_trading_dates(daily_map)
    req_date = (payload or {}).get("date") if isinstance(payload, dict) else None
    req_start = (payload or {}).get("start_date") if isinstance(payload, dict) else None
    req_end = (payload or {}).get("end_date") if isinstance(payload, dict) else None

    # Tight-range Double-Bottom Support (Top->Bottom @ Prev Low) & Reverse Resistance (Bottom->Up @ Prev High)
    raw_kwargs = dict(
        zone_tol_pct=0.25,
        min_range_pct=0.0,
        max_range_pct=20.0,
        level_filter="HL_ONLY",
        direction="ALL",
        sl_buffer_pct=0.40,
        target_mode="fixed_05",
        rr_mult=1.5,
        setup_mode="SR_ONLY",
        entry_window="AFTER_10_1300",
        vwap_ema_filter=False,
        daily_trend_filter=False,
        sector_filter="ALL",
        sector_align=False,
        price_action=True,
        double_pattern=True,
    )

    if req_start and req_end:
        report = run_sr_backtest_range(
            start_date_str=req_start,
            end_date_str=req_end,
            universe=universe,
            daily_map=daily_map,
            **raw_kwargs,
        )
        rows = report.get("results", [])
        enriched = []
        for r in rows:
            item = dict(r)
            item["as_of_date"] = item.get("date") or req_end
            if not item.get("score"):
                item["score"] = 85 if r.get("outcome") == "TARGET_ACHIEVED" else 75
            if not item.get("reasons"):
                item["reasons"] = [
                    f"{r.get('setup_type', 'S/R')} @ {r.get('entry_time', '')} (Ref {r.get('ref_level', '')})",
                    f"Near S/R Raw · 0.50% Target/SL (1:1) · {r.get('resolution', '')}",
                ]
            enriched.append(item)

        generated = log_screener_setups(enriched, source="SCREENER")
        evaluate_open_trades(daily_map=daily_map)
        return {
            "status": "ok",
            "start_date": req_start,
            "end_date": req_end,
            "generated": generated,
            "total_found": len(enriched),
        }

    target_date = req_date or (dates[-1] if dates else "")
    if not target_date:
        return {"status": "error", "generated": 0, "message": "No trading dates available."}

    report = run_sr_backtest_for_date(
        target_date_str=target_date,
        universe=universe,
        daily_map=daily_map,
        **raw_kwargs,
    )
    rows = report.get("results", []) if report.get("valid_trading_day") else []
    enriched = []
    for r in rows:
        item = dict(r)
        item["as_of_date"] = target_date
        if not item.get("score"):
            item["score"] = 85 if r.get("outcome") == "TARGET_ACHIEVED" else 75
        if not item.get("reasons"):
            item["reasons"] = [
                f"{r.get('setup_type', 'S/R')} @ {r.get('entry_time', '')} (Ref {r.get('ref_level', '')})",
                f"0.50% Target/SL (1:1) · {r.get('resolution', '')}",
            ]
        enriched.append(item)

    generated = log_screener_setups(enriched, source="SCREENER")
    evaluate_open_trades(daily_map=daily_map)
    return {"status": "ok", "date": target_date, "generated": generated, "total_found": len(enriched)}


@app.post("/api/nifty50/tradelog/save-backtest")
def api_nifty50_tradelog_save_backtest(payload: Dict = Body(...)):
    date_str = payload.get("date", "")
    rows = payload.get("results", [])
    enriched = []
    for r in rows:
        item = dict(r)
        item["as_of_date"] = date_str
        enriched.append(item)
    saved = log_screener_setups(enriched, source="BACKTEST")
    return {"status": "ok", "saved": saved}


@app.delete("/api/nifty50/tradelog/{trade_id}")
def api_nifty50_tradelog_delete(trade_id: int):
    ok = delete_trade_entry(trade_id)
    return {"status": "ok" if ok else "not_found"}


@app.delete("/api/nifty50/tradelog")
def api_nifty50_tradelog_clear():
    deleted = clear_trade_log()
    return {"status": "ok", "deleted": deleted}


@app.get("/api/telegram/config")
def api_telegram_get_config():
    return get_public_telegram_config()


@app.post("/api/telegram/config")
def api_telegram_save_config(payload: Dict = Body(...)):
    save_telegram_config(
        bot_token=str(payload.get("bot_token", "")),
        chat_id=str(payload.get("chat_id", "")),
        enabled=bool(payload.get("enabled", False)),
        notify_mode=str(payload.get("notify_mode", "ALL")),
    )
    return {"status": "ok", **get_public_telegram_config()}


@app.post("/api/telegram/test")
def api_telegram_test(payload: Dict = Body(...)):
    res = send_test_telegram(
        bot_token=str(payload.get("bot_token", "")),
        chat_id=str(payload.get("chat_id", "")),
    )
    return res


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=False)
