/* Per-Card Full Interactive TradingView-Style Chart & Drawing Tools Engine */

(function () {
  let activeInstance = null;
  let allInstances = [];

  function ensureMultiChartStyles() {
    if (document.getElementById("multiChartEngineStyles")) return;
    const st = document.createElement("style");
    st.id = "multiChartEngineStyles";
    st.textContent = `
      .mc-toolbar-col {
        display: flex; flex-direction: column; gap: 3px; width: 34px; flex-shrink: 0;
        background: #0b101b; border: 1px solid rgba(148,163,184,0.16);
        border-radius: 8px; padding: 4px 3px; align-items: center;
      }
      .mc-toolbar-col .tv-tool-btn {
        width: 26px; height: 26px; border-radius: 6px;
      }
      .mc-toolbar-col .tv-tool-btn svg {
        width: 14px; height: 14px;
      }
      .mc-toolbar-col .tv-tool-sep {
        width: 18px; height: 1px; background: rgba(148,163,184,0.18); margin: 2px 0;
      }
      .mc-ctrl-strip {
        display: flex; justify-content: space-between; align-items: center; gap: 6px;
        flex-wrap: wrap; padding: 4px 8px; background: rgba(255,255,255,0.03);
        border-radius: 6px; margin-bottom: 6px; font-size: 0.70rem;
      }
      .mc-ctrl-strip select, .mc-ctrl-strip button {
        font-size: 0.69rem !important; padding: 2px 6px !important; border-radius: 5px !important;
      }
      .mc-ind-lbl {
        display: inline-flex; align-items: center; gap: 3px; cursor: pointer; font-size: 0.68rem; color: #94a3b8;
      }
      .mc-ind-lbl input { margin: 0; cursor: pointer; }
    `;
    document.head.appendChild(st);
  }

  function calcEMA(values, period) {
    const out = new Array(values.length).fill(null);
    if (values.length < period) return out;
    const k = 2 / (period + 1);
    let sum = 0;
    for (let i = 0; i < period; i++) sum += values[i];
    let prev = sum / period;
    out[period - 1] = prev;
    for (let i = period; i < values.length; i++) {
      prev = values[i] * k + prev * (1 - k);
      out[i] = prev;
    }
    return out;
  }

  function calcVWAP(candles) {
    const out = [];
    let cumPV = 0, cumV = 0, curDate = "";
    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      if (c.date !== curDate) {
        curDate = c.date;
        cumPV = 0;
        cumV = 0;
      }
      const tp = (c.high + c.low + c.close) / 3;
      const v = c.volume || 1;
      cumPV += tp * v;
      cumV += v;
      out.push(cumV > 0 ? cumPV / cumV : tp);
    }
    return out;
  }

  function aggregateCandles(raw, interval) {
    if (!raw || !raw.length) return [];
    if (interval !== "15m") return raw.slice();
    const out = [];
    let bucket = null;
    for (let i = 0; i < raw.length; i++) {
      const c = raw[i];
      const hm = c.hm || "09:15";
      const [hh, mm] = hm.split(":").map(Number);
      const totalMins = hh * 60 + mm;
      const bMin = Math.floor((totalMins - 555) / 15) * 15 + 555;
      const key = `${c.date}_${bMin}`;
      if (!bucket || bucket._key !== key) {
        if (bucket) out.push(bucket);
        const bh = String(Math.floor(bMin / 60)).padStart(2, "0");
        const bm = String(bMin % 60).padStart(2, "0");
        const eh = String(Math.floor((bMin + 15) / 60)).padStart(2, "0");
        const em = String((bMin + 15) % 60).padStart(2, "0");
        bucket = {
          _key: key,
          date: c.date,
          day_label: c.day_label,
          hm: `${bh}:${bm}`,
          close_hm: `${eh}:${em}`,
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

  function mountInteractiveChart(cardEl, row, cdata, opts = {}) {
    ensureMultiChartStyles();
    const sym = row.symbol;
    let rawCandles = (cdata && cdata.candles) || [];
    let activeInterval = opts.tf || "5m";
    let candles = aggregateCandles(rawCandles, activeInterval);
    let chartStyle = "candles";
    const cfg = { ema9: false, ema21: false, vwap: false, levels: false, volume: false };

    function getTwoDayView(list) {
      if (!list || !list.length) return { start: 0, count: 20 };
      const uniq = [];
      for (let i = list.length - 1; i >= 0; i--) {
        const d = list[i].date;
        if (!uniq.includes(d)) uniq.push(d);
        if (uniq.length >= 2) break;
      }
      const targetDates = new Set(uniq);
      let start = list.findIndex(c => targetDates.has(c.date));
      if (start < 0) start = 0;
      const count = Math.max(20, list.length - start);
      return { start, count };
    }

    function getCloseHm(c) {
      if (!c) return "";
      if (c.close_hm) return c.close_hm;
      if (!c.hm || !c.hm.includes(":")) return "";
      const [hh, mm] = c.hm.split(":").map(Number);
      const tot = hh * 60 + mm + (activeInterval === "15m" ? 15 : 5);
      return `${String(Math.floor(tot / 60)).padStart(2, "0")}:${String(tot % 60).padStart(2, "0")}`;
    }

    const initView = getTwoDayView(candles);
    let viewStart = initView.start;
    let viewCount = initView.count;
    let yScaleMult = 1.0;
    let yPanOffset = 0.0;
    let hoverIdx = -1;
    let hoverYPrice = null;

    function getCandleTimeKey(idx) {
      const i = Math.max(0, Math.min(candles.length - 1, Math.round(idx)));
      const c = candles[i];
      return c ? `${c.date}_${c.hm || ""}` : "";
    }

    function resolveSavedIdx(pt) {
      if (pt && pt.tk && candles.length) {
        const found = candles.findIndex(c => `${c.date}_${c.hm || ""}` === pt.tk);
        if (found >= 0) return found;
      }
      return pt ? pt.idx : 0;
    }

    function loadSavedDrawings() {
      try {
        const raw = localStorage.getItem(`n50_drawings_${sym}`);
        if (!raw) return [];
        const parsed = JSON.parse(raw);
        if (!Array.isArray(parsed)) return [];
        return parsed.map(d => ({
          type: d.type,
          p1: { idx: resolveSavedIdx(d.p1), price: d.p1.price, tk: d.p1.tk },
          p2: { idx: resolveSavedIdx(d.p2), price: d.p2.price, tk: d.p2.tk },
        }));
      } catch (e) {
        return [];
      }
    }

    function saveCurrentDrawings(btnEl) {
      try {
        const payload = drawings.map(d => ({
          type: d.type,
          p1: { idx: d.p1.idx, price: d.p1.price, tk: d.p1.tk || getCandleTimeKey(d.p1.idx) },
          p2: { idx: d.p2.idx, price: d.p2.price, tk: d.p2.tk || getCandleTimeKey(d.p2.idx) },
        }));
        localStorage.setItem(`n50_drawings_${sym}`, JSON.stringify(payload));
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

    function removeSavedDrawings(btnEl, includeOverlays = false) {
      drawings = [];
      draftDrawing = null;
      if (includeOverlays) {
        timeHLines = [];
        psychLines = [];
      }
      try {
        localStorage.removeItem(`n50_drawings_${sym}`);
      } catch (e) {}
      draw();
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

    let activeTool = "crosshair";
    let drawings = loadSavedDrawings();
    let draftDrawing = null;
    let hideDrawings = false;
    let timeHLines = []; // [{ price, label, color }]
    let psychLines = []; // [{ price, label, major }]

    function getPsychStep(refPrice) {
      if (sym === "SENSEX" || sym === "^BSESN" || sym === "NIFTYBANK" || sym === "^NSEBANK" || sym === "NIFTYNEXT50" || sym === "^NSMIDCP") return 500;
      if (sym === "NIFTYFINSERVICE" || sym === "NIFTY_FIN_SERVICE.NS" || sym === "NIFTY50" || sym === "^NSEI") return 200;
      if (sym === "NIFTYMIDSELECT" || sym === "NIFTY_MID_SELECT.NS") return 100;
      if (sym === "CRUDEOIL" || sym === "CL=F" || sym === "BZ=F") return 1;
      if (sym === "USDINR" || sym === "INR=X") return 0.25;
      if (refPrice >= 30000) return 500;
      if (refPrice >= 10000) return 100;
      if (refPrice >= 2000) return 50;
      if (refPrice >= 500) return 25;
      if (refPrice >= 100) return 10;
      if (refPrice >= 20) return 2;
      return 0.5;
    }
    let dragMode = null;
    let dragStartX = 0, dragStartY = 0, dragStartVS = 0, dragStartYP = 0, dragStartYScale = 1, dragStartSpan = 10;

    cardEl.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px; gap:6px; flex-wrap:wrap;">
        <div style="display:flex; align-items:center; gap:6px; min-width:0;">
          <span class="muted mono" style="font-size:0.74rem;">#${opts.rank || 1}</span>
          <strong style="font-size:0.94rem;">${sym}</strong>
          <span class="badge mc-chg-badge ${row._side === "GAINER" ? "buy" : "sell"}" style="font-size:0.68rem; padding:1px 6px;">${opts.fmtPct ? opts.fmtPct(row.change_pct) : row.change_pct + "%"}</span>
          <span class="mono" style="font-size:0.78rem;"><strong class="mc-price-lbl">${opts.fmtPrice ? opts.fmtPrice(row.price) : row.price}</strong></span>
        </div>
        <div style="display:flex; align-items:center; gap:4px;">
          <button type="button" class="btn btn-secondary mc-tf-btn ${activeInterval === "5m" ? "btn-primary" : ""}" data-tf="5m" style="padding:2px 6px; font-size:0.69rem;">5m</button>
          <button type="button" class="btn btn-secondary mc-tf-btn ${activeInterval === "15m" ? "btn-primary" : ""}" data-tf="15m" style="padding:2px 6px; font-size:0.69rem;">15m</button>
          <select class="mc-style-sel" style="background:var(--bg-elevated); border:1px solid var(--border); color:var(--text); border-radius:5px; padding:2px 5px; font-size:0.69rem;">
            <option value="candles" selected>Candles</option>
            <option value="hollow">Hollow</option>
            <option value="line">Line</option>
          </select>
          <button type="button" class="btn btn-secondary mc-zin-btn" title="Zoom In" style="padding:2px 6px; font-size:0.70rem;">+</button>
          <button type="button" class="btn btn-secondary mc-zout-btn" title="Zoom Out" style="padding:2px 6px; font-size:0.70rem;">−</button>
          <button type="button" class="btn btn-secondary mc-save-btn" title="Save drawings for this stock" style="padding:2px 7px; font-size:0.69rem;">💾 Save</button>
          <button type="button" class="btn btn-secondary mc-del-btn" title="Remove saved drawings for this stock" style="padding:2px 7px; font-size:0.69rem; color:#f87171;">🗑 Del</button>
          <button type="button" class="btn btn-secondary mc-auto-btn" title="Auto Fit / Reset" style="padding:2px 6px; font-size:0.69rem;">Auto</button>
          <button type="button" class="btn btn-secondary mc-exp-btn" title="Full Screen Modal" style="padding:2px 7px; font-size:0.69rem;">⛶</button>
        </div>
      </div>
      <div class="mc-ctrl-strip">
        <div class="mc-hud mono" style="color:var(--text-muted); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; max-width:58%;">Hover candles for OHLC &amp; closing time</div>
        <div style="display:flex; gap:7px; flex-wrap:wrap; align-items:center;">
          <label class="mc-ind-lbl"><input type="checkbox" class="mc-ind" data-k="ema9" /> <span style="color:#fbbf24;">EMA 9</span></label>
          <label class="mc-ind-lbl"><input type="checkbox" class="mc-ind" data-k="ema21" /> <span style="color:#c084fc;">EMA 21</span></label>
          <label class="mc-ind-lbl"><input type="checkbox" class="mc-ind" data-k="vwap" /> <span style="color:#ec4899;">VWAP</span></label>
          <label class="mc-ind-lbl"><input type="checkbox" class="mc-ind" data-k="levels" /> <span>S/R</span></label>
          <label class="mc-ind-lbl"><input type="checkbox" class="mc-ind" data-k="volume" /> <span>Vol</span></label>
        </div>
      </div>
      <div style="display:flex; gap:6px; align-items:stretch;">
        <div class="mc-toolbar-col">
          <button type="button" class="tv-tool-btn mc-tool-btn active-tool" data-tool="crosshair" data-tip="Crosshair (C / 1)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><line x1="12" y1="3" x2="12" y2="9"/><line x1="12" y1="15" x2="12" y2="21"/><line x1="3" y1="12" x2="9" y2="12"/><line x1="15" y1="12" x2="21" y2="12"/><circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none"/></svg>
          </button>
          <button type="button" class="tv-tool-btn mc-tool-btn" data-tool="measure" data-tip="Price &amp; Time Range (M / 2)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M16.5 3.5l4 4L7.5 20.5l-4-4L16.5 3.5z"/><line x1="13.5" y1="6.5" x2="15.5" y2="8.5"/><line x1="10.5" y1="9.5" x2="12.5" y2="11.5"/></svg>
          </button>
          <button type="button" class="tv-tool-btn mc-tool-btn" data-tool="trendline" data-tip="Trendline (T / 3)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><line x1="5" y1="18" x2="19" y2="6"/><circle cx="5" cy="18" r="2" fill="#0f172a"/><circle cx="19" cy="6" r="2" fill="#0f172a"/></svg>
          </button>
          <button type="button" class="tv-tool-btn mc-tool-btn" data-tool="hline" data-tip="Horizontal Line (H / 4)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><line x1="3" y1="12" x2="21" y2="12"/><circle cx="12" cy="12" r="2.2" fill="#0f172a"/></svg>
          </button>
          <button type="button" class="tv-tool-btn mc-tool-btn" data-tool="rect" data-tip="Rectangle (R / 5)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round"><rect x="4" y="6" width="16" height="12" rx="1.5" fill="currentColor" fill-opacity="0.12"/></svg>
          </button>
          <button type="button" class="tv-tool-btn mc-tool-btn" data-tool="fib" data-tip="Fib Retracement (F / 6)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><line x1="4" y1="6" x2="20" y2="6"/><line x1="4" y1="10" x2="20" y2="10" stroke-dasharray="2.5 2.5"/><line x1="4" y1="14" x2="20" y2="14" stroke-dasharray="2.5 2.5"/><line x1="4" y1="18" x2="20" y2="18"/></svg>
          </button>
          <div class="tv-tool-sep"></div>
          <button type="button" class="tv-tool-btn mc-undo-btn" data-tip="Undo (Z / Ctrl+Z)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 14L4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/></svg>
          </button>
          <button type="button" class="tv-tool-btn mc-clear-btn" data-tip="Clear Drawings (X / Del)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/></svg>
          </button>
        </div>
        <div style="position:relative; flex:1; min-width:0; background:#0b101b; border:1px solid var(--border); border-radius:8px; overflow:hidden;">
          <canvas class="mc-canvas" style="width:100%; height:265px; display:block; cursor:grab;"></canvas>
        </div>
      </div>
    `;

    const canvas = cardEl.querySelector(".mc-canvas");
    const hudEl = cardEl.querySelector(".mc-hud");

    function getLayout(w, h) {
      const padL = 8, padR = 56, padT = 10, padB = 20;
      const volH = cfg.volume ? 36 : 0;
      const plotW = Math.max(40, w - padL - padR);
      const plotH = Math.max(60, h - padT - padB - volH - (cfg.volume ? 6 : 0));
      return { padL, padR, padT, padB, volH, volTop: padT + plotH + 6, plotW, plotH };
    }

    function clampView() {
      if (!candles.length) return;
      viewCount = Math.max(15, Math.min(candles.length * 1.4, viewCount));
      const maxStart = Math.max(0, candles.length - Math.min(viewCount, candles.length));
      viewStart = Math.max(-2, Math.min(maxStart + 2, viewStart));
    }

    function getBounds(visStart, visEnd, layout) {
      let minP = Infinity, maxP = -Infinity;
      for (let i = visStart; i <= visEnd; i++) {
        if (candles[i].low < minP) minP = candles[i].low;
        if (candles[i].high > maxP) maxP = candles[i].high;
      }
      if (!Number.isFinite(minP)) { minP = 0; maxP = 1; }
      const rawSpan = Math.max(maxP - minP, 0.05);
      const mid = (maxP + minP) / 2 + yPanOffset;
      const half = rawSpan * 0.56 * yScaleMult;
      const yMax = mid + half;
      const yMin = mid - half;
      const span = Math.max(yMax - yMin, 0.05);
      return { yMin, yMax, span, yOf: (p) => layout.padT + ((yMax - p) / span) * layout.plotH, pOf: (y) => yMax - ((y - layout.padT) / layout.plotH) * span };
    }

    function drawTag(ctx, x, y, text, bg) {
      ctx.save();
      ctx.font = "bold 9.5px monospace";
      const tw = ctx.measureText(text).width;
      const bw = tw + 8, bh = 14;
      ctx.fillStyle = bg;
      ctx.fillRect(x + 2, y - bh / 2, bw, bh);
      ctx.fillStyle = "#0b101b";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(text, x + 6, y);
      ctx.restore();
    }

    function drawTool(ctx, d, xOf, yOf, layout, w) {
      ctx.save();
      const x1 = xOf(d.p1.idx), y1 = yOf(d.p1.price);
      const x2 = xOf(d.p2.idx), y2 = yOf(d.p2.price);
      if (d.type === "hline") {
        ctx.strokeStyle = "#f59e0b";
        ctx.lineWidth = 1.3;
        ctx.setLineDash([5, 4]);
        ctx.beginPath();
        ctx.moveTo(layout.padL, y1);
        ctx.lineTo(w - layout.padR, y1);
        ctx.stroke();
        drawTag(ctx, w - layout.padR, y1, d.p1.price.toFixed(1), "#f59e0b");
      } else if (d.type === "trendline") {
        ctx.strokeStyle = "#38bdf8";
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();
        ctx.fillStyle = "#38bdf8";
        [[x1, y1], [x2, y2]].forEach(([px, py]) => {
          ctx.beginPath(); ctx.arc(px, py, 3, 0, Math.PI * 2); ctx.fill();
        });
      } else if (d.type === "rect") {
        const rx = Math.min(x1, x2), ry = Math.min(y1, y2);
        ctx.fillStyle = "rgba(56, 189, 248, 0.14)";
        ctx.strokeStyle = "#38bdf8";
        ctx.lineWidth = 1.2;
        ctx.fillRect(rx, ry, Math.abs(x2 - x1), Math.abs(y2 - y1));
        ctx.strokeRect(rx, ry, Math.abs(x2 - x1), Math.abs(y2 - y1));
      } else if (d.type === "measure") {
        const diff = d.p2.price - d.p1.price;
        const pct = d.p1.price > 0 ? (diff / d.p1.price) * 100 : 0;
        const i1 = Math.max(0, Math.min(candles.length - 1, Math.round(d.p1.idx)));
        const i2 = Math.max(0, Math.min(candles.length - 1, Math.round(d.p2.idx)));
        const bars = Math.abs(i2 - i1);
        const mins = bars * (activeInterval === "15m" ? 15 : 5);
        const dur = mins >= 60 ? `${Math.floor(mins / 60)}h ${mins % 60}m` : `${mins}m`;
        const c1 = candles[Math.min(i1, i2)], c2 = candles[Math.max(i1, i2)];
        const tSpan = c1 && c2 ? (c1.date === c2.date ? `${c1.hm}→${c2.hm}` : `${c1.day_label} ${c1.hm}→${c2.day_label} ${c2.hm}`) : "";
        const isUp = diff >= 0;
        const col = isUp ? "#22c55e" : "#ef4444";
        const rx = Math.min(x1, x2), ry = Math.min(y1, y2);
        const rw = Math.max(2, Math.abs(x2 - x1)), rh = Math.max(2, Math.abs(y2 - y1));
        ctx.fillStyle = isUp ? "rgba(34,197,94,0.16)" : "rgba(239,68,68,0.16)";
        ctx.strokeStyle = col;
        ctx.lineWidth = 1.2;
        ctx.fillRect(rx, ry, rw, rh);
        ctx.strokeRect(rx, ry, rw, rh);
        ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();

        ctx.textAlign = "left";
        ctx.textBaseline = "alphabetic";
        const l1 = `${diff >= 0 ? "+" : ""}₹${diff.toFixed(2)} (${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%)`;
        const l2 = `${bars} bars · ${dur}${tSpan ? " · " + tSpan : ""}`;
        ctx.font = "bold 10.5px monospace";
        const w1 = ctx.measureText(l1).width;
        ctx.font = "9.5px monospace";
        const w2 = ctx.measureText(l2).width;
        const boxW = Math.max(w1, w2) + 14, boxH = 34;
        const bx = Math.min(w - layout.padR - boxW - 4, Math.max(layout.padL + 4, rx + rw / 2 - boxW / 2));
        const by = isUp ? Math.max(layout.padT + 4, ry - boxH - 4) : Math.min(layout.padT + layout.plotH - boxH - 4, ry + rh + 4);
        ctx.fillStyle = "rgba(15,23,42,0.95)";
        ctx.beginPath(); ctx.roundRect(bx, by, boxW, boxH, 4); ctx.fill(); ctx.stroke();
        ctx.fillStyle = col; ctx.font = "bold 10.5px monospace"; ctx.fillText(l1, bx + 7, by + 13);
        ctx.fillStyle = "#e2e8f0"; ctx.font = "9.5px monospace"; ctx.fillText(l2, bx + 7, by + 27);
      } else if (d.type === "fib") {
        const fibs = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];
        const colors = ["#94a3b8", "#f59e0b", "#22c55e", "#38bdf8", "#a78bfa", "#ec4899", "#94a3b8"];
        const lx = Math.min(x1, x2), rx = Math.max(x1, x2, lx + 50);
        fibs.forEach((f, fi) => {
          const fp = d.p1.price + (d.p2.price - d.p1.price) * f;
          const fy = yOf(fp);
          ctx.strokeStyle = colors[fi];
          ctx.lineWidth = 1;
          ctx.setLineDash(f === 0 || f === 1 ? [] : [3, 3]);
          ctx.beginPath(); ctx.moveTo(lx, fy); ctx.lineTo(rx, fy); ctx.stroke();
          ctx.fillStyle = colors[fi]; ctx.font = "9px monospace";
          ctx.fillText(`${(f * 100).toFixed(1)}% (${fp.toFixed(1)})`, lx + 4, fy - 2);
        });
      }
      ctx.restore();
    }

    function draw() {
      const rect = canvas.getBoundingClientRect();
      const w = rect.width || 500, h = rect.height || 265;
      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.fillStyle = "#0b101b";
      ctx.fillRect(0, 0, w, h);

      if (!candles.length) {
        ctx.fillStyle = "#64748b";
        ctx.font = "11px sans-serif";
        ctx.fillText("No candles", 14, h / 2);
        return;
      }

      clampView();
      const layout = getLayout(w, h);
      const visStart = Math.max(0, Math.floor(viewStart));
      const visEnd = Math.min(candles.length - 1, Math.ceil(viewStart + viewCount - 1));
      const bounds = getBounds(visStart, visEnd, layout);
      const xOf = (idx) => layout.padL + ((idx - viewStart + 0.5) / viewCount) * layout.plotW;
      const yOf = bounds.yOf;

      // Grid
      ctx.strokeStyle = "rgba(148,163,184,0.08)";
      ctx.lineWidth = 1;
      for (let i = 0; i <= 4; i++) {
        const py = layout.padT + (layout.plotH * i) / 4;
        ctx.beginPath(); ctx.moveTo(layout.padL, py); ctx.lineTo(w - layout.padR, py); ctx.stroke();
        const pv = bounds.yMax - (bounds.span * i) / 4;
        ctx.fillStyle = "#64748b"; ctx.font = "9.5px monospace";
        ctx.fillText(pv.toFixed(1), w - layout.padR + 4, py + 3);
      }

      // Day separators
      for (let i = Math.max(1, visStart); i <= visEnd; i++) {
        if (candles[i].date !== candles[i - 1].date) {
          const sx = xOf(i) - (layout.plotW / viewCount) * 0.5;
          if (sx >= layout.padL && sx <= w - layout.padR) {
            ctx.save();
            ctx.strokeStyle = "rgba(148,163,184,0.22)";
            ctx.setLineDash([3, 3]);
            ctx.beginPath(); ctx.moveTo(sx, layout.padT); ctx.lineTo(sx, h - layout.padB); ctx.stroke();
            ctx.restore();
            ctx.fillStyle = "#94a3b8"; ctx.font = "9px monospace";
            ctx.fillText(candles[i].day_label || candles[i].date, sx + 3, h - 5);
          }
        }
      }

      // S/R Levels
      if (cfg.levels) {
        [[cdata.prev_high, "#a78bfa", "PDH"], [cdata.prev_low, "#f59e0b", "PDL"]].forEach(([lvl, col, tag]) => {
          if (!lvl || lvl < bounds.yMin || lvl > bounds.yMax) return;
          const py = yOf(lvl);
          ctx.save();
          ctx.strokeStyle = col;
          ctx.setLineDash([4, 3]);
          ctx.beginPath(); ctx.moveTo(layout.padL, py); ctx.lineTo(w - layout.padR, py); ctx.stroke();
          ctx.restore();
          drawTag(ctx, w - layout.padR, py, `${tag} ${Number(lvl).toFixed(1)}`, col);
        });
      }

      // Psychological Round-Number Levels
      if (!hideDrawings && psychLines.length) {
        psychLines.forEach((pl) => {
          if (pl.price < bounds.yMin || pl.price > bounds.yMax) return;
          const py = yOf(pl.price);
          const rp = Math.round(pl.price);
          const is500 = Math.abs(pl.price) >= 100 && (rp % 500 === 0) && (rp % 1000 !== 0);
          const col = is500 ? "#fbbf24" : "#e879f9";
          ctx.save();
          ctx.strokeStyle = is500 ? "rgba(251, 191, 36, 0.98)" : "rgba(232, 121, 249, 0.90)";
          ctx.lineWidth = is500 ? 2.4 : 1.6;
          ctx.setLineDash(is500 ? [] : [6, 3]);
          ctx.beginPath(); ctx.moveTo(layout.padL, py); ctx.lineTo(w - layout.padR, py); ctx.stroke();
          ctx.restore();
          drawTag(ctx, w - layout.padR, py, pl.label, col);
        });
      }

      // Time-Candle Horizontal Lines
      if (!hideDrawings && timeHLines.length) {
        timeHLines.forEach((tl) => {
          if (tl.price < bounds.yMin || tl.price > bounds.yMax) return;
          const py = yOf(tl.price);
          ctx.save();
          ctx.strokeStyle = tl.color || "#38bdf8";
          ctx.lineWidth = 1.5;
          ctx.beginPath(); ctx.moveTo(layout.padL, py); ctx.lineTo(w - layout.padR, py); ctx.stroke();
          ctx.restore();
          drawTag(ctx, w - layout.padR, py, tl.label, tl.color || "#38bdf8");
        });
      }

      // Candles / Line
      const step = layout.plotW / Math.max(viewCount, 1);
      const bodyW = Math.max(1.4, Math.min(8, step * 0.68));
      if (chartStyle === "line") {
        ctx.strokeStyle = "#38bdf8";
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        let st = false;
        for (let i = visStart; i <= visEnd; i++) {
          const cx = xOf(i), cy = yOf(candles[i].close);
          if (!st) { ctx.moveTo(cx, cy); st = true; } else ctx.lineTo(cx, cy);
        }
        ctx.stroke();
      } else {
        for (let i = visStart; i <= visEnd; i++) {
          const c = candles[i];
          const cx = xOf(i);
          if (cx < layout.padL - bodyW || cx > w - layout.padR + bodyW) continue;
          const up = c.close >= c.open;
          const col = up ? "#22c55e" : "#ef4444";
          ctx.strokeStyle = col;
          ctx.fillStyle = col;
          ctx.lineWidth = 1;
          ctx.beginPath(); ctx.moveTo(cx, yOf(c.high)); ctx.lineTo(cx, yOf(c.low)); ctx.stroke();
          const yt = yOf(Math.max(c.open, c.close)), yb = yOf(Math.min(c.open, c.close));
          const bh = Math.max(1.2, yb - yt);
          if (chartStyle === "hollow" && up) ctx.strokeRect(cx - bodyW / 2, yt, bodyW, bh);
          else ctx.fillRect(cx - bodyW / 2, yt, bodyW, bh);
        }
      }

      // Indicators
      const closes = candles.map(c => c.close);
      const drawLine = (vals, col) => {
        ctx.save(); ctx.strokeStyle = col; ctx.lineWidth = 1.2; ctx.beginPath();
        let started = false;
        for (let i = visStart; i <= visEnd; i++) {
          if (vals[i] == null) continue;
          const cx = xOf(i), cy = yOf(vals[i]);
          if (cy < layout.padT || cy > layout.padT + layout.plotH) { started = false; continue; }
          if (!started) { ctx.moveTo(cx, cy); started = true; } else ctx.lineTo(cx, cy);
        }
        ctx.stroke(); ctx.restore();
      };
      if (cfg.ema9) drawLine(calcEMA(closes, 9), "#fbbf24");
      if (cfg.ema21) drawLine(calcEMA(closes, 21), "#c084fc");
      if (cfg.vwap) drawLine(calcVWAP(candles), "#ec4899");

      // Volume
      if (cfg.volume) {
        let maxV = 1;
        for (let i = visStart; i <= visEnd; i++) if ((candles[i].volume || 0) > maxV) maxV = candles[i].volume;
        for (let i = visStart; i <= visEnd; i++) {
          const c = candles[i], cx = xOf(i), vh = ((c.volume || 0) / maxV) * layout.volH;
          ctx.fillStyle = c.close >= c.open ? "rgba(34,197,94,0.38)" : "rgba(239,68,68,0.38)";
          ctx.fillRect(cx - bodyW / 2, layout.volTop + layout.volH - vh, bodyW, vh);
        }
      }

      // Drawings
      if (!hideDrawings) {
        drawings.forEach(d => drawTool(ctx, d, xOf, yOf, layout, w));
        if (draftDrawing) drawTool(ctx, draftDrawing, xOf, yOf, layout, w);
      }

      // Crosshair + HUD + Candle Closing Time Pill
      const idx = hoverIdx >= visStart && hoverIdx <= visEnd ? hoverIdx : visEnd;
      const hc = candles[idx];
      if (hc) {
        const closeHm = getCloseHm(hc);
        if (hoverIdx >= visStart && hoverIdx <= visEnd) {
          const hx = xOf(idx);
          const hy = hoverYPrice !== null ? yOf(hoverYPrice) : yOf(hc.close);
          ctx.save();
          ctx.strokeStyle = "rgba(226,232,240,0.3)";
          ctx.setLineDash([3, 3]);
          ctx.beginPath(); ctx.moveTo(hx, layout.padT); ctx.lineTo(hx, h - layout.padB); ctx.stroke();
          if (hy >= layout.padT && hy <= layout.padT + layout.plotH) {
            ctx.beginPath(); ctx.moveTo(layout.padL, hy); ctx.lineTo(w - layout.padR, hy); ctx.stroke();
          }
          ctx.restore();
          if (hoverYPrice !== null) drawTag(ctx, w - layout.padR, hy, hoverYPrice.toFixed(1), "#475569");

          // Bottom X-axis candle time pill (Zerodha Kite convention: 09:15 .. 15:25)
          const timeLbl = `${hc.day_label || hc.date} · ${hc.hm || closeHm || ""}`.trim();
          ctx.save();
          ctx.font = "bold 9.5px monospace";
          const tw = ctx.measureText(timeLbl).width + 10;
          const tx = Math.max(layout.padL, Math.min(w - layout.padR - tw, hx - tw / 2));
          ctx.fillStyle = "#334155";
          ctx.fillRect(tx, h - layout.padB + 2, tw, 15);
          ctx.fillStyle = "#f8fafc";
          ctx.textAlign = "left";
          ctx.textBaseline = "middle";
          ctx.fillText(timeLbl, tx + 5, h - layout.padB + 9.5);
          ctx.restore();
        }
        hudEl.textContent = `${hc.day_label || hc.date} ${hc.hm || ""} · O:${hc.open.toFixed(1)} H:${hc.high.toFixed(1)} L:${hc.low.toFixed(1)} C:${hc.close.toFixed(1)}`;
      }
    }

    function setTool(t) {
      activeTool = t;
      draftDrawing = null;
      cardEl.querySelectorAll(".mc-tool-btn").forEach(b => b.classList.toggle("active-tool", b.getAttribute("data-tool") === t));
      canvas.style.cursor = t === "crosshair" ? "grab" : "crosshair";
      draw();
    }

    function resetView() {
      const v = getTwoDayView(candles);
      viewStart = v.start;
      viewCount = v.count;
      yScaleMult = 1.0;
      yPanOffset = 0.0;
      draw();
    }

    function pointerToData(e) {
      const rect = canvas.getBoundingClientRect();
      const layout = getLayout(rect.width, rect.height);
      const relX = e.clientX - rect.left, relY = e.clientY - rect.top;
      const idx = Math.max(0, Math.min(candles.length - 1, viewStart + ((relX - layout.padL) / layout.plotW) * viewCount - 0.5));
      const visStart = Math.max(0, Math.floor(viewStart)), visEnd = Math.min(candles.length - 1, Math.ceil(viewStart + viewCount - 1));
      const bounds = getBounds(visStart, visEnd, layout);
      return { relX, relY, idx, price: bounds.pOf(relY), layout, rect };
    }

    cardEl.addEventListener("mouseenter", () => { activeInstance = inst; });

    cardEl.querySelectorAll(".mc-tf-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        activeInterval = btn.getAttribute("data-tf");
        cardEl.querySelectorAll(".mc-tf-btn").forEach(b => b.classList.toggle("btn-primary", b.getAttribute("data-tf") === activeInterval));
        candles = aggregateCandles(rawCandles, activeInterval);
        resetView();
      });
    });

    cardEl.querySelector(".mc-style-sel").addEventListener("change", (e) => { chartStyle = e.target.value; draw(); });
    cardEl.querySelectorAll(".mc-ind").forEach(cb => {
      cb.addEventListener("change", () => { cfg[cb.getAttribute("data-k")] = cb.checked; draw(); });
    });
    cardEl.querySelector(".mc-zin-btn").addEventListener("click", () => {
      const c = viewStart + viewCount / 2; viewCount = Math.max(15, viewCount * 0.75); viewStart = c - viewCount / 2; draw();
    });
    cardEl.querySelector(".mc-zout-btn").addEventListener("click", () => {
      const c = viewStart + viewCount / 2; viewCount = Math.min(candles.length, viewCount * 1.33); viewStart = c - viewCount / 2; draw();
    });
    cardEl.querySelector(".mc-save-btn").addEventListener("click", (e) => saveCurrentDrawings(e.currentTarget));
    cardEl.querySelector(".mc-del-btn").addEventListener("click", (e) => removeSavedDrawings(e.currentTarget, true));
    cardEl.querySelector(".mc-auto-btn").addEventListener("click", resetView);
    cardEl.querySelector(".mc-exp-btn").addEventListener("click", () => {
      if (opts.onExpand) opts.onExpand();
    });

    cardEl.querySelectorAll(".mc-tool-btn").forEach(b => b.addEventListener("click", () => { activeInstance = inst; setTool(b.getAttribute("data-tool")); }));
    cardEl.querySelector(".mc-undo-btn").addEventListener("click", () => { drawings.pop(); draftDrawing = null; draw(); });
    cardEl.querySelector(".mc-clear-btn").addEventListener("click", () => { drawings = []; draftDrawing = null; draw(); });

    canvas.addEventListener("wheel", (e) => {
      if (!candles.length) return;
      e.preventDefault();
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) {
        const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
        const rect = canvas.getBoundingClientRect();
        const layout = getLayout(rect.width, rect.height);
        viewStart += (delta / layout.plotW) * viewCount;
        draw();
        return;
      }
      const { idx } = pointerToData(e);
      const ratio = (idx - viewStart) / viewCount;
      const nextCount = Math.max(15, Math.min(candles.length * 1.4, viewCount * (e.deltaY > 0 ? 1.15 : 0.87)));
      viewStart = idx - ratio * nextCount;
      viewCount = nextCount;
      draw();
    }, { passive: false });

    canvas.addEventListener("mousedown", (e) => {
      activeInstance = inst;
      if (!candles.length) return;
      const pt = pointerToData(e);
      if (pt.relX > pt.rect.width - pt.layout.padR) {
        dragMode = "yscale"; dragStartY = e.clientY; dragStartYScale = yScaleMult; return;
      }
      if (activeTool === "crosshair") {
        dragMode = "pan"; dragStartX = e.clientX; dragStartY = e.clientY;
        dragStartVS = viewStart; dragStartYP = yPanOffset;
        const vs = Math.max(0, Math.floor(viewStart)), ve = Math.min(candles.length - 1, Math.ceil(viewStart + viewCount - 1));
        dragStartSpan = getBounds(vs, ve, pt.layout).span;
        canvas.style.cursor = "grabbing";
        return;
      }
      if (activeTool === "hline") {
        drawings.push({ type: "hline", p1: { idx: pt.idx, price: pt.price }, p2: { idx: pt.idx, price: pt.price } });
        setTool("crosshair");
        return;
      }
      if (!draftDrawing) {
        draftDrawing = { type: activeTool, p1: { idx: pt.idx, price: pt.price }, p2: { idx: pt.idx, price: pt.price } };
        dragMode = "draw";
      } else {
        draftDrawing.p2 = { idx: pt.idx, price: pt.price };
        drawings.push(draftDrawing);
        draftDrawing = null; dragMode = null;
        setTool("crosshair");
      }
      draw();
    });

    canvas.addEventListener("mousemove", (e) => {
      if (!candles.length || dragMode) return;
      const pt = pointerToData(e);
      hoverIdx = Math.round(pt.idx);
      hoverYPrice = pt.price;
      if (draftDrawing) draftDrawing.p2 = { idx: pt.idx, price: pt.price };
      draw();
    });

    canvas.addEventListener("mouseleave", () => {
      if (!dragMode) { hoverIdx = -1; hoverYPrice = null; draw(); }
    });

    const onWinMove = (e) => {
      if (!dragMode) return;
      const pt = pointerToData(e);
      if (dragMode === "pan") {
        viewStart = dragStartVS - ((e.clientX - dragStartX) / pt.layout.plotW) * viewCount;
        yPanOffset = dragStartYP + ((e.clientY - dragStartY) / pt.layout.plotH) * dragStartSpan;
      } else if (dragMode === "yscale") {
        yScaleMult = Math.max(0.3, Math.min(4.0, dragStartYScale * (1 + (e.clientY - dragStartY) / 160)));
      } else if (dragMode === "draw" && draftDrawing) {
        draftDrawing.p2 = { idx: pt.idx, price: pt.price };
      }
      draw();
    };

    const onWinUp = (e) => {
      if (!dragMode) return;
      if (dragMode === "pan") canvas.style.cursor = activeTool === "crosshair" ? "grab" : "crosshair";
      else if (dragMode === "draw" && draftDrawing) {
        const pt = pointerToData(e);
        if (Math.abs(pt.idx - draftDrawing.p1.idx) > 0.5 || Math.abs(pt.price - draftDrawing.p1.price) > 0) {
          draftDrawing.p2 = { idx: pt.idx, price: pt.price };
          drawings.push(draftDrawing);
          draftDrawing = null;
          setTool("crosshair");
        }
      }
      dragMode = null;
      draw();
    };

    window.addEventListener("mousemove", onWinMove);
    window.addEventListener("mouseup", onWinUp);
    canvas.addEventListener("dblclick", resetView);

    const inst = {
      symbol: sym,
      setTool,
      undo: () => { drawings.pop(); draftDrawing = null; draw(); },
      clear: () => { drawings = []; draftDrawing = null; draw(); },
      save: () => saveCurrentDrawings(cardEl.querySelector(".mc-save-btn")),
      removeSaved: () => removeSavedDrawings(cardEl.querySelector(".mc-del-btn"), true),
      resetView,
      setIndicator: (k, val) => {
        cfg[k] = !!val;
        const cb = cardEl.querySelector(`.mc-ind[data-k="${k}"]`);
        if (cb) cb.checked = !!val;
        draw();
      },
      setInterval: (tf) => {
        activeInterval = tf;
        cardEl.querySelectorAll(".mc-tf-btn").forEach(b => b.classList.toggle("btn-primary", b.getAttribute("data-tf") === activeInterval));
        candles = aggregateCandles(rawCandles, activeInterval);
        resetView();
      },
      setStyle: (st) => {
        chartStyle = st;
        const sel = cardEl.querySelector(".mc-style-sel");
        if (sel) sel.value = st;
        draw();
      },
      setTimeHLine: (targetCloseHm, field = "close", targetDate = "") => {
        const src = rawCandles.length ? rawCandles : candles;
        if (!src.length) return;
        let normHm = String(targetCloseHm || "").trim();
        const mHm = normHm.match(/^(\d{1,2}):(\d{1,2})$/);
        if (mHm) {
          normHm = `${mHm[1].padStart(2, "0")}:${mHm[2].padStart(2, "0")}`;
        }
        const useDate = targetDate || src[src.length - 1].date;
        const dayCandles = src.filter(c => c.date === useDate);
        const pool = dayCandles.length ? dayCandles : src;
        const getRawCloseHm = (c) => {
          if (!c) return "";
          if (c.close_hm) return c.close_hm;
          if (!c.hm || !c.hm.includes(":")) return "";
          const [hh, mm] = c.hm.split(":").map(Number);
          const tot = hh * 60 + mm + 5;
          return `${String(Math.floor(tot / 60)).padStart(2, "0")}:${String(tot % 60).padStart(2, "0")}`;
        };
        // Match candle timestamp (hm) first so 09:25 = 3rd NSE 5m candle (09:15, 09:20, 09:25)
        let match = pool.find(c => c.hm === normHm);
        if (!match) match = pool.find(c => getRawCloseHm(c) === normHm);
        if (!match && candles !== src) {
          const cDay = candles.filter(c => c.date === useDate);
          const cPool = cDay.length ? cDay : candles;
          match = cPool.find(c => c.hm === normHm) || cPool.find(c => getCloseHm(c) === normHm);
        }
        if (!match) return;
        const px = Number(match[field] ?? match.close);
        if (!Number.isFinite(px)) return;
        const fTag = field[0].toUpperCase();
        const label = `${normHm} ${fTag}:${px >= 100 ? px.toFixed(1) : px.toFixed(2)}`;
        if (!timeHLines.some(t => t.label === label)) {
          timeHLines.push({ price: px, label, color: "#38bdf8" });
        }
        draw();
      },
      clearTimeHLines: () => {
        timeHLines = [];
        draw();
      },
      setDrawingsHidden: (hidden) => {
        hideDrawings = !!hidden;
        draw();
      },
      setPsychLevels: (enabled, customStep = null) => {
        if (!enabled) {
          psychLines = [];
          draw();
          return;
        }
        if (!candles.length) return;
        const vs = Math.max(0, Math.floor(viewStart));
        const ve = Math.min(candles.length - 1, Math.ceil(viewStart + viewCount - 1));
        let lo = Infinity, hi = -Infinity;
        for (let i = vs; i <= ve; i++) {
          if (candles[i].low < lo) lo = candles[i].low;
          if (candles[i].high > hi) hi = candles[i].high;
        }
        const mid = (lo + hi) / 2;
        const step = customStep || getPsychStep(mid);
        const startLvl = Math.floor((lo - step) / step) * step;
        const endLvl = Math.ceil((hi + step) / step) * step;
        const out = [];
        const maxLines = 18;
        for (let lvl = startLvl; lvl <= endLvl + step * 0.001 && out.length < maxLines; lvl += step) {
          const rLvl = Number(lvl.toFixed(4));
          const isMajor = step >= 100 ? (Math.round(rLvl) % (step * 2) === 0 || Math.round(rLvl) % 1000 === 0) : (Math.round(rLvl * 100) % Math.round(step * 400) === 0);
          out.push({
            price: rLvl,
            major: isMajor,
            label: step < 1 ? rLvl.toFixed(2) : String(Math.round(rLvl)),
          });
        }
        psychLines = out;
        draw();
      },
      updateData: (newCdata, newRow = null) => {
        if (!newCdata || !newCdata.candles || !newCdata.candles.length) return;
        const wasAtRightEdge = viewStart + viewCount >= candles.length - 2;
        const prevLen = candles.length;
        rawCandles = newCdata.candles;
        if (newCdata.prev_high) cdata.prev_high = newCdata.prev_high;
        if (newCdata.prev_low) cdata.prev_low = newCdata.prev_low;
        candles = aggregateCandles(rawCandles, activeInterval);
        if (wasAtRightEdge && candles.length >= prevLen) {
          viewStart += (candles.length - prevLen);
        }
        if (newRow) {
          const badge = cardEl.querySelector(".mc-chg-badge");
          const pLbl = cardEl.querySelector(".mc-price-lbl");
          if (badge) {
            badge.className = `badge mc-chg-badge ${newRow.change_pct >= 0 ? "buy" : "sell"}`;
            badge.textContent = opts.fmtPct ? opts.fmtPct(newRow.change_pct) : `${newRow.change_pct}%`;
          }
          if (pLbl) {
            pLbl.textContent = opts.fmtPrice ? opts.fmtPrice(newRow.price) : newRow.price;
          }
        }
        draw();
      },
      cancelDraft: () => { if (draftDrawing) { draftDrawing = null; draw(); return true; } if (activeTool !== "crosshair") { setTool("crosshair"); return true; } return false; },
    };

    allInstances.push(inst);
    draw();
    return inst;
  }

  window.clearMultiChartInstances = () => { allInstances = []; activeInstance = null; };
  window.multiChartUniversal = {
    getInstance: (sym) => allInstances.find(i => i.symbol === sym),
    setIndicator: (k, val) => allInstances.forEach(i => i.setIndicator(k, val)),
    setInterval: (tf) => allInstances.forEach(i => i.setInterval(tf)),
    setStyle: (st) => allInstances.forEach(i => i.setStyle(st)),
    resetAll: () => allInstances.forEach(i => i.resetView()),
    saveAll: () => allInstances.forEach(i => i.save()),
    removeAll: () => allInstances.forEach(i => i.removeSaved()),
    setTimeHLineAll: (hm, field, targetDate) => allInstances.forEach(i => i.setTimeHLine(hm, field, targetDate)),
    clearTimeHLineAll: () => allInstances.forEach(i => i.clearTimeHLines()),
    setDrawingsHiddenAll: (hidden) => allInstances.forEach(i => i.setDrawingsHidden(hidden)),
    setPsychLevelsAll: (enabled, step) => allInstances.forEach(i => i.setPsychLevels(enabled, step)),
  };

  // Global keyboard shortcuts for whichever multi-chart card is active (when modal is closed)
  document.addEventListener("keydown", (e) => {
    const modal = document.getElementById("chartModal");
    if (modal && modal.style.display !== "none") return;
    if (!activeInstance) return;
    const tag = (e.target && e.target.tagName) ? e.target.tagName.toUpperCase() : "";
    if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;

    const k = e.key.toLowerCase();
    if ((e.ctrlKey || e.metaKey) && k === "z") { e.preventDefault(); activeInstance.undo(); return; }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const map = { c: "crosshair", "1": "crosshair", m: "measure", "2": "measure", t: "trendline", "3": "trendline", h: "hline", "4": "hline", r: "rect", "5": "rect", f: "fib", "6": "fib" };
    if (map[k]) { e.preventDefault(); activeInstance.setTool(map[k]); }
    else if (k === "z") { e.preventDefault(); activeInstance.undo(); }
    else if (k === "x" || e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); activeInstance.clear(); }
    else if (e.key === "Escape") { activeInstance.cancelDraft(); }
  });

  window.mountInteractiveChart = mountInteractiveChart;
})();
