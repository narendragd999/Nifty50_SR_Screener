from __future__ import annotations

import os
import pickle
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd
import yfinance as yf

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
CSV_PATH = DATA_DIR / "tickers-healthy-strict-4.csv"
NIFTY50_CSV_PATH = DATA_DIR / "nifty50.csv"
DAILY_CACHE_PATH = DATA_DIR / "cache_daily.pkl"
NIFTY50_DAILY_CACHE_PATH = DATA_DIR / "cache_nifty50_daily.pkl"
NIFTY50_LATEST_5M_CACHE_PATH = DATA_DIR / "cache_nifty50_latest_5m.pkl"
INTRADAY_CACHE_DIR = DATA_DIR / "cache_intraday"
CACHE_TTL_SECONDS = 1800  # 30 minutes for daily cache
INTRADAY_LATEST_TTL_SECONDS = 300  # 5 minutes for live/latest 5m cache


def load_nifty50_universe() -> List[Dict[str, str]]:
    """Load the Nifty 50 equity universe from data/nifty50.csv."""
    return load_universe(NIFTY50_CSV_PATH)


def load_universe(csv_path: Path = CSV_PATH) -> List[Dict[str, str]]:
    """Load the NSE equity universe from the attached CSV file."""
    df = pd.read_csv(csv_path)
    df.columns = [c.strip() for c in df.columns]
    records: List[Dict[str, str]] = []
    seen = set()
    for _, row in df.iterrows():
        symbol = str(row["SYMBOL"]).strip().upper()
        security = str(row["SECURITY"]).strip()
        if not symbol or symbol == "NAN" or symbol in seen:
            continue
        seen.add(symbol)
        records.append(
            {
                "sr_no": str(row.get("Sr. No.", "")).strip(),
                "symbol": symbol,
                "yf_symbol": f"{symbol}.NS",
                "security": security,
            }
        )
    return records


def _extract_ticker_df(raw: pd.DataFrame, yf_symbol: str) -> Optional[pd.DataFrame]:
    """Extract a clean single-ticker OHLCV DataFrame from yfinance download output."""
    if raw is None or raw.empty:
        return None

    if isinstance(raw.columns, pd.MultiIndex):
        # yfinance >= 0.2.50 returns (Price, Ticker) MultiIndex
        level0 = raw.columns.get_level_values(0)
        level1 = raw.columns.get_level_values(1)
        if yf_symbol in level1:
            df = raw.xs(yf_symbol, axis=1, level=1).copy()
        elif yf_symbol in level0:
            df = raw.xs(yf_symbol, axis=1, level=0).copy()
        else:
            return None
    else:
        df = raw.copy()

    expected_cols = ["Open", "High", "Low", "Close", "Volume"]
    if not all(c in df.columns for c in expected_cols):
        return None

    df = df[expected_cols].dropna(subset=["Open", "High", "Low", "Close"]).copy()
    if df.empty:
        return None

    # Normalize index to timezone-naive date/datetime
    if getattr(df.index, "tz", None) is not None:
        df.index = df.index.tz_convert("Asia/Kolkata").tz_localize(None)
    df = df.sort_index()
    return df


