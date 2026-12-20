/* Interactive TradingView-style 5m/15m Candlestick & Drawing Tools Engine */

(function () {
  let activeRow = null;
  let activeDays = 3;
  let activeInterval = "5m"; // "5m" | "15m" | "1d" | "1mo"
  let rawCandles = [];
  let candles = [];

  // View state (pan & zoom)
  let viewStart = 0; // float index
  let viewCount = 90; // visible bars
  let yScaleMult = 1.0; // vertical zoom multiplier
  let yPanOffset = 0.0; // vertical pan in price units
  let hoverIdx = -1;
  let hoverYPrice = null;

  // Config state
  let chartStyle = "candles"; // "candles" | "hollow" | "line"
  const cfg = {
    ema9: false,
    ema21: false,
    vwap: false,
    levels: false,
    volume: false,
  };

  // Drawing tools state
  // "crosshair" | "measure" | "trendline" | "hline" | "rect" | "fib"
  let activeTool = "crosshair";
  let drawings = []; // { type, p1: {idx, price}, p2: {idx, price} }
  let draftDrawing = null;

  // Pointer interaction state
  let dragMode = null; // "pan" | "yscale" | "draw"
  let dragStartX = 0;
  let dragStartY = 0;
  let dragStartViewStart = 0;
  let dragStartYScale = 1.0;
  let dragStartYPan = 0.0;
  let dragStartPriceSpan = 1.0;

  function addMinutesToHm(hm, minsToAdd) {
    const [hStr, mStr] = (hm || "09:15").split(":");
    const total = Number(hStr) * 60 + Number(mStr) + minsToAdd;
    const hh = Math.floor(total / 60) % 24;
    const mm = total % 60;
    return `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
  }

  function aggregateCandles(list, tf) {
    if (tf === "1d" || tf === "1mo") {
      return list.map((c) => ({ ...c, close_hm: "" }));
    }
    const minutes = tf === "15m" ? 15 : 5;
    if (minutes <= 5) {
      return list.map((c) => ({
        ...c,
        close_hm: addMinutesToHm(c.hm, 5),
      }));
    }
    const out = [];
    let bucket = null;
    for (const c of list) {
      const [hStr, mStr] = (c.hm || "09:15").split(":");
      const mins = Number(hStr) * 60 + Number(mStr);
      const bucketIdx = Math.floor(mins / minutes);
      const bKey = `${c.date}_${bucketIdx}`;
      if (!bucket || bucket._key !== bKey) {
        if (bucket) out.push(bucket);
        const startMins = bucketIdx * minutes;
        const startHm = `${String(Math.floor(startMins / 60)).padStart(2, "0")}:${String(startMins % 60).padStart(2, "0")}`;
        bucket = {
          _key: bKey,
          time: `${c.date} ${startHm}`,
          date: c.date,
          day_label: c.day_label,
          hm: startHm,
          close_hm: addMinutesToHm(startHm, minutes),
          open: c.open,
          high: c.high,
          low: c.low,
          close: c.close,
          volume: c.volume || 0,
        };
      } else {
        bucket.high = Math.max(bucket.high, c.high);
        bucket.low = Math.min(bucket.low, c.low);
        bucket.close = c.close;
        bucket.volume += c.volume || 0;
      }
    }
    if (bucket) out.push(bucket);
    return out;
  }

  function computeEMA(list, period) {
    const k = 2 / (period + 1);
    const out = new Array(list.length).fill(null);
    let ema = null;
    for (let i = 0; i < list.length; i++) {
      const c = list[i].close;
      ema = ema === null ? c : c * k + ema * (1 - k);
      if (i >= period - 1) out[i] = ema;
    }
    return out;
  }

  function computeSessionVWAP(list) {
    const out = new Array(list.length).fill(null);
    let curDate = null;
    let cumPV = 0;
    let cumV = 0;
    for (let i = 0; i < list.length; i++) {
      const c = list[i];
      if (c.date !== curDate) {
        curDate = c.date;
        cumPV = 0;
        cumV = 0;
      }
      const tp = (c.high + c.low + c.close) / 3;
      const v = c.volume > 0 ? c.volume : 1;
      cumPV += tp * v;
      cumV += v;
      out[i] = cumPV / cumV;
    }
    return out;
  }

  function getLayout(w, h) {
    const padL = 12;
    const padR = 78;
    const padT = 30;
    const padB = 26;
    const volH = cfg.volume ? 52 : 0;
    const plotW = Math.max(100, w - padL - padR);
    const plotH = Math.max(100, h - padT - padB - volH - (cfg.volume ? 8 : 0));
    return { padL, padR, padT, padB, volH, plotW, plotH, volTop: padT + plotH + 8 };
  }

  function clampView() {
    if (!candles.length) return;
    viewCount = Math.max(15, Math.min(candles.length * 1.5, viewCount));
    const minStart = -viewCount * 0.65;
    const maxStart = candles.length - viewCount * 0.35;
    viewStart = Math.max(minStart, Math.min(maxStart, viewStart));
  }

  function resetView() {
    if (!candles.length) return;
    viewCount = Math.min(candles.length, 85);
    const rightMargin = Math.max(5, Math.round(viewCount * 0.08));
    viewStart = Math.max(-viewCount * 0.2, candles.length - viewCount + rightMargin);
    yScaleMult = 1.0;
    yPanOffset = 0.0;
    drawChart();
  }

  function getActiveLevels() {
    if (!cfg.levels || !activeRow) return [];
    const list = [];
    if (Number.isFinite(Number(activeRow.target_price))) list.push({ price: Number(activeRow.target_price), color: "#22c55e", label: "TGT" });
    if (Number.isFinite(Number(activeRow.entry_price))) list.push({ price: Number(activeRow.entry_price), color: "#38bdf8", label: "ENT" });
    if (Number.isFinite(Number(activeRow.stop_loss))) list.push({ price: Number(activeRow.stop_loss), color: "#ef4444", label: "SL" });
    if (Number.isFinite(Number(activeRow.prev_high))) list.push({ price: Number(activeRow.prev_high), color: "#a78bfa", label: "PDH" });
    if (Number.isFinite(Number(activeRow.prev_low))) list.push({ price: Number(activeRow.prev_low), color: "#f59e0b", label: "PDL" });
    if (!list.length && Number.isFinite(Number(activeRow.prev_close))) {
      list.push({ price: Number(activeRow.prev_close), color: "#a78bfa", label: "PDC" });
    }
    return list;
  }

  function getPriceBounds(visStart, visEnd, layout) {
    let minP = Infinity;
    let maxP = -Infinity;
    for (let i = visStart; i <= visEnd; i++) {
      const c = candles[i];
      if (!c) continue;
      if (c.low < minP) minP = c.low;
      if (c.high > maxP) maxP = c.high;
    }
    if (cfg.levels && activeRow) {
      [activeRow.stop_loss, activeRow.target_price].forEach((v) => {
        if (Number.isFinite(Number(v))) {
          minP = Math.min(minP, Number(v));
          maxP = Math.max(maxP, Number(v));
        }
      });
    }
    if (!Number.isFinite(minP) || !Number.isFinite(maxP)) {
      minP = 0;
      maxP = 100;
    }
    const baseMid = (minP + maxP) / 2 + yPanOffset;
    const baseSpan = Math.max(0.5, (maxP - minP) * 1.12) * yScaleMult;
    const lo = baseMid - baseSpan / 2;
    const hi = baseMid + baseSpan / 2;
    return {
      minP: lo,
      maxP: hi,
      span: hi - lo,
      yOf: (p) => layout.padT + (1 - (p - lo) / (hi - lo)) * layout.plotH,
      pOf: (y) => lo + (1 - (y - layout.padT) / layout.plotH) * (hi - lo),
    };
  }

  function drawPriceTag(ctx, x, y, text, bgColor, textColor = "#0b101b") {
    ctx.font = "bold 10px monospace";
    const tw = ctx.measureText(text).width;
    const bw = tw + 10;
    const bh = 16;
    ctx.fillStyle = bgColor;
    ctx.beginPath();
    ctx.roundRect(x + 2, y - bh / 2, bw, bh, 3);
    ctx.fill();
    ctx.fillStyle = textColor;
    ctx.fillText(text, x + 7, y + 3.5);
  }

  function drawLineSeries(ctx, values, visStart, visEnd, xOf, yOf, color, lineWidth = 1.4) {
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = lineWidth;
    ctx.beginPath();
    let started = false;
    for (let i = visStart; i <= visEnd; i++) {
      const v = values[i];
      if (v === null || v === undefined) continue;
      const x = xOf(i);
      const y = yOf(v);
      if (!started) {
        ctx.moveTo(x, y);
        started = true;
      } else {
        ctx.lineTo(x, y);
      }
    }
    ctx.stroke();
    ctx.restore();
  }

  function drawSingleTool(ctx, d, xOf, yOf, layout, w, isDraft) {
    ctx.save();
    const x1 = xOf(d.p1.idx);
    const y1 = yOf(d.p1.price);
    const x2 = xOf(d.p2.idx);
    const y2 = yOf(d.p2.price);

    if (d.type === "hline") {
      ctx.strokeStyle = "#f59e0b";
      ctx.lineWidth = 1.4;
      ctx.setLineDash([6, 4]);
      ctx.beginPath();
      ctx.moveTo(layout.padL, y1);
      ctx.lineTo(w - layout.padR, y1);
      ctx.stroke();
      drawPriceTag(ctx, w - layout.padR, y1, d.p1.price.toFixed(2), "#f59e0b");
    } else if (d.type === "trendline") {
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
      ctx.fillStyle = "#38bdf8";
      [
        [x1, y1],
        [x2, y2],
      ].forEach(([px, py]) => {
        ctx.beginPath();
        ctx.arc(px, py, 3.5, 0, Math.PI * 2);
        ctx.fill();
      });
    } else if (d.type === "rect") {
      const rx = Math.min(x1, x2);
      const ry = Math.min(y1, y2);
      const rw = Math.abs(x2 - x1);
      const rh = Math.abs(y2 - y1);
      ctx.fillStyle = "rgba(56, 189, 248, 0.14)";
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 1.2;
      ctx.fillRect(rx, ry, rw, rh);
      ctx.strokeRect(rx, ry, rw, rh);
    } else if (d.type === "measure") {
      const diff = d.p2.price - d.p1.price;
      const pct = d.p1.price > 0 ? (diff / d.p1.price) * 100 : 0;
      const i1 = Math.max(0, Math.min(candles.length - 1, Math.round(d.p1.idx)));
      const i2 = Math.max(0, Math.min(candles.length - 1, Math.round(d.p2.idx)));
      const bars = Math.abs(i2 - i1);
      let dur = `${bars} bars`;
      if (activeInterval === "5m" || activeInterval === "15m") {
        const mins = bars * (activeInterval === "15m" ? 15 : 5);
        dur = mins >= 60 ? `${Math.floor(mins / 60)}h ${mins % 60}m` : `${mins}m`;
      } else if (activeInterval === "1d") {
        dur = `${bars} days`;
      } else if (activeInterval === "1mo") {
        dur = `${bars} months`;
      }
      const c1 = candles[Math.min(i1, i2)];
      const c2 = candles[Math.max(i1, i2)];
      const tSpan = c1 && c2
        ? (c1.date === c2.date ? `${c1.hm || c1.date} → ${c2.hm || c2.date}` : `${c1.day_label || c1.date} ${c1.hm || ""} → ${c2.day_label || c2.date} ${c2.hm || ""}`.trim())
        : "";
      const isUp = diff >= 0;
      const col = isUp ? "#22c55e" : "#ef4444";
      const bg = isUp ? "rgba(34, 197, 94, 0.16)" : "rgba(239, 68, 68, 0.16)";

      const rx = Math.min(x1, x2);
      const ry = Math.min(y1, y2);
      const rw = Math.max(2, Math.abs(x2 - x1));
      const rh = Math.max(2, Math.abs(y2 - y1));
      ctx.fillStyle = bg;
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.3;
      ctx.fillRect(rx, ry, rw, rh);
      ctx.strokeRect(rx, ry, rw, rh);

      // Center arrow
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();

      // Label box (Price + Time Range)
      ctx.textAlign = "left";
      ctx.textBaseline = "alphabetic";
      const line1 = `${diff >= 0 ? "+" : ""}₹${diff.toFixed(2)} (${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%)`;
      const line2 = `${bars} bars · ${dur}${tSpan ? " · " + tSpan : ""}`;
      ctx.font = "bold 11px monospace";
      const w1 = ctx.measureText(line1).width;
      ctx.font = "10px monospace";
      const w2 = ctx.measureText(line2).width;
      const boxW = Math.max(w1, w2) + 18;
      const boxH = 40;
      const bx = Math.min(w - layout.padR - boxW - 4, Math.max(layout.padL + 4, rx + rw / 2 - boxW / 2));
      const by = isUp ? Math.max(layout.padT + 4, ry - boxH - 6) : Math.min(layout.padT + layout.plotH - boxH - 4, ry + rh + 6);
      ctx.fillStyle = "rgba(15, 23, 42, 0.95)";
      ctx.strokeStyle = col;
      ctx.beginPath();
      ctx.roundRect(bx, by, boxW, boxH, 5);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = col;
      ctx.font = "bold 11px monospace";
      ctx.fillText(line1, bx + 9, by + 16);
      ctx.fillStyle = "#e2e8f0";
      ctx.font = "10px monospace";
      ctx.fillText(line2, bx + 9, by + 32);
    } else if (d.type === "fib") {
      const fibs = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];
      const colors = ["#94a3b8", "#f59e0b", "#22c55e", "#38bdf8", "#a78bfa", "#ec4899", "#94a3b8"];
      const leftX = Math.min(x1, x2);
      const rightX = Math.max(x1, x2, leftX + 60);
      fibs.forEach((f, fi) => {
        const fp = d.p1.price + (d.p2.price - d.p1.price) * f;
        const fy = yOf(fp);
        ctx.strokeStyle = colors[fi];
        ctx.lineWidth = 1.1;
        ctx.setLineDash([4, 3]);
        ctx.beginPath();
        ctx.moveTo(leftX, fy);
        ctx.lineTo(rightX, fy);
        ctx.stroke();
        ctx.fillStyle = colors[fi];
        ctx.font = "10px monospace";
        ctx.fillText(`${(f * 100).toFixed(1)}% (${fp.toFixed(1)})`, leftX + 4, fy - 3);
      });
    }
    if (isDraft) {
      ctx.globalAlpha = 0.85;
    }
    ctx.restore();
  }

  function drawChart() {
    const canvas = document.getElementById("chartCanvas");
    if (!canvas) return;
    const wrap = canvas.parentElement;
    const dpr = window.devicePixelRatio || 1;
    const w = wrap.clientWidth;
    const h = wrap.clientHeight;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    ctx.fillStyle = "#0b101b";
    ctx.fillRect(0, 0, w, h);

    if (!candles.length) {
      ctx.fillStyle = "#94a3b8";
      ctx.font = "13px sans-serif";
      ctx.fillText("No 5-minute candles available.", 20, 40);
      return;
    }

    clampView();
    const layout = getLayout(w, h);
    const visStart = Math.max(0, Math.floor(viewStart));
    const visEnd = Math.min(candles.length - 1, Math.ceil(viewStart + viewCount - 1));
    const step = layout.plotW / viewCount;
    const bodyW = Math.max(2, Math.min(12, step * 0.65));
    const xOf = (idx) => layout.padL + (idx - viewStart + 0.5) * step;

    const bounds = getPriceBounds(visStart, visEnd, layout);
    const { minP, span, yOf } = bounds;

    // Horizontal grid
    ctx.strokeStyle = "rgba(148,163,184,0.09)";
    ctx.lineWidth = 1;
    ctx.font = "11px monospace";
    ctx.fillStyle = "#94a3b8";
    for (let i = 0; i <= 6; i++) {
      const p = minP + (span * i) / 6;
      const y = yOf(p);
      ctx.beginPath();
      ctx.moveTo(layout.padL, y);
      ctx.lineTo(w - layout.padR, y);
      ctx.stroke();
      ctx.fillText(p.toFixed(2), w - layout.padR + 6, y + 4);
    }

    // Day separators
    let prevDate = visStart > 0 ? candles[visStart - 1].date : null;
    for (let i = visStart; i <= visEnd; i++) {
      const c = candles[i];
      if (c.date !== prevDate) {
        prevDate = c.date;
        const x = xOf(i);
        ctx.save();
        ctx.strokeStyle = "rgba(148,163,184,0.22)";
        ctx.setLineDash([4, 4]);
        ctx.beginPath();
        ctx.moveTo(x, layout.padT);
        ctx.lineTo(x, h - layout.padB);
        ctx.stroke();
        ctx.restore();
        ctx.fillStyle = "#cbd5e1";
        ctx.font = "11px sans-serif";
        ctx.fillText(c.day_label, Math.min(w - layout.padR - 46, x + 4), h - 8);
      }
    }

    // Clip plot area for candles & indicators
    ctx.save();
    ctx.beginPath();
    ctx.rect(layout.padL, layout.padT, layout.plotW, layout.plotH);
    ctx.clip();

    // S/R & Trade Levels
    const activeLevels = getActiveLevels();
    if (activeLevels.length) {
      activeLevels.forEach((lv) => {
        const y = yOf(lv.price);
        ctx.save();
        ctx.strokeStyle = lv.color;
        ctx.setLineDash([5, 4]);
        ctx.lineWidth = 1.1;
        ctx.beginPath();
        ctx.moveTo(layout.padL, y);
        ctx.lineTo(w - layout.padR, y);
        ctx.stroke();
        ctx.restore();
      });
    }

    // Candles / Line
    if (chartStyle === "line") {
      drawLineSeries(
        ctx,
        candles.map((c) => c.close),
        visStart,
        visEnd,
        xOf,
        yOf,
        "#38bdf8",
        1.8
      );
    } else {
      for (let i = visStart; i <= visEnd; i++) {
        const c = candles[i];
        const x = xOf(i);
        const up = c.close >= c.open;
        const color = up ? "#22c55e" : "#ef4444";

        ctx.strokeStyle = color;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, yOf(c.high));
        ctx.lineTo(x, yOf(c.low));
        ctx.stroke();

        const yO = yOf(c.open);
        const yC = yOf(c.close);
        const top = Math.min(yO, yC);
        const bh = Math.max(1.5, Math.abs(yC - yO));

        if (chartStyle === "hollow" && up) {
          ctx.strokeStyle = color;
          ctx.lineWidth = 1.2;
          ctx.strokeRect(x - bodyW / 2, top, bodyW, bh);
        } else {
          ctx.fillStyle = color;
          ctx.fillRect(x - bodyW / 2, top, bodyW, bh);
        }
      }
    }

    // Psychological Round-Number Levels (when opened from Indices with Psych Levels ON)
    if (activeRow && activeRow.show_psych && candles.length) {
      const yMin = minP;
      const yMax = minP + span;
      const sym = String(activeRow.symbol || "").toUpperCase();
      let step = 100;
      if (sym === "SENSEX" || sym === "^BSESN" || sym === "NIFTYBANK" || sym === "^NSEBANK" || sym === "NIFTYNEXT50" || sym === "^NSMIDCP") step = 500;
      else if (sym === "NIFTYFINSERVICE" || sym === "NIFTY_FIN_SERVICE.NS" || sym === "NIFTY50" || sym === "^NSEI") step = 200;
      else if (sym === "NIFTYMIDSELECT" || sym === "NIFTY_MID_SELECT.NS") step = 100;
      else if (sym === "CRUDEOIL" || sym === "CL=F" || sym === "BZ=F") step = 1;
      else if (sym === "USDINR" || sym === "INR=X") step = 0.25;
      else {
        const mid = (yMin + yMax) / 2;
        if (mid >= 50000) step = 500;
        else if (mid >= 10000) step = 200;
        else if (mid >= 1000) step = 50;
        else if (mid >= 100) step = 10;
        else if (mid >= 10) step = 1;
        else step = 0.25;
      }
      const startLvl = Math.floor((yMin - step) / step) * step;
      const endLvl = Math.ceil((yMax + step) / step) * step;
      let drawn = 0;
      for (let lvl = startLvl; lvl <= endLvl + step * 0.001 && drawn < 24; lvl += step) {
        const rLvl = Number(lvl.toFixed(4));
        if (rLvl < yMin || rLvl > yMax) continue;
        const py = yOf(rLvl);
        const rp = Math.round(rLvl);
        const is500 = Math.abs(rLvl) >= 100 && (rp % 500 === 0) && (rp % 1000 !== 0);
        const col = is500 ? "#fbbf24" : "#e879f9";
        ctx.save();
        ctx.strokeStyle = is500 ? "rgba(251, 191, 36, 0.98)" : "rgba(232, 121, 249, 0.90)";
        ctx.lineWidth = is500 ? 2.4 : 1.6;
        ctx.setLineDash(is500 ? [] : [6, 3]);
        ctx.beginPath();
        ctx.moveTo(layout.padL, py);
        ctx.lineTo(w - layout.padR, py);
        ctx.stroke();
        ctx.restore();
        drawn++;
      }
    }

    // Time-Candle Horizontal Lines (when opened from Indices with Time H-Lines drawn)
    if (activeRow && Array.isArray(activeRow.time_hlines) && activeRow.time_hlines.length && candles.length) {
      const yMin = minP;
      const yMax = minP + span;
      const useDate = activeRow.as_of_date || candles[candles.length - 1].date;
      const dayPool = candles.filter((c) => c.date === useDate);
      const pool = dayPool.length ? dayPool : candles;
      activeRow.time_hlines.forEach((tl) => {
        let normHm = String(tl.hm || "").trim();
        const mHm = normHm.match(/^(\d{1,2}):(\d{1,2})$/);
        if (mHm) normHm = `${mHm[1].padStart(2, "0")}:${mHm[2].padStart(2, "0")}`;
        const field = tl.field || "close";
        const match = pool.find((c) => c.hm === normHm);
        if (!match) return;
        const px = Number(match[field] ?? match.close);
        if (!Number.isFinite(px) || px < yMin || px > yMax) return;
        const py = yOf(px);
        ctx.save();
        ctx.strokeStyle = "#38bdf8";
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.moveTo(layout.padL, py);
        ctx.lineTo(w - layout.padR, py);
        ctx.stroke();
        ctx.restore();
      });
    }

    // Indicators: EMA 9, EMA 21, VWAP
    if (cfg.ema9) {
      drawLineSeries(ctx, computeEMA(candles, 9), visStart, visEnd, xOf, yOf, "#fbbf24", 1.3);
    }
    if (cfg.ema21) {
      drawLineSeries(ctx, computeEMA(candles, 21), visStart, visEnd, xOf, yOf, "#c084fc", 1.3);
    }
    if (cfg.vwap) {
      drawLineSeries(ctx, computeSessionVWAP(candles), visStart, visEnd, xOf, yOf, "#ec4899", 1.4);
    }

    // User Drawings
    drawings.forEach((d) => drawSingleTool(ctx, d, xOf, yOf, layout, w, false));
    if (draftDrawing) drawSingleTool(ctx, draftDrawing, xOf, yOf, layout, w, true);

    // Entry Time Arrow Marker (and Exit Marker if available)
    if (activeRow && activeRow.entry_time && activeInterval !== "1d" && activeInterval !== "1mo") {
      const targetDate = activeRow.date || activeRow.trade_date || activeRow.as_of_date || "";
      const eTime = String(activeRow.entry_time).slice(0, 5);
      let eIdx = -1;
      for (let i = 0; i < candles.length; i++) {
        const c = candles[i];
        if (targetDate && c.date !== targetDate) continue;
        if (c.hm === eTime) {
          eIdx = i;
          break;
        }
        if (c.hm <= eTime) eIdx = i;
      }
      if (eIdx >= visStart && eIdx <= visEnd) {
        const ec = candles[eIdx];
        const ex = xOf(eIdx);
        const isBuy = activeRow.signal !== "SELL";
        const arrowCol = isBuy ? "#38bdf8" : "#f59e0b";

        // Vertical entry highlight line
        ctx.save();
        ctx.strokeStyle = "rgba(56, 189, 248, 0.35)";
        ctx.setLineDash([3, 3]);
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(ex, layout.padT);
        ctx.lineTo(ex, layout.padT + layout.plotH);
        ctx.stroke();
        ctx.restore();

        // Arrow triangle & label pill
        const tipY = isBuy ? Math.min(layout.padT + layout.plotH - 26, yOf(ec.low) + 6) : Math.max(layout.padT + 26, yOf(ec.high) - 6);
        const dir = isBuy ? 1 : -1;
        ctx.save();
        ctx.fillStyle = arrowCol;
        ctx.beginPath();
        ctx.moveTo(ex, tipY);
        ctx.lineTo(ex - 6, tipY + dir * 10);
        ctx.lineTo(ex + 6, tipY + dir * 10);
        ctx.closePath();
        ctx.fill();

        const lbl = `${isBuy ? "BUY" : "SELL"} @ ${eTime}`;
        ctx.font = "bold 10px monospace";
        const lw = ctx.measureText(lbl).width + 10;
        const lx = Math.max(layout.padL + 2, Math.min(w - layout.padR - lw - 2, ex - lw / 2));
        const ly = isBuy ? tipY + 13 : tipY - 29;
        ctx.fillStyle = arrowCol;
        ctx.beginPath();
        ctx.roundRect(lx, ly, lw, 16, 4);
        ctx.fill();
        ctx.fillStyle = "#0b101b";
        ctx.fillText(lbl, lx + 5, ly + 11.5);
        ctx.restore();
      }

      // Exit Marker if hit_time / exit_time is HH:MM
      const rawExit = String(activeRow.hit_time || activeRow.exit_time || "");
      const exitMatch = rawExit.match(/^(\d{2}:\d{2})/);
      if (exitMatch && activeRow.outcome && activeRow.outcome !== "OPEN") {
        const xTime = exitMatch[1];
        let xIdx = -1;
        for (let i = 0; i < candles.length; i++) {
          const c = candles[i];
          if (targetDate && c.date !== targetDate) continue;
          if (c.hm === xTime) {
            xIdx = i;
            break;
          }
          if (c.hm <= xTime) xIdx = i;
        }
        if (xIdx >= visStart && xIdx <= visEnd) {
          const xc = candles[xIdx];
          const xx = xOf(xIdx);
          const isWin = activeRow.outcome === "TARGET_ACHIEVED" || activeRow.outcome === "EOD_PROFIT";
          const xCol = isWin ? "#22c55e" : "#ef4444";
          const xLbl = activeRow.outcome === "TARGET_ACHIEVED" ? `✓ TGT ${xTime}` : activeRow.outcome === "FAILED" ? `✕ SL ${xTime}` : `EOD ${xTime}`;
          const xy = isWin ? Math.max(layout.padT + 18, yOf(xc.high) - 18) : Math.min(layout.padT + layout.plotH - 18, yOf(xc.low) + 18);

          ctx.save();
          ctx.font = "bold 10px monospace";
          const xw = ctx.measureText(xLbl).width + 10;
          const xbx = Math.max(layout.padL + 2, Math.min(w - layout.padR - xw - 2, xx - xw / 2));
          ctx.fillStyle = xCol;
          ctx.beginPath();
          ctx.roundRect(xbx, xy - 8, xw, 16, 4);
          ctx.fill();
          ctx.fillStyle = "#0b101b";
          ctx.fillText(xLbl, xbx + 5, xy + 3.5);
          ctx.restore();
        }
      }
    }

    ctx.restore();

    // Right-axis price tags for S/R levels (drawn outside clip, with non-overlapping check)
    if (activeLevels.length) {
      const lvls = activeLevels
        .map((lv) => ({ ...lv, y: yOf(lv.price) }))
        .filter((lv) => lv.y >= layout.padT && lv.y <= layout.padT + layout.plotH)
        .sort((a, b) => a.y - b.y);

      let lastTagY = -999;
      lvls.forEach((lv) => {
        const y = Math.max(lv.y, lastTagY + 17);
        lastTagY = y;
        drawPriceTag(ctx, w - layout.padR, y, `${lv.label} ${lv.price.toFixed(1)}`, lv.color);
      });
    }

    // Volume bars
    if (cfg.volume) {
      let maxVol = 1;
      for (let i = visStart; i <= visEnd; i++) {
        if ((candles[i].volume || 0) > maxVol) maxVol = candles[i].volume;
      }
      for (let i = visStart; i <= visEnd; i++) {
        const c = candles[i];
        const x = xOf(i);
        const up = c.close >= c.open;
        const vh = ((c.volume || 0) / maxVol) * layout.volH;
        ctx.fillStyle = up ? "rgba(34,197,94,0.38)" : "rgba(239,68,68,0.38)";
        ctx.fillRect(x - bodyW / 2, layout.volTop + layout.volH - vh, bodyW, vh);
      }
    }

    // Crosshair & HUD
    const idx = hoverIdx >= visStart && hoverIdx <= visEnd ? hoverIdx : visEnd;
    const hc = candles[idx];
    if (hc) {
      const hx = xOf(idx);
      const hy = hoverYPrice !== null ? yOf(hoverYPrice) : yOf(hc.close);
      ctx.save();
      ctx.strokeStyle = "rgba(226,232,240,0.35)";
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(hx, layout.padT);
      ctx.lineTo(hx, h - layout.padB);
      if (hy >= layout.padT && hy <= layout.padT + layout.plotH) {
        ctx.moveTo(layout.padL, hy);
        ctx.lineTo(w - layout.padR, hy);
      }
      ctx.stroke();
      ctx.restore();

      if (hoverYPrice !== null && hy >= layout.padT && hy <= layout.padT + layout.plotH) {
        drawPriceTag(ctx, w - layout.padR, hy, hoverYPrice.toFixed(2), "#334155", "#f8fafc");
      }

      // Bottom X-axis crosshair badge showing candle time (09:15 .. 15:25 like Zerodha Kite, or date for 1D/1Mo)
      const isHigherTf = activeInterval === "1d" || activeInterval === "1mo";
      const closeTimeLabel = isHigherTf ? hc.time : `${hc.day_label} · ${hc.hm || ""}`;
      ctx.font = "bold 10px monospace";
      const ctw = ctx.measureText(closeTimeLabel).width;
      const cbw = ctw + 12;
      const cbh = 17;
      const cbx = Math.max(layout.padL, Math.min(w - layout.padR - cbw, hx - cbw / 2));
      const cby = h - layout.padB + 4;
      ctx.fillStyle = "#334155";
      ctx.beginPath();
      ctx.roundRect(cbx, cby, cbw, cbh, 4);
      ctx.fill();
      ctx.fillStyle = "#f8fafc";
      ctx.fillText(closeTimeLabel, cbx + 6, cby + 12);

      const col = hc.close >= hc.open ? "#22c55e" : "#ef4444";
      const hud = document.getElementById("chartOhlcHud");
      if (hud) {
        const closeHm = hc.hm || "";
        const timeText = isHigherTf ? hc.time : `${hc.time} <span style="color:#94a3b8;">(${closeHm})</span>`;
        hud.innerHTML =
          `<span style="color:#e2e8f0;font-weight:700;">${timeText}</span> · ` +
          `O:<span style="color:${col}">${hc.open.toFixed(2)}</span> ` +
          `H:<span style="color:${col}">${hc.high.toFixed(2)}</span> ` +
          `L:<span style="color:${col}">${hc.low.toFixed(2)}</span> ` +
          `C:<span style="color:${col}">${hc.close.toFixed(2)}</span> · ` +
          `Vol:${(hc.volume || 0).toLocaleString("en-IN")}`;
      }
    }
  }

  function pointerToData(e) {
    const canvas = document.getElementById("chartCanvas");
    const rect = canvas.getBoundingClientRect();
    const layout = getLayout(rect.width, rect.height);
    const relX = e.clientX - rect.left;
    const relY = e.clientY - rect.top;
    const idx = Math.max(0, Math.min(candles.length - 1, viewStart + ((relX - layout.padL) / layout.plotW) * viewCount - 0.5));
    const visStart = Math.max(0, Math.floor(viewStart));
    const visEnd = Math.min(candles.length - 1, Math.ceil(viewStart + viewCount - 1));
    const bounds = getPriceBounds(visStart, visEnd, layout);
    const price = bounds.pOf(relY);
    return { relX, relY, idx, price, layout, rect };
  }

  function setActiveTool(tool) {
    activeTool = tool;
    draftDrawing = null;
    document.querySelectorAll(".chart-tool-btn").forEach((btn) => {
      const isSel = btn.getAttribute("data-tool") === tool;
      btn.classList.toggle("active-tool", isSel);
    });
    const canvas = document.getElementById("chartCanvas");
    if (canvas) {
      canvas.style.cursor = tool === "crosshair" ? "grab" : "crosshair";
    }
    drawChart();
  }

  function getModalCandleTk(idx) {
    const i = Math.max(0, Math.min(candles.length - 1, Math.round(idx)));
    const c = candles[i];
    return c ? `${c.date}_${c.hm || ""}` : "";
  }

  function loadModalSavedDrawings(sym) {
    try {
      const raw = localStorage.getItem(`n50_drawings_${sym}`);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [];
      return parsed.map((d) => {
        const resIdx = (pt) => {
          if (pt && pt.tk && candles.length) {
            const f = candles.findIndex((c) => `${c.date}_${c.hm || ""}` === pt.tk);
            if (f >= 0) return f;
          }
          return pt ? pt.idx : 0;
        };
        return {
          type: d.type,
          p1: { idx: resIdx(d.p1), price: d.p1.price, tk: d.p1.tk },
          p2: { idx: resIdx(d.p2), price: d.p2.price, tk: d.p2.tk },
        };
      });
    } catch (e) {
      return [];
    }
  }

  function saveModalDrawings(btnEl) {
    if (!activeRow || !activeRow.symbol) return;
    try {
      const payload = drawings.map((d) => ({
        type: d.type,
        p1: { idx: d.p1.idx, price: d.p1.price, tk: d.p1.tk || getModalCandleTk(d.p1.idx) },
        p2: { idx: d.p2.idx, price: d.p2.price, tk: d.p2.tk || getModalCandleTk(d.p2.idx) },
      }));
      localStorage.setItem(`n50_drawings_${activeRow.symbol}`, JSON.stringify(payload));
      if (btnEl) {
        const orig = btnEl.textContent;
        btnEl.textContent = "✓ Saved";
        btnEl.style.color = "#22c55e";
        btnEl.style.borderColor = "#22c55e";
        setTimeout(() => {
          btnEl.textContent = orig;
          btnEl.style.color = "";
          btnEl.style.borderColor = "";
        }, 1500);
      }
    } catch (e) {}
  }

  function removeModalSavedDrawings(btnEl) {
    drawings = [];
    draftDrawing = null;
    if (activeRow && activeRow.symbol) {
      try {
        localStorage.removeItem(`n50_drawings_${activeRow.symbol}`);
      } catch (e) {}
    }
    drawChart();
    if (btnEl) {
      const orig = btnEl.textContent;
      btnEl.textContent = "✓ Removed";
      btnEl.style.color = "#ef4444";
      btnEl.style.borderColor = "#ef4444";
      setTimeout(() => {
        btnEl.textContent = orig;
        btnEl.style.color = "";
        btnEl.style.borderColor = "";
      }, 1500);
    }
  }

  async function openStockChart(row, days = activeDays) {
    ensureChartModal();
    activeRow = row;
    activeDays = days;
    drawings = [];
    draftDrawing = null;
    document.getElementById("chartModal").style.display = "grid";

    document.getElementById("chartTitle").textContent = `${row.symbol} · ${row.security || ""}`;
    document.getElementById("chartSignalBadge").innerHTML = row.signal ? signalBadge(row.signal) : "";
    const chartDate = row.date || row.trade_date || row.as_of_date || "";
    document.getElementById("chartSetupBadge").textContent = row.setup_type
      ? `${row.setup_type}${chartDate ? ` · ${chartDate}` : ""}`
      : `${chartDate}${row.slot ? ` @ ${row.slot}` : ""}`;

    const parts = [];
    if (Number.isFinite(Number(row.entry_price))) parts.push(`<span>Entry: <strong style="color:var(--cyan);">${fmtPrice(row.entry_price)}</strong></span>`);
    if (Number.isFinite(Number(row.target_price))) parts.push(`<span>Target: <strong style="color:var(--green);">${fmtPrice(row.target_price)}</strong></span>`);
    if (Number.isFinite(Number(row.stop_loss))) parts.push(`<span>SL: <strong style="color:var(--red);">${fmtPrice(row.stop_loss)}</strong></span>`);
    if (Number.isFinite(Number(row.risk_reward))) parts.push(`<span>R:R: <strong>1 : ${Number(row.risk_reward).toFixed(2)}</strong></span>`);
    if (Number.isFinite(Number(row.prev_high)) && Number.isFinite(Number(row.prev_low))) {
      parts.push(`<span>Prev H/L/C: <strong>${fmtPrice(row.prev_high)} / ${fmtPrice(row.prev_low)} / ${fmtPrice(row.prev_close)}</strong></span>`);
    } else if (Number.isFinite(Number(row.prev_close))) {
      parts.push(`<span>Prev Close: <strong>${fmtPrice(row.prev_close)}</strong></span>`);
    }
    const ltpVal = row.ltp ?? row.price ?? row.exit_price ?? row.day_close;
    if (Number.isFinite(Number(ltpVal))) parts.push(`<span>Price: <strong>${fmtPrice(ltpVal)}</strong></span>`);
    if (Number.isFinite(Number(row.change_pct))) {
      const col = row.change_pct >= 0 ? "var(--green)" : "var(--red)";
      parts.push(`<span>Day Chg: <strong style="color:${col};">${fmtPct(row.change_pct)}</strong></span>`);
    }
    document.getElementById("chartLevelsBar").innerHTML = parts.join("");

    const loading = document.getElementById("chartLoading");
    loading.style.display = "grid";
    document.getElementById("chartOhlcHud").textContent = "";

    try {
      const qs = new URLSearchParams({ days: String(days), tf: activeInterval === "1d" || activeInterval === "1mo" ? activeInterval : "5m" });
      if (chartDate) qs.set("date", chartDate);
      const res = await fetch(`/api/nifty50/chart/${encodeURIComponent(row.symbol)}?${qs.toString()}`);
      const data = await res.json();
      if (!res.ok) {
        rawCandles = [];
        candles = [];
        drawChart();
        document.getElementById("chartOhlcHud").textContent = data.error || "No 5-minute data available for this date.";
      } else {
        rawCandles = data.candles || [];
        candles = aggregateCandles(rawCandles, activeInterval);
        drawings = loadModalSavedDrawings(row.symbol);
        resetView();
      }
    } catch (err) {
      document.getElementById("chartOhlcHud").textContent = `Error loading chart: ${err.message}`;
    } finally {
      loading.style.display = "none";
    }
  }

  function closeStockChart() {
    document.getElementById("chartModal").style.display = "none";
    activeRow = null;
    rawCandles = [];
    candles = [];
    drawings = [];
    draftDrawing = null;
  }

  function ensureChartModal() {
    if (!document.getElementById("chartSharedStyles")) {
      const st = document.createElement("style");
      st.id = "chartSharedStyles";
      st.textContent = `
        .clickable-row { cursor: pointer; }
        .clickable-row:hover td { background: rgba(56, 189, 248, 0.09) !important; }
        #chartDrawingToolbar {
          display: flex; flex-direction: column; gap: 4px; width: 44px; flex-shrink: 0;
          background: #0f172a; border: 1px solid rgba(148,163,184,0.16);
          border-radius: 10px; padding: 6px 5px; align-items: center;
        }
        .tv-tool-btn {
          position: relative; width: 32px; height: 32px; padding: 0; display: grid; place-items: center;
          background: transparent; color: #94a3b8; border: 1px solid transparent; border-radius: 7px;
          cursor: pointer; transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease;
        }
        .tv-tool-btn:hover { background: rgba(148,163,184,0.12); color: #f1f5f9; }
        .tv-tool-btn.active-tool {
          background: rgba(56,189,248,0.16) !important; color: #38bdf8 !important;
          border-color: rgba(56,189,248,0.45) !important;
        }
        .tv-tool-btn[data-tip]:hover::after {
          content: attr(data-tip); position: absolute; left: 42px; top: 50%; transform: translateY(-50%);
          background: #1e293b; color: #f8fafc; border: 1px solid rgba(148,163,184,0.25);
          padding: 4px 9px; border-radius: 6px; font-size: 0.72rem; font-weight: 500;
          white-space: nowrap; z-index: 50; pointer-events: none; box-shadow: 0 6px 18px rgba(0,0,0,0.45);
        }
        .tv-tool-sep { height: 1px; width: 22px; background: rgba(148,163,184,0.18); margin: 3px 0; }
      `;
      document.head.appendChild(st);
    }
    if (document.getElementById("chartModal")) return;
    const div = document.createElement("div");
    div.innerHTML = `
      <div id="chartModal" style="display:none; position:fixed; inset:0; background:rgba(0,0,0,0.82); z-index:110; place-items:center; padding:10px;">
        <div class="controls-card" style="max-width:97vw; width:97vw; height:94vh; display:flex; flex-direction:column; margin:0; box-shadow:0 24px 60px rgba(0,0,0,0.75); padding:12px 14px;">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap; margin-bottom:8px;">
            <div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap;">
              <h2 id="chartTitle" style="font-size:1.08rem; margin:0;">—</h2>
              <span id="chartSignalBadge"></span>
              <span id="chartSetupBadge" class="pill" style="font-size:0.74rem;"></span>
            </div>
            <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
              <div style="display:flex; gap:3px;">
                <button type="button" class="btn btn-primary chart-tf-btn" data-tf="5m" style="padding:4px 9px; font-size:0.76rem;">5m</button>
                <button type="button" class="btn btn-secondary chart-tf-btn" data-tf="15m" style="padding:4px 9px; font-size:0.76rem;">15m</button>
                <button type="button" class="btn btn-secondary chart-tf-btn" data-tf="1d" style="padding:4px 9px; font-size:0.76rem;">1D</button>
                <button type="button" class="btn btn-secondary chart-tf-btn" data-tf="1mo" style="padding:4px 9px; font-size:0.76rem;">1Mo</button>
              </div>
              <div style="display:flex; gap:3px;" id="chartDaysGroup">
                <button type="button" class="btn btn-secondary chart-day-btn" data-days="2" style="padding:4px 9px; font-size:0.76rem;">2D</button>
                <button type="button" class="btn btn-primary chart-day-btn" data-days="3" style="padding:4px 9px; font-size:0.76rem;">3D</button>
                <button type="button" class="btn btn-secondary chart-day-btn" data-days="5" style="padding:4px 9px; font-size:0.76rem;">5D</button>
                <button type="button" class="btn btn-secondary chart-day-btn" data-days="10" style="padding:4px 9px; font-size:0.76rem;">10D</button>
                <button type="button" class="btn btn-secondary chart-day-btn" data-days="22" style="padding:4px 9px; font-size:0.76rem;">1M</button>
                <button type="button" class="btn btn-secondary chart-day-btn" data-days="60" style="padding:4px 9px; font-size:0.76rem;">Max</button>
              </div>
              <select id="chartStyleSelect" style="padding:4px 8px; font-size:0.76rem; background:var(--bg-elevated, #111827); color:var(--text); border:1px solid var(--border); border-radius:6px;">
                <option value="candles">Candles</option>
                <option value="hollow">Hollow Candles</option>
                <option value="line">Line</option>
              </select>
              <button type="button" class="btn btn-secondary" id="chartZoomInBtn" title="Zoom In" style="padding:4px 9px; font-size:0.78rem;">+</button>
              <button type="button" class="btn btn-secondary" id="chartZoomOutBtn" title="Zoom Out" style="padding:4px 9px; font-size:0.78rem;">−</button>
              <button type="button" class="btn btn-secondary" id="chartSaveDrawBtn" title="Save drawings for this stock" style="padding:4px 9px; font-size:0.76rem;">💾 Save</button>
              <button type="button" class="btn btn-secondary" id="chartDelDrawBtn" title="Remove saved drawings for this stock" style="padding:4px 9px; font-size:0.76rem; color:#f87171;">🗑 Del</button>
              <button type="button" class="btn btn-secondary" id="chartResetBtn" title="Reset View / Auto Fit" style="padding:4px 9px; font-size:0.76rem;">Auto</button>
              <button type="button" class="btn btn-secondary" id="chartCloseBtn" style="padding:4px 10px;">✕</button>
            </div>
          </div>
          <div style="display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; padding:6px 10px; background:rgba(255,255,255,0.03); border-radius:8px; margin-bottom:8px; font-size:0.76rem;">
            <div id="chartLevelsBar" style="display:flex; gap:12px; flex-wrap:wrap;" class="mono"></div>
            <div style="display:flex; gap:10px; flex-wrap:wrap; align-items:center;">
              <label style="display:flex; align-items:center; gap:4px; cursor:pointer;"><input type="checkbox" id="ind_ema9" /> <span style="color:#fbbf24;">EMA 9</span></label>
              <label style="display:flex; align-items:center; gap:4px; cursor:pointer;"><input type="checkbox" id="ind_ema21" /> <span style="color:#c084fc;">EMA 21</span></label>
              <label style="display:flex; align-items:center; gap:4px; cursor:pointer;"><input type="checkbox" id="ind_vwap" /> <span style="color:#ec4899;">VWAP</span></label>
              <label style="display:flex; align-items:center; gap:4px; cursor:pointer;"><input type="checkbox" id="ind_levels" /> <span>S/R Levels</span></label>
              <label style="display:flex; align-items:center; gap:4px; cursor:pointer;"><input type="checkbox" id="ind_volume" /> <span>Vol</span></label>
            </div>
          </div>
          <div style="display:flex; gap:8px; align-items:stretch; flex:1; min-height:0;">
            <div id="chartDrawingToolbar">
              <button type="button" class="tv-tool-btn chart-tool-btn active-tool" data-tool="crosshair" data-tip="Crosshair &amp; Pan (C / 1)">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><line x1="12" y1="3" x2="12" y2="9"/><line x1="12" y1="15" x2="12" y2="21"/><line x1="3" y1="12" x2="9" y2="12"/><line x1="15" y1="12" x2="21" y2="12"/><circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none"/></svg>
              </button>
              <button type="button" class="tv-tool-btn chart-tool-btn" data-tool="measure" data-tip="Price &amp; Time Range (M / 2)">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M16.5 3.5l4 4L7.5 20.5l-4-4L16.5 3.5z"/><line x1="13.5" y1="6.5" x2="15.5" y2="8.5"/><line x1="10.5" y1="9.5" x2="12.5" y2="11.5"/><line x1="7.5" y1="12.5" x2="9.5" y2="14.5"/></svg>
              </button>
              <button type="button" class="tv-tool-btn chart-tool-btn" data-tool="trendline" data-tip="Trendline (T / 3)">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><line x1="5" y1="18" x2="19" y2="6"/><circle cx="5" cy="18" r="2" fill="#0f172a"/><circle cx="19" cy="6" r="2" fill="#0f172a"/></svg>
              </button>
              <button type="button" class="tv-tool-btn chart-tool-btn" data-tool="hline" data-tip="Horizontal Line (H / 4)">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><line x1="3" y1="12" x2="21" y2="12"/><circle cx="12" cy="12" r="2.2" fill="#0f172a"/></svg>
              </button>
              <button type="button" class="tv-tool-btn chart-tool-btn" data-tool="rect" data-tip="Zone / Rectangle (R / 5)">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round"><rect x="4" y="6" width="16" height="12" rx="1.5" fill="currentColor" fill-opacity="0.12"/><circle cx="4" cy="6" r="1.8" fill="#0f172a"/><circle cx="20" cy="18" r="1.8" fill="#0f172a"/></svg>
              </button>
              <button type="button" class="tv-tool-btn chart-tool-btn" data-tool="fib" data-tip="Fib Retracement (F / 6)">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><line x1="4" y1="6" x2="20" y2="6"/><line x1="4" y1="10" x2="20" y2="10" stroke-dasharray="2.5 2.5"/><line x1="4" y1="14" x2="20" y2="14" stroke-dasharray="2.5 2.5"/><line x1="4" y1="18" x2="20" y2="18"/><circle cx="6" cy="6" r="1.5" fill="currentColor" stroke="none"/><circle cx="18" cy="18" r="1.5" fill="currentColor" stroke="none"/></svg>
              </button>
              <div class="tv-tool-sep"></div>
              <button type="button" class="tv-tool-btn" id="toolUndoBtn" data-tip="Undo Drawing (Z / Ctrl+Z)">
                <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 14L4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/></svg>
              </button>
              <button type="button" class="tv-tool-btn" id="toolClearBtn" data-tip="Clear All Drawings (X / Del)">
                <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>
              </button>
            </div>
            <div style="position:relative; flex:1; height:100%; min-height:420px; background:#0b101b; border:1px solid var(--border); border-radius:10px; overflow:hidden;">
              <canvas id="chartCanvas" style="width:100%; height:100%; display:block; cursor:grab;"></canvas>
              <div id="chartOhlcHud" class="mono" style="position:absolute; top:8px; left:12px; font-size:0.75rem; color:var(--text-muted); pointer-events:none; background:rgba(11,16,27,0.84); padding:3px 8px; border-radius:6px;"></div>
              <div id="chartLoading" style="position:absolute; inset:0; display:none; place-items:center; font-size:0.9rem; color:var(--text-muted); background:rgba(11,16,27,0.75);">Loading 5-minute chart...</div>
            </div>
          </div>
          <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; font-size:0.70rem; color:rgba(148,163,184,0.65); margin-top:6px;">
            <span>Shortcuts: <strong>C/1</strong> Crosshair · <strong>M/2</strong> Range · <strong>T/3</strong> Trendline · <strong>H/4</strong> H-Line · <strong>R/5</strong> Rect · <strong>F/6</strong> Fib · <strong>Z/Ctrl+Z</strong> Undo · <strong>X/Del</strong> Clear · <strong>Esc</strong> Reset/Close</span>
            <span>Drag: Pan Left/Right &amp; Up/Down · Wheel: Zoom · Shift+Wheel / Trackpad: Scroll · Drag Right Axis: Y-Scale · Double-click: Reset</span>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(div.firstElementChild);
  }

  function initChartUI() {
    ensureChartModal();
    const canvas = document.getElementById("chartCanvas");
    if (!canvas) return;

    document.getElementById("chartCloseBtn").addEventListener("click", closeStockChart);
    document.getElementById("chartModal").addEventListener("click", (e) => {
      if (e.target.id === "chartModal") closeStockChart();
    });
    document.addEventListener("keydown", (e) => {
      const modal = document.getElementById("chartModal");
      if (!modal || modal.style.display === "none") return;
      const tag = (e.target && e.target.tagName) ? e.target.tagName.toUpperCase() : "";
      if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;

      if (e.key === "Escape") {
        if (draftDrawing) {
          draftDrawing = null;
          drawChart();
        } else if (activeTool !== "crosshair") {
          setActiveTool("crosshair");
        } else {
          closeStockChart();
        }
        return;
      }

      const k = e.key.toLowerCase();
      if ((e.ctrlKey || e.metaKey) && k === "z") {
        e.preventDefault();
        drawings.pop();
        draftDrawing = null;
        drawChart();
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;

      const toolMap = {
        c: "crosshair", "1": "crosshair",
        m: "measure",   "2": "measure",
        t: "trendline", "3": "trendline",
        h: "hline",     "4": "hline",
        r: "rect",      "5": "rect",
        f: "fib",       "6": "fib",
      };
      if (toolMap[k]) {
        e.preventDefault();
        setActiveTool(toolMap[k]);
      } else if (k === "z") {
        e.preventDefault();
        drawings.pop();
        draftDrawing = null;
        drawChart();
      } else if (k === "x" || e.key === "Delete" || e.key === "Backspace") {
        e.preventDefault();
        drawings = [];
        draftDrawing = null;
        drawChart();
      }
    });

    // Days switcher (2D, 3D, 5D)
    document.querySelectorAll(".chart-day-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeDays = Number(btn.getAttribute("data-days"));
        document.querySelectorAll(".chart-day-btn").forEach((b) => {
          const isSel = Number(b.getAttribute("data-days")) === activeDays;
          b.className = isSel ? "btn btn-primary chart-day-btn" : "btn btn-secondary chart-day-btn";
        });
        if (activeRow) openStockChart(activeRow, activeDays);
      });
    });

    // Interval switcher (5m, 15m, 1D, 1Mo)
    document.querySelectorAll(".chart-tf-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextTf = btn.getAttribute("data-tf");
        const prevWasHigher = activeInterval === "1d" || activeInterval === "1mo";
        const nextIsHigher = nextTf === "1d" || nextTf === "1mo";
        activeInterval = nextTf;
        document.querySelectorAll(".chart-tf-btn").forEach((b) => {
          const isSel = b.getAttribute("data-tf") === activeInterval;
          b.className = isSel ? "btn btn-primary chart-tf-btn" : "btn btn-secondary chart-tf-btn";
        });
        const daysGrp = document.getElementById("chartDaysGroup");
        if (daysGrp) daysGrp.style.display = nextIsHigher ? "none" : "flex";
        if (activeRow && (nextIsHigher || prevWasHigher)) {
          openStockChart(activeRow, activeDays);
        } else {
          candles = aggregateCandles(rawCandles, activeInterval);
          resetView();
        }
      });
    });

    // Chart style
    document.getElementById("chartStyleSelect").addEventListener("change", (e) => {
      chartStyle = e.target.value;
      drawChart();
    });

    // Indicator toggles
    ["ema9", "ema21", "vwap", "levels", "volume"].forEach((key) => {
      const el = document.getElementById(`ind_${key}`);
      if (el) {
        el.checked = cfg[key];
        el.addEventListener("change", () => {
          cfg[key] = el.checked;
          drawChart();
        });
      }
    });

    // Zoom & Reset buttons
    document.getElementById("chartZoomInBtn").addEventListener("click", () => {
      const center = viewStart + viewCount / 2;
      viewCount = Math.max(15, viewCount * 0.75);
      viewStart = center - viewCount / 2;
      clampView();
      drawChart();
    });
    document.getElementById("chartZoomOutBtn").addEventListener("click", () => {
      const center = viewStart + viewCount / 2;
      viewCount = Math.min(candles.length, viewCount * 1.33);
      viewStart = center - viewCount / 2;
      clampView();
      drawChart();
    });
    document.getElementById("chartSaveDrawBtn").addEventListener("click", (e) => saveModalDrawings(e.currentTarget));
    document.getElementById("chartDelDrawBtn").addEventListener("click", (e) => removeModalSavedDrawings(e.currentTarget));
    document.getElementById("chartResetBtn").addEventListener("click", resetView);

    // Drawing tools
    document.querySelectorAll(".chart-tool-btn").forEach((btn) => {
      btn.addEventListener("click", () => setActiveTool(btn.getAttribute("data-tool")));
    });
    document.getElementById("toolUndoBtn").addEventListener("click", () => {
      drawings.pop();
      draftDrawing = null;
      drawChart();
    });
    document.getElementById("toolClearBtn").addEventListener("click", () => {
      drawings = [];
      draftDrawing = null;
      drawChart();
    });

    // Mouse Wheel Zoom & Horizontal Trackpad Pan
    canvas.addEventListener(
      "wheel",
      (e) => {
        if (!candles.length) return;
        e.preventDefault();
        if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) {
          const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
          const rect = canvas.getBoundingClientRect();
          const layout = getLayout(rect.width, rect.height);
          viewStart += (delta / layout.plotW) * viewCount;
          clampView();
          drawChart();
          return;
        }
        const { idx } = pointerToData(e);
        const ratio = (idx - viewStart) / viewCount;
        const factor = e.deltaY > 0 ? 1.15 : 0.87;
        const nextCount = Math.max(15, Math.min(candles.length * 1.5, viewCount * factor));
        viewStart = idx - ratio * nextCount;
        viewCount = nextCount;
        clampView();
        drawChart();
      },
      { passive: false }
    );

    // Mouse Down (Pan / Y-scale / Draw)
    canvas.addEventListener("mousedown", (e) => {
      if (!candles.length) return;
      const pt = pointerToData(e);
      if (pt.relX > pt.rect.width - pt.layout.padR) {
        dragMode = "yscale";
        dragStartY = e.clientY;
        dragStartYScale = yScaleMult;
        return;
      }

      if (activeTool === "crosshair") {
        dragMode = "pan";
        dragStartX = e.clientX;
        dragStartY = e.clientY;
        dragStartViewStart = viewStart;
        dragStartYPan = yPanOffset;
        const visStart = Math.max(0, Math.floor(viewStart));
        const visEnd = Math.min(candles.length - 1, Math.ceil(viewStart + viewCount - 1));
        dragStartPriceSpan = getPriceBounds(visStart, visEnd, pt.layout).span;
        canvas.style.cursor = "grabbing";
        return;
      }

      if (activeTool === "hline") {
        drawings.push({ type: "hline", p1: { idx: pt.idx, price: pt.price }, p2: { idx: pt.idx, price: pt.price } });
        setActiveTool("crosshair");
        return;
      }

      if (!draftDrawing) {
        draftDrawing = { type: activeTool, p1: { idx: pt.idx, price: pt.price }, p2: { idx: pt.idx, price: pt.price } };
        dragMode = "draw";
      } else {
        draftDrawing.p2 = { idx: pt.idx, price: pt.price };
        drawings.push(draftDrawing);
        draftDrawing = null;
        dragMode = null;
        setActiveTool("crosshair");
      }
      drawChart();
    });

    window.addEventListener("mousemove", (e) => {
      if (!candles.length || document.getElementById("chartModal").style.display === "none") return;
      const pt = pointerToData(e);
      hoverIdx = Math.round(pt.idx);
      hoverYPrice = pt.price;

      if (dragMode === "pan") {
        const dx = e.clientX - dragStartX;
        const dy = e.clientY - dragStartY;
        const barsDelta = (dx / pt.layout.plotW) * viewCount;
        viewStart = dragStartViewStart - barsDelta;
        yPanOffset = dragStartYPan + (dy / pt.layout.plotH) * dragStartPriceSpan;
        clampView();
      } else if (dragMode === "yscale") {
        const dy = e.clientY - dragStartY;
        yScaleMult = Math.max(0.3, Math.min(4.0, dragStartYScale * (1 + dy / 180)));
      } else if (draftDrawing) {
        draftDrawing.p2 = { idx: pt.idx, price: pt.price };
      }
      drawChart();
    });

    window.addEventListener("mouseup", (e) => {
      if (dragMode === "pan") {
        canvas.style.cursor = activeTool === "crosshair" ? "grab" : "crosshair";
      } else if (dragMode === "draw" && draftDrawing) {
        const pt = pointerToData(e);
        const dist = Math.abs(pt.idx - draftDrawing.p1.idx);
        const pDiff = Math.abs(pt.price - draftDrawing.p1.price);
        if (dist > 0.5 || pDiff > 0) {
          draftDrawing.p2 = { idx: pt.idx, price: pt.price };
          drawings.push(draftDrawing);
          draftDrawing = null;
          setActiveTool("crosshair");
        }
      }
      dragMode = null;
      if (candles.length && document.getElementById("chartModal").style.display !== "none") {
        drawChart();
      }
    });

    canvas.addEventListener("dblclick", resetView);
    window.addEventListener("resize", () => {
      if (candles.length && document.getElementById("chartModal").style.display !== "none") {
        drawChart();
      }
    });
  }

  window.openStockChart = openStockChart;
  window.addEventListener("DOMContentLoaded", initChartUI);
})();
