from __future__ import annotations

import time
from typing import Dict, Optional, Tuple

import pandas as pd
import yfinance as yf

SECTOR_TICKERS: Dict[str, str] = {
    "NIFTY50": "^NSEI",
    "BANK": "^NSEBANK",
    "FIN": "^CNXFIN",
    "IT": "^CNXIT",
    "AUTO": "^CNXAUTO",
    "PHARMA": "^CNXPHARMA",
    "METAL": "^CNXMETAL",
    "FMCG": "^CNXFMCG",
    "ENERGY": "^CNXENERGY",
    "INFRA": "^CNXINFRA",
}

SECTOR_LABELS: Dict[str, str] = {
    "NIFTY50": "NIFTY 50",
    "BANK": "Nifty Bank",
    "FIN": "Fin Service",
    "IT": "Nifty IT",
    "AUTO": "Nifty Auto",
    "PHARMA": "Nifty Pharma",
    "METAL": "Nifty Metal",
    "FMCG": "Nifty FMCG",
    "ENERGY": "Nifty Energy",
    "INFRA": "Nifty Infra",
}

STOCK_SECTOR: Dict[str, str] = {
    "HDFCBANK": "BANK", "ICICIBANK": "BANK", "SBIN": "BANK", "AXISBANK": "BANK", "KOTAKBANK": "BANK", "INDUSINDBK": "BANK",
    "BAJFINANCE": "FIN", "BAJAJFINSV": "FIN", "JIOFIN": "FIN", "SHRIRAMFIN": "FIN", "SBILIFE": "FIN", "HDFCLIFE": "FIN",
    "TCS": "IT", "INFY": "IT", "HCLTECH": "IT", "WIPRO": "IT", "TECHM": "IT",
    "MARUTI": "AUTO", "M&M": "AUTO", "TMPV": "AUTO", "TATAMOTORS": "AUTO", "BAJAJ-AUTO": "AUTO", "EICHERMOT": "AUTO", "HEROMOTOCO": "AUTO",
    "SUNPHARMA": "PHARMA", "CIPLA": "PHARMA", "DRREDDY": "PHARMA", "APOLLOHOSP": "PHARMA", "MAXHEALTH": "PHARMA",
    "TATASTEEL": "METAL", "JSWSTEEL": "METAL", "HINDALCO": "METAL", "ADANIENT": "METAL",
    "HINDUNILVR": "FMCG", "ITC": "FMCG", "NESTLEIND": "FMCG", "TATACONSUM": "FMCG", "TRENT": "FMCG",
    "RELIANCE": "ENERGY", "ONGC": "ENERGY", "NTPC": "ENERGY", "POWERGRID": "ENERGY", "COALINDIA": "ENERGY",
    "LT": "INFRA", "ULTRACEMCO": "INFRA", "GRASIM": "INFRA", "BHARTIARTL": "INFRA", "ADANIPORTS": "INFRA",
    "BEL": "INFRA", "TITAN": "INFRA", "ASIANPAINT": "INFRA", "ETERNAL": "INFRA",
}

_SECTOR_CACHE: Dict[str, object] = {
    "ts": 0.0,
    "daily": {},
    "intraday": {},
}
_TTL_SECONDS = 300.0


def get_sector_for_symbol(symbol: str) -> str:
    return STOCK_SECTOR.get(symbol.upper(), "INFRA")


def _clean_df(raw: pd.DataFrame, is_intraday: bool) -> Optional[pd.DataFrame]:
    if raw is None or raw.empty:
        return None
    df = raw.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    if getattr(df.index, "tz", None) is not None:
        if is_intraday:
            df.index = df.index.tz_convert("Asia/Kolkata").tz_localize(None)
        else:
            df.index = df.index.tz_localize(None)
    cols = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in df.columns]
    if "Close" not in cols:
        return None
    df = df[cols].dropna(subset=["Close"])
    return df if not df.empty else None