def fetch_daily_data(
    universe: List[Dict[str, str]],
    force_refresh: bool = False,
    period: str = "2y",
    cache_path: Path = DAILY_CACHE_PATH,
) -> Dict[str, pd.DataFrame]:
    """
    Fetch (or load from cache) daily OHLCV data for all stocks in the universe.
    Returns a dict keyed by NSE symbol (without .NS).
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if not force_refresh and cache_path.exists():
        age = time.time() - cache_path.stat().st_mtime
        if age < CACHE_TTL_SECONDS:
            try:
                with open(cache_path, "rb") as f:
                    cached = pickle.load(f)
                if isinstance(cached, dict) and len(cached) > 0:
                    return cached
            except Exception:
                pass

    data_map: Dict[str, pd.DataFrame] = {}
    chunk_size = 80
    for i in range(0, len(universe), chunk_size):
        chunk = universe[i : i + chunk_size]
        tickers = [item["yf_symbol"] for item in chunk]
        try:
            raw = yf.download(
                tickers=tickers,
                period=period,
                interval="1d",
                group_by="column",
                auto_adjust=True,
                threads=True,
                progress=False,
            )
        except Exception:
            continue

        for item in chunk:
            df = _extract_ticker_df(raw, item["yf_symbol"])
            if df is not None and len(df) >= 30:
                # Normalize index to pure date normalized midnight timestamps
                df.index = pd.to_datetime(df.index).normalize()
                df = df[~df.index.duplicated(keep="last")]
                data_map[item["symbol"]] = df

    if data_map:
        try:
            with open(cache_path, "wb") as f:
                pickle.dump(data_map, f)
        except Exception:
            pass

    return data_map


def fetch_nifty50_daily_data(
    universe: List[Dict[str, str]],
    force_refresh: bool = False,
    period: str = "2y",
) -> Dict[str, pd.DataFrame]:
    """Fetch (or load from cache) daily OHLCV data for Nifty 50 stocks."""
    return fetch_daily_data(
        universe=universe,
        force_refresh=force_refresh,
        period=period,
        cache_path=NIFTY50_DAILY_CACHE_PATH,
    )


def get_available_trading_dates(data_map: Dict[str, pd.DataFrame]) -> List[str]:
    """Return sorted list of YYYY-MM-DD trading dates present in the market data."""
    if not data_map:
        return []
    # Use a liquid benchmark or union of dates from top 10 stocks
    date_counts: Dict[pd.Timestamp, int] = {}
    sample_dfs = list(data_map.values())[:15]
    for df in sample_dfs:
        for dt in df.index:
            date_counts[dt] = date_counts.get(dt, 0) + 1

    # A valid trading day should appear in at least half of the sampled stocks
    threshold = max(1, len(sample_dfs) // 2)
    valid_dates = sorted([dt.strftime("%Y-%m-%d") for dt, cnt in date_counts.items() if cnt >= threshold])
    return valid_dates


def fetch_intraday_5m_for_date(
    symbols: List[str],
    target_date: date,
) -> Dict[str, pd.DataFrame]:
    """
    Fetch 5-minute intraday candles for a specific historical date (within Yahoo's 60-trading-day ~90-calendar-day window).
    Returns dict keyed by NSE symbol. Empty dict if outside the 5m window.
    """
    if not symbols:
        return {}

    today = datetime.now().date()
    days_ago = (today - target_date).days
    if days_ago > 90 or target_date > today:
        return {}

    INTRADAY_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    date_str = target_date.strftime("%Y-%m-%d")
    cache_file = INTRADAY_CACHE_DIR / f"5m_{date_str}.pkl"

    cached: Dict[str, pd.DataFrame] = {}
    if cache_file.exists():
        try:
            with open(cache_file, "rb") as f:
                cached = pickle.load(f)
        except Exception:
            cached = {}

    missing = [s for s in symbols if s not in cached]
    if missing:
        yf_tickers = [f"{s}.NS" for s in missing]
        try:
            if days_ago <= 55:
                start_dt = target_date.strftime("%Y-%m-%d")
                end_dt = (target_date + timedelta(days=1)).strftime("%Y-%m-%d")
                raw = yf.download(
                    tickers=yf_tickers,
                    start=start_dt,
                    end=end_dt,
                    interval="5m",
                    group_by="column",
                    auto_adjust=True,
                    threads=True,
                    progress=False,
                )
            else:
                # Yahoo start/end fails >60 calendar days ago, but period="60d" returns ~60 trading days (~88 calendar days)
                raw = yf.download(
                    tickers=yf_tickers,
                    period="60d",
                    interval="5m",
                    group_by="column",
                    auto_adjust=True,
                    threads=True,
                    progress=False,
                )

            extra_days: Dict[str, Dict[str, pd.DataFrame]] = {}
            for sym in missing:
                df = _extract_ticker_df(raw, f"{sym}.NS")
                if df is not None and not df.empty:
                    df_day = df[df.index.date == target_date]
                    if not df_day.empty:
                        cached[sym] = df_day
                    if days_ago > 55:
                        for d_val, grp in df.groupby(df.index.date):
                            d_key = d_val.strftime("%Y-%m-%d")
                            if d_key != date_str and not grp.empty:
                                extra_days.setdefault(d_key, {})[sym] = grp

            # Persist extra days from the 60d batch so subsequent October/range lookups are instant
            for d_key, day_map in extra_days.items():
                p = INTRADAY_CACHE_DIR / f"5m_{d_key}.pkl"
                if not p.exists() and day_map:
                    try:
                        with open(p, "wb") as f:
                            pickle.dump(day_map, f)
                    except Exception:
                        pass
        except Exception:
            pass

        if cached:
            try:
                with open(cache_file, "wb") as f:
                    pickle.dump(cached, f)
            except Exception:
                pass

    return {s: cached[s] for s in symbols if s in cached}


def fetch_latest_intraday_5m(
    symbols: List[str],
    period: str = "5d",
    force_refresh: bool = False,
) -> Dict[str, pd.DataFrame]:
    """
    Fetch recent 5-minute intraday bars (cached for 5 minutes so page reloads
    and filter changes are instant; refreshes on 5-minute expiry or manual refresh).
    """
    if not symbols:
        return {}

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not force_refresh and NIFTY50_LATEST_5M_CACHE_PATH.exists():
        age = time.time() - NIFTY50_LATEST_5M_CACHE_PATH.stat().st_mtime
        if age < INTRADAY_LATEST_TTL_SECONDS:
            try:
                with open(NIFTY50_LATEST_5M_CACHE_PATH, "rb") as f:
                    cached = pickle.load(f)
                if isinstance(cached, dict) and len(cached) > 0:
                    return {s: cached[s] for s in symbols if s in cached}
            except Exception:
                pass

    yf_tickers = [f"{s}.NS" for s in symbols]
    result: Dict[str, pd.DataFrame] = {}
    try:
        raw = yf.download(
            tickers=yf_tickers,
            period=period,
            interval="5m",
            group_by="column",
            auto_adjust=True,
            threads=True,
            progress=False,
        )
        for sym in symbols:
            df = _extract_ticker_df(raw, f"{sym}.NS")
            if df is not None and not df.empty:
                result[sym] = df
    except Exception:
        pass

    if result:
        try:
            with open(NIFTY50_LATEST_5M_CACHE_PATH, "wb") as f:
                pickle.dump(result, f)
        except Exception:
            pass

    return result


def get_latest_intraday_cache_meta() -> Dict[str, object]:
    """Return last fetch timestamp and remaining TTL (seconds) for 5m cache."""
    if not NIFTY50_LATEST_5M_CACHE_PATH.exists():
        return {"fetched_at": None, "remaining_seconds": INTRADAY_LATEST_TTL_SECONDS}
    mtime = NIFTY50_LATEST_5M_CACHE_PATH.stat().st_mtime
    age = max(0.0, time.time() - mtime)
    remaining = max(0, int(INTRADAY_LATEST_TTL_SECONDS - age))
    fetched_at = datetime.fromtimestamp(mtime).strftime("%H:%M:%S")
    return {"fetched_at": fetched_at, "remaining_seconds": remaining}


def clear_cache() -> None:
    """Remove daily and latest 5m caches to force fresh download on next request."""
    if DAILY_CACHE_PATH.exists():
        DAILY_CACHE_PATH.unlink()
    if NIFTY50_DAILY_CACHE_PATH.exists():
        NIFTY50_DAILY_CACHE_PATH.unlink()
    if NIFTY50_LATEST_5M_CACHE_PATH.exists():
        NIFTY50_LATEST_5M_CACHE_PATH.unlink()
