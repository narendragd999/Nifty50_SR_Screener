# IntradayQuant NSE — Intraday Equity Suggestions & Historical Backtest App

An intraday equity stock screener and historical backtest reporting web app built for NSE stocks from `data/tickers-healthy-strict-4.csv` (307 equities).

## Pages
1. **Intraday Suggestions (`/`)**: Scans all 307 NSE stocks using EMA trend stack (9/21/50), RSI(14), Volume Surge vs 20D average, 10D breakout/breakdown, NR7 volatility squeeze, and ATR(14) to rank top **BUY** and **SELL** intraday setups with Entry, Target, Stop-Loss, and Risk:Reward.
2. **Historical Date Backtest (`/backtest`)**: Select any historical trading date to see the zero-lookahead stocks suggested before market open, how many **Achieved Target**, **Failed (Stop-Loss Hit)**, or closed **EOD Profit/Loss**, overall **Accuracy %**, and stock-by-stock hit times (using 5-minute intraday candles for the last 55 days and Daily OHLC for older dates).

## Run
Double-click `start.bat` or run:
```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```
Then open http://127.0.0.1:8000 in your browser.