def get_sector_data(force_refresh: bool = False) -> Tuple[Dict[str, pd.DataFrame], Dict[str, pd.DataFrame]]:
    now = time.time()
    if not force_refresh and _SECTOR_CACHE["intraday"] and (now - float(_SECTOR_CACHE["ts"])) < _TTL_SECONDS:
        return _SECTOR_CACHE["daily"], _SECTOR_CACHE["intraday"]  # type: ignore[return-value]

    daily_map: Dict[str, pd.DataFrame] = {}
    intra_map: Dict[str, pd.DataFrame] = {}

    tickers = list(SECTOR_TICKERS.values())
    try:
        raw_d = yf.download(tickers=tickers, period="3mo", interval="1d", group_by="ticker", threads=True, progress=False)
        raw_m = yf.download(tickers=tickers, period="1mo", interval="5m", group_by="ticker", threads=True, progress=False)
        for key, yf_sym in SECTOR_TICKERS.items():
            try:
                sub_d = raw_d[yf_sym] if isinstance(raw_d.columns, pd.MultiIndex) and yf_sym in raw_d.columns.get_level_values(0) else None
                cd = _clean_df(sub_d, False)
                if cd is not None:
                    daily_map[key] = cd
            except Exception:
                pass
            try:
                sub_m = raw_m[yf_sym] if isinstance(raw_m.columns, pd.MultiIndex) and yf_sym in raw_m.columns.get_level_values(0) else None
                cm = _clean_df(sub_m, True)
                if cm is not None:
                    intra_map[key] = cm
            except Exception:
                pass
    except Exception:
        pass

    if intra_map:
        _SECTOR_CACHE["ts"] = now
        _SECTOR_CACHE["daily"] = daily_map
        _SECTOR_CACHE["intraday"] = intra_map

    return daily_map, intra_map


def get_live_sector_snapshots(force_refresh: bool = False) -> Dict[str, Dict]:
    daily_map, intra_map = get_sector_data(force_refresh=force_refresh)
    out: Dict[str, Dict] = {}
    for key in SECTOR_TICKERS:
        dd = daily_map.get(key)
        mm = intra_map.get(key)
        if dd is None or dd.empty:
            continue
        if mm is not None and not mm.empty:
            last_ts = pd.Timestamp(mm.index[-1].date())
            price = float(mm["Close"].iloc[-1])
            prev_df = dd[dd.index < last_ts]
            prev_close = float(prev_df["Close"].iloc[-1]) if not prev_df.empty else float(dd["Close"].iloc[-2] if len(dd) >= 2 else dd["Close"].iloc[-1])
        else:
            price = float(dd["Close"].iloc[-1])
            prev_close = float(dd["Close"].iloc[-2] if len(dd) >= 2 else price)
        chg_pct = round(((price - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
        out[key] = {
            "key": key,
            "label": SECTOR_LABELS.get(key, key),
            "price": round(price, 2),
            "prev_close": round(prev_close, 2),
            "change_pct": chg_pct,
        }
    return out


def get_index_change_at(
    key: str,
    date_str: str,
    hm: Optional[str],
    daily_map: Dict[str, pd.DataFrame],
    intra_map: Dict[str, pd.DataFrame],
) -> Optional[float]:
    dd = daily_map.get(key)
    mm = intra_map.get(key)
    if dd is None or dd.empty:
        return None
    ts_d = pd.Timestamp(date_str)
    prev = dd[dd.index < ts_d]
    if prev.empty:
        return None
    pc = float(prev["Close"].iloc[-1])
    if pc <= 0:
        return None

    if mm is not None and not mm.empty:
        day_m = mm[mm.index.normalize() == ts_d]
        if not day_m.empty:
            upto = day_m[day_m.index.strftime("%H:%M") <= hm] if hm else day_m
            if not upto.empty:
                return round(((float(upto["Close"].iloc[-1]) - pc) / pc) * 100.0, 2)

    if ts_d in dd.index:
        return round(((float(dd.loc[ts_d, "Close"]) - pc) / pc) * 100.0, 2)
    return None
