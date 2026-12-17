from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from engine.market_data import DATA_DIR, fetch_intraday_5m_for_date, fetch_latest_intraday_5m
from engine.nifty50_sr import round_tick

DB_PATH = DATA_DIR / "trade_log.db"


def _get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_trade_log_db() -> None:
    with _get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS trade_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                security TEXT NOT NULL,
                signal TEXT NOT NULL,
                setup_type TEXT NOT NULL,
                status TEXT,
                source TEXT NOT NULL DEFAULT 'SCREENER',
                ref_level REAL,
                prev_high REAL,
                prev_low REAL,
                prev_close REAL,
                prev_range REAL,
                prev_range_pct REAL,
                today_open REAL,
                today_high REAL,
                today_low REAL,
                ltp REAL,
                entry_time TEXT,
                entry_price REAL NOT NULL,
                target_price REAL NOT NULL,
                stop_loss REAL NOT NULL,
                target_pct REAL,
                sl_pct REAL,
                risk_reward REAL,
                score INTEGER,
                exit_time TEXT,
                exit_price REAL,
                outcome TEXT NOT NULL DEFAULT 'OPEN',
                pnl_pct REAL DEFAULT 0.0,
                resolution TEXT DEFAULT 'Live/Pending',
                reasons TEXT,
                logged_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(trade_date, symbol, signal, source)
            )
            """
        )
        conn.commit()


init_trade_log_db()


def log_screener_setups(setups: List[Dict], source: str = "SCREENER") -> int:
    """
    Insert or update setups in the persistent trade log.
    Preserves already-resolved outcomes (TARGET_ACHIEVED / FAILED / EOD_*) so
    resolved trades are not overwritten back to OPEN.
    """
    if not setups:
        return 0

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    count = 0
    with _get_conn() as conn:
        for s in setups:
            trade_date = s.get("as_of_date") or s.get("date") or datetime.now().strftime("%Y-%m-%d")
            symbol = s["symbol"]
            signal = s["signal"]
            reasons_json = json.dumps(s.get("reasons", []))

            existing = conn.execute(
                "SELECT id, outcome FROM trade_log WHERE trade_date=? AND symbol=? AND signal=? AND source=?",
                (trade_date, symbol, signal, source),
            ).fetchone()

            if existing is None:
                outcome = s.get("outcome", "OPEN")
                entry_time = s.get("entry_time") or datetime.now().strftime("%H:%M")
                exit_time = s.get("hit_time") or s.get("exit_time") or "—"
                exit_price = s.get("exit_price")
                pnl_pct = s.get("pnl_pct", 0.0)
                resolution = s.get("resolution", "Screener 5m")

                conn.execute(
                    """
                    INSERT INTO trade_log (
                        trade_date, symbol, security, signal, setup_type, status, source,
                        ref_level, prev_high, prev_low, prev_close, prev_range, prev_range_pct,
                        today_open, today_high, today_low, ltp,
                        entry_time, entry_price, target_price, stop_loss, target_pct, sl_pct, risk_reward, score,
                        exit_time, exit_price, outcome, pnl_pct, resolution, reasons,
                        logged_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        trade_date,
                        symbol,
                        s.get("security", ""),
                        signal,
                        s.get("setup_type", ""),
                        s.get("status", ""),
                        source,
                        s.get("ref_level"),
                        s.get("prev_high"),
                        s.get("prev_low"),
                        s.get("prev_close"),
                        s.get("prev_range"),
                        s.get("prev_range_pct"),
                        s.get("today_open"),
                        s.get("today_high"),
                        s.get("today_low"),
                        s.get("ltp"),
                        entry_time,
                        s["entry_price"],
                        s["target_price"],
                        s["stop_loss"],
                        s.get("target_pct"),
                        s.get("sl_pct"),
                        s.get("risk_reward"),
                        s.get("score", 0),
                        exit_time,
                        exit_price,
                        outcome,
                        pnl_pct,
                        resolution,
                        reasons_json,
                        now_str,
                        now_str,
                    ),
                )
                count += 1
            else:
                # Update latest LTP / highs / lows if still OPEN, or update backtest result
                if source == "BACKTEST" or existing["outcome"] == "OPEN":
                    conn.execute(
                        """
                        UPDATE trade_log SET
                            today_open=COALESCE(?, today_open),
                            today_high=COALESCE(?, today_high),
                            today_low=COALESCE(?, today_low),
                            ltp=COALESCE(?, ltp),
                            status=COALESCE(?, status),
                            updated_at=?
                        WHERE id=?
                        """,
                        (
                            s.get("today_open"),
                            s.get("today_high"),
                            s.get("today_low"),
                            s.get("ltp"),
                            s.get("status"),
                            now_str,
                            existing["id"],
                        ),
                    )
        conn.commit()
    return count


