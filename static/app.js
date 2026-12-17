function fmtPrice(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
  return "₹" + Number(val).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function fmtPct(val, showPlus = true) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
  const num = Number(val);
  const sign = showPlus && num > 0 ? "+" : "";
  return `${sign}${num.toFixed(2)}%`;
}

function signalBadge(signal) {
  if (signal === "BUY") {
    return `<span class="badge badge-buy">▲ BUY</span>`;
  }
  return `<span class="badge badge-sell">▼ SELL</span>`;
}

function outcomeBadge(outcome) {
  switch (outcome) {
    case "TARGET_ACHIEVED":
      return `<span class="badge badge-target">✓ TARGET ACHIEVED</span>`;
    case "FAILED":
      return `<span class="badge badge-fail">✕ FAILED (SL HIT)</span>`;
    case "EOD_PROFIT":
      return `<span class="badge badge-eod-win">● EOD PROFIT</span>`;
    case "EOD_LOSS":
      return `<span class="badge badge-eod-loss">● EOD LOSS</span>`;
    case "OPEN":
      return `<span class="badge" style="background:var(--amber-bg); color:var(--amber);">◷ OPEN / TRACKING</span>`;
    default:
      return `<span class="badge">${outcome}</span>`;
  }
}

function downloadCSV(filename, headers, rows) {
  const escape = (v) => {
    const s = String(v ?? "");
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const lines = [headers.map(escape).join(",")];
  for (const row of rows) {
    lines.push(row.map(escape).join(","));
  }
  const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}
