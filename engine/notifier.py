from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Set

from engine.market_data import DATA_DIR

TELEGRAM_CONFIG_PATH = DATA_DIR / "telegram_config.json"
NOTIFIED_ALERTS_PATH = DATA_DIR / "notified_alerts.json"


def load_telegram_config() -> Dict:
    """Load saved Telegram configuration (returns defaults if not configured)."""
    default_cfg = {
        "bot_token": "",
        "chat_id": "",
        "enabled": False,
        "notify_mode": "ALL",  # "ALL" or "BREAKOUT_ONLY"
    }
    if not TELEGRAM_CONFIG_PATH.exists():
        return default_cfg
    try:
        with open(TELEGRAM_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            default_cfg.update(data)
    except Exception:
        pass
    return default_cfg


def save_telegram_config(
    bot_token: str,
    chat_id: str,
    enabled: bool,
    notify_mode: str = "ALL",
) -> Dict:
    """Persist Telegram configuration to data/telegram_config.json."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    existing = load_telegram_config()
    # Allow keeping existing token if UI sends masked placeholder "***"
    token_clean = bot_token.strip()
    if token_clean.startswith("•••") or token_clean == "***":
        token_clean = existing.get("bot_token", "")

    cfg = {
        "bot_token": token_clean,
        "chat_id": chat_id.strip(),
        "enabled": bool(enabled),
        "notify_mode": notify_mode if notify_mode in ("ALL", "BREAKOUT_ONLY") else "ALL",
    }
    with open(TELEGRAM_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    return cfg


def get_public_telegram_config() -> Dict:
    """Return Telegram config with masked bot token for safe UI display."""
    cfg = load_telegram_config()
    tok = cfg.get("bot_token", "")
    masked = f"•••{tok[-6:]}" if len(tok) > 6 else ("•••" if tok else "")
    return {
        "has_token": bool(tok),
        "bot_token_masked": masked,
        "chat_id": cfg.get("chat_id", ""),
        "enabled": bool(cfg.get("enabled", False)),
        "notify_mode": cfg.get("notify_mode", "ALL"),
    }


def send_telegram_message(bot_token: str, chat_id: str, html_text: str) -> Dict:
    """Send an HTML-formatted message via Telegram Bot API."""
    if not bot_token or not chat_id:
        return {"ok": False, "error": "Missing bot_token or chat_id."}

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": html_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            return {"ok": bool(body.get("ok")), "response": body}
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        return {"ok": False, "error": f"HTTP {e.code}: {err_body}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def send_test_telegram(bot_token: str, chat_id: str) -> Dict:
    """Send a test notification to verify Telegram Bot Token and Chat ID."""
    cfg = load_telegram_config()
    token_to_use = bot_token.strip()
    if not token_to_use or token_to_use.startswith("•••") or token_to_use == "***":
        token_to_use = cfg.get("bot_token", "")
    chat_to_use = chat_id.strip() or cfg.get("chat_id", "")

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    msg = (
        "<b>Nifty 50 S/R Screener — Test Alert</b>\n"
        f"Telegram notifications are connected! ({now_str})\n"
        "You will receive intraday alerts for Previous-Day Support/Resistance and Above Prev High / Below Prev Low breakouts."
    )
    return send_telegram_message(token_to_use, chat_to_use, msg)


def _load_notified_keys(trade_date: str) -> Set[str]:
    if not NOTIFIED_ALERTS_PATH.exists():
        return set()
    try:
        with open(NOTIFIED_ALERTS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return set(data.get(trade_date, []))
    except Exception:
        pass
    return set()


def _save_notified_keys(trade_date: str, keys: Set[str]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    data: Dict[str, List[str]] = {}
    if NOTIFIED_ALERTS_PATH.exists():
        try:
            with open(NOTIFIED_ALERTS_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    # Keep only recent 10 dates to prevent unbounded growth
    data[trade_date] = sorted(keys)
    recent_dates = sorted(data.keys())[-10:]
    trimmed = {d: data[d] for d in recent_dates}
    with open(NOTIFIED_ALERTS_PATH, "w", encoding="utf-8") as f:
        json.dump(trimmed, f, indent=2)


def notify_new_setups(setups: List[Dict]) -> int:
    """
    Send Telegram alerts for newly detected setups (deduplicated per date+symbol+signal+setup_type).
    Returns number of setups notified.
    """
    cfg = load_telegram_config()
    if not cfg.get("enabled") or not cfg.get("bot_token") or not cfg.get("chat_id"):
        return 0
    if not setups:
        return 0

    notify_mode = cfg.get("notify_mode", "ALL")
    trade_date = setups[0].get("as_of_date") or datetime.now().strftime("%Y-%m-%d")
    seen = _load_notified_keys(trade_date)

    to_notify: List[Dict] = []
    for s in setups:
        setup_type = s.get("setup_type", "")
        if notify_mode == "BREAKOUT_ONLY" and not (
            "Above Prev High" in setup_type or "Below Prev Low" in setup_type
        ):
            continue
        key = f"{s['symbol']}|{s['signal']}|{setup_type}"
        if key not in seen:
            to_notify.append(s)

    if not to_notify:
        return 0

    # Group into chunks of up to 6 setups per Telegram message to respect message size & rate limits
    notified_cnt = 0
    chunk_size = 6
    for i in range(0, len(to_notify), chunk_size):
        chunk = to_notify[i : i + chunk_size]
        lines = [f"<b>Nifty 50 Intraday Alert ({trade_date})</b>\n"]
        for s in chunk:
            icon = "🟢" if s["signal"] == "BUY" else "🔴"
            lines.append(
                f"{icon} <b>{s['symbol']}</b> · {s['signal']} (<i>{s['setup_type']}</i>)\n"
                f"   Status: {s.get('status', '')} | LTP: ₹{s['ltp']:.2f}\n"
                f"   Prev H/L/C: ₹{s['prev_high']:.2f} / ₹{s['prev_low']:.2f} / ₹{s['prev_close']:.2f}\n"
                f"   Entry: <b>₹{s['entry_price']:.2f}</b> | Target: <b>₹{s['target_price']:.2f}</b> (+{s['target_pct']:.2f}%) | SL: <b>₹{s['stop_loss']:.2f}</b> (-{s['sl_pct']:.2f}%) | R:R 1:{s['risk_reward']:.2f}"
            )
        res = send_telegram_message(cfg["bot_token"], cfg["chat_id"], "\n\n".join(lines))
        if res.get("ok"):
            for s in chunk:
                seen.add(f"{s['symbol']}|{s['signal']}|{s.get('setup_type', '')}")
            notified_cnt += len(chunk)

    if notified_cnt > 0:
        _save_notified_keys(trade_date, seen)

    return notified_cnt