def evaluate_open_trades(daily_map: Optional[Dict[str, pd.DataFrame]] = None) -> int:
    """
    Evaluate all OPEN trades in trade_log against 5-minute intraday bars
    (or daily OHLC fallback) to determine whether Target was Achieved, SL Hit (Failed),
    or closed at EOD.
    Returns number of trades updated.
    """
    with _get_conn() as conn:
        open_rows = conn.execute(
            "SELECT * FROM trade_log WHERE outcome='OPEN'"
        ).fetchall()

    if not open_rows:
        return 0

    by_date: Dict[str, List[sqlite3.Row]] = {}
    for row in open_rows:
        by_date.setdefault(row["trade_date"], []).append(row)

    today_str = datetime.now().strftime("%Y-%m-%d")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updated = 0

    for trade_date_str, rows in by_date.items():
        symbols = list({r["symbol"] for r in rows})
        try:
            target_dt = datetime.strptime(trade_date_str, "%Y-%m-%d").date()
        except ValueError:
            continue

        if trade_date_str == today_str:
            intra_map = fetch_latest_intraday_5m(symbols, period="5d")
            # Filter to today's date only
            intra_map = {
                sym: df[df.index.date == target_dt]
                for sym, df in intra_map.items()
                if not df[df.index.date == target_dt].empty
            }
        else:
            intra_map = fetch_intraday_5m_for_date(symbols, target_dt)

        with _get_conn() as conn:
            for r in rows:
                sym = r["symbol"]
                entry_price = float(r["entry_price"])
                target_price = float(r["target_price"])
                stop_loss = float(r["stop_loss"])
                signal = r["signal"]
                entry_time_str = r["entry_time"] or "09:15"

                bars = intra_map.get(sym)
                outcome = None
                exit_time = "—"
                exit_price = None
                pnl_pct = 0.0
                resolution = "5m Intraday"

                if bars is not None and not bars.empty:
                    # Only evaluate bars at or after entry_time
                    for ts, bar in bars.iterrows():
                        bar_hm = ts.strftime("%H:%M")
                        if bar_hm < entry_time_str:
                            continue
                        b_high = float(bar["High"])
                        b_low = float(bar["Low"])
                        if signal == "BUY":
                            hit_tgt = b_high >= target_price
                            hit_sl = b_low <= stop_loss
                        else:
                            hit_tgt = b_low <= target_price
                            hit_sl = b_high >= stop_loss

                        if hit_sl and hit_tgt:
                            outcome = "FAILED"
                            exit_time = bar_hm
                            exit_price = stop_loss
                            break
                        elif hit_sl:
                            outcome = "FAILED"
                            exit_time = bar_hm
                            exit_price = stop_loss
                            break
                        elif hit_tgt:
                            outcome = "TARGET_ACHIEVED"
                            exit_time = bar_hm
                            exit_price = target_price
                            break

                    last_close = round_tick(float(bars["Close"].iloc[-1]))
                    last_hm = bars.index[-1].strftime("%H:%M")

                    # If past market close (15:20+) or historical date and still no hit -> EOD exit
                    is_past_day = trade_date_str < today_str
                    is_eod_now = (trade_date_str == today_str) and (last_hm >= "15:20")
                    if outcome is None and (is_past_day or is_eod_now):
                        exit_price = last_close
                        exit_time = "15:30 (EOD)"
                        if signal == "BUY":
                            pnl_pct = (exit_price - entry_price) / entry_price * 100.0
                        else:
                            pnl_pct = (entry_price - exit_price) / entry_price * 100.0
                        outcome = "EOD_PROFIT" if pnl_pct > 0 else "EOD_LOSS"
                    elif outcome is not None:
                        if signal == "BUY":
                            pnl_pct = (exit_price - entry_price) / entry_price * 100.0
                        else:
                            pnl_pct = (entry_price - exit_price) / entry_price * 100.0
                    else:
                        # Still OPEN intraday: compute unrealized P&L at LTP
                        exit_price = last_close
                        if signal == "BUY":
                            pnl_pct = (last_close - entry_price) / entry_price * 100.0
                        else:
                            pnl_pct = (entry_price - last_close) / entry_price * 100.0
                        conn.execute(
                            "UPDATE trade_log SET ltp=?, exit_price=?, pnl_pct=?, updated_at=? WHERE id=?",
                            (last_close, last_close, round(pnl_pct, 2), now_str, r["id"]),
                        )
                        continue

                elif daily_map is not None and sym in daily_map and trade_date_str < today_str:
                    df = daily_map[sym]
                    ts_dt = pd.Timestamp(target_dt)
                    if ts_dt in df.index:
                        day_row = df.loc[ts_dt]
                        d_high = float(day_row["High"])
                        d_low = float(day_row["Low"])
                        d_close = float(day_row["Close"])
                        resolution = "Daily OHLC"
                        if signal == "BUY":
                            hit_tgt = d_high >= target_price
                            hit_sl = d_low <= stop_loss
                        else:
                            hit_tgt = d_low <= target_price
                            hit_sl = d_high >= stop_loss

                        if hit_sl and hit_tgt:
                            outcome = "FAILED"
                            exit_price = stop_loss
                            exit_time = "Intraday"
                        elif hit_sl:
                            outcome = "FAILED"
                            exit_price = stop_loss
                            exit_time = "Intraday"
                        elif hit_tgt:
                            outcome = "TARGET_ACHIEVED"
                            exit_price = target_price
                            exit_time = "Intraday"
                        else:
                            exit_price = round_tick(d_close)
                            exit_time = "EOD"
                            if signal == "BUY":
                                pnl_pct = (exit_price - entry_price) / entry_price * 100.0
                            else:
                                pnl_pct = (entry_price - exit_price) / entry_price * 100.0
                            outcome = "EOD_PROFIT" if pnl_pct > 0 else "EOD_LOSS"

                        if outcome in ("TARGET_ACHIEVED", "FAILED"):
                            if signal == "BUY":
                                pnl_pct = (exit_price - entry_price) / entry_price * 100.0
                            else:
                                pnl_pct = (entry_price - exit_price) / entry_price * 100.0

                if outcome is not None and exit_price is not None:
                    conn.execute(
                        """
                        UPDATE trade_log SET
                            outcome=?, exit_time=?, exit_price=?, pnl_pct=?, resolution=?, updated_at=?
                        WHERE id=?
                        """,
                        (
                            outcome,
                            exit_time,
                            round_tick(exit_price),
                            round(pnl_pct, 2),
                            resolution,
                            now_str,
                            r["id"],
                        ),
                    )
                    updated += 1

            conn.commit()
    return updated


def get_trade_log(
    trade_date: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    outcome: str = "ALL",
    direction: str = "ALL",
    source: str = "ALL",
) -> Dict:
    """Return filtered trade log rows plus summary statistics."""
    clauses = []
    params: List[object] = []

    if trade_date:
        clauses.append("trade_date = ?")
        params.append(trade_date)
    else:
        if start_date:
            clauses.append("trade_date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("trade_date <= ?")
            params.append(end_date)
    if outcome and outcome != "ALL":
        clauses.append("outcome = ?")
        params.append(outcome)
    if direction and direction != "ALL":
        clauses.append("signal = ?")
        params.append(direction)
    if source and source != "ALL":
        clauses.append("source = ?")
        params.append(source)

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""

    with _get_conn() as conn:
        rows_raw = conn.execute(
            f"SELECT * FROM trade_log {where_sql} ORDER BY trade_date DESC, logged_at DESC, id DESC",
            params,
        ).fetchall()
        dates_raw = conn.execute(
            "SELECT DISTINCT trade_date FROM trade_log ORDER BY trade_date DESC"
        ).fetchall()

    trades: List[Dict] = []
    for r in rows_raw:
        item = dict(r)
        try:
            item["reasons"] = json.loads(item["reasons"]) if item.get("reasons") else []
        except Exception:
            item["reasons"] = []
        trades.append(item)

    total = len(trades)
    achieved = sum(1 for t in trades if t["outcome"] == "TARGET_ACHIEVED")
    failed = sum(1 for t in trades if t["outcome"] == "FAILED")
    eod_profit = sum(1 for t in trades if t["outcome"] == "EOD_PROFIT")
    eod_loss = sum(1 for t in trades if t["outcome"] == "EOD_LOSS")
    open_cnt = sum(1 for t in trades if t["outcome"] == "OPEN")
    not_achieved = failed + eod_loss

    closed = total - open_cnt
    wins = achieved + eod_profit
    win_rate = round((wins / closed) * 100.0, 1) if closed > 0 else 0.0
    target_rate = round((achieved / closed) * 100.0, 1) if closed > 0 else 0.0
    net_pnl = round(sum(float(t.get("pnl_pct") or 0.0) for t in trades), 2)
    avg_pnl = round(net_pnl / total, 2) if total > 0 else 0.0

    return {
        "available_dates": [d["trade_date"] for d in dates_raw],
        "summary": {
            "total": total,
            "target_achieved": achieved,
            "failed_sl": failed,
            "eod_profit": eod_profit,
            "eod_loss": eod_loss,
            "not_achieved": not_achieved,
            "open_count": open_cnt,
            "closed_count": closed,
            "win_rate_pct": win_rate,
            "target_hit_pct": target_rate,
            "avg_pnl_pct": avg_pnl,
            "net_pnl_pct": net_pnl,
        },
        "trades": trades,
    }


def delete_trade_entry(trade_id: int) -> bool:
    with _get_conn() as conn:
        cur = conn.execute("DELETE FROM trade_log WHERE id=?", (trade_id,))
        conn.commit()
        return cur.rowcount > 0


def clear_trade_log() -> int:
    with _get_conn() as conn:
        cur = conn.execute("DELETE FROM trade_log")
        conn.commit()
        return cur.rowcount
