const state = {
  currentCoinId: "bitcoin",
  currentCoinQuery: "bitcoin",
  snapshot: null,
  chartDays: 90,
  showOverlays: true,
  activeJobId: null,
  pollTimer: null,
  jobOutputs: {},
  latestReportMarkdown: "",
  latestReportCoinId: null,
  jobCoinId: null,
  activeTab: "report",
};

const $ = (id) => document.getElementById(id);

function fmtUsd(val) {
  if (val === null || val === undefined || Number.isNaN(val)) return "n/a";
  const n = Number(val);
  if (Math.abs(n) >= 1e9) return "$" + (n / 1e9).toFixed(2) + "B";
  if (Math.abs(n) >= 1) return "$" + n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return "$" + n.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
}

function fmtExactUsd(val) {
  if (val === null || val === undefined || Number.isNaN(val)) return "n/a";
  const n = Number(val);
  if (Math.abs(n) >= 1) return "$" + n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return "$" + n.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
}

function fmtPct(val) {
  if (val === null || val === undefined || Number.isNaN(val)) return "n/a";
  const n = Number(val);
  return (n >= 0 ? "+" : "") + n.toFixed(2) + "%";
}

function fmtNum(val) {
  if (val === null || val === undefined || Number.isNaN(val)) return "n/a";
  return Number(val).toLocaleString(undefined, { maximumFractionDigits: 0 });
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showError(msg) {
  const el = $("error-banner");
  if (!msg) {
    el.hidden = true;
    el.textContent = "";
    return;
  }
  el.textContent = msg;
  el.hidden = false;
}

async function apiGet(url) {
  const res = await fetch(url);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

function renderInlineMarkdown(escaped) {
  let html = escaped;
  html = html.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
  html = html.replace(/\*\*([^*]+)\*\*/g, (_, inner) => {
    const u = inner.trim().toUpperCase();
    if (u === "INCREASE" || u === "BUY" || u === "BULLISH") {
      return `<strong class="sig-badge sig-buy">${inner}</strong>`;
    }
    if (u === "DECREASE" || u === "SELL" || u === "BEARISH") {
      return `<strong class="sig-badge sig-sell">${inner}</strong>`;
    }
    if (u === "WAIT" || u === "HOLD" || u === "WAIT / HOLD" || u === "NEUTRAL") {
      return `<strong class="sig-badge sig-wait">${inner}</strong>`;
    }
    return `<strong>${inner}</strong>`;
  });
  html = html.replace(/(^|[^*])\*([^*]+)\*/g, "$1<em>$2</em>");
  return html;
}

function highlightSignalCell(cellHtml) {
  const plain = cellHtml.replace(/<[^>]+>/g, "").trim().toUpperCase();
  if (plain === "INCREASE" || plain === "BUY") return `<span class="sig-badge sig-buy">${cellHtml}</span>`;
  if (plain === "DECREASE" || plain === "SELL") return `<span class="sig-badge sig-sell">${cellHtml}</span>`;
  if (plain === "WAIT" || plain === "HOLD" || plain === "WAIT / HOLD") return `<span class="sig-badge sig-wait">${cellHtml}</span>`;
  return cellHtml;
}

function renderMarkdown(md) {
  if (!md || !md.trim()) {
    return '<p class="muted">No output available for this section yet.</p>';
  }
  const lines = escapeHtml(md).replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    if (/^---+$/.test(trimmed)) {
      out.push("<hr />");
      i++;
      continue;
    }

    const heading = trimmed.match(/^(#{1,3})\s+(.*)$/);
    if (heading) {
      const lvl = heading[1].length;
      out.push(`<h${lvl}>${renderInlineMarkdown(heading[2])}</h${lvl}>`);
      i++;
      continue;
    }

    if (trimmed.includes("|") && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(lines[i + 1])) {
      const parseRow = (rowStr) =>
        rowStr
          .trim()
          .replace(/^\|/, "")
          .replace(/\|$/, "")
          .split("|")
          .map((c) => c.trim());

      const headers = parseRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim().includes("|")) {
        rows.push(parseRow(lines[i]));
        i++;
      }
      let tableHtml = "<table><thead><tr>" + headers.map((h) => `<th>${renderInlineMarkdown(h)}</th>`).join("") + "</tr></thead><tbody>";
      for (const row of rows) {
        tableHtml += "<tr>" + headers.map((_, idx) => `<td>${highlightSignalCell(renderInlineMarkdown(row[idx] || ""))}</td>`).join("") + "</tr>";
      }
      tableHtml += "</tbody></table>";
      out.push(tableHtml);
      continue;
    }

    if (/^[-*]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(`<li>${renderInlineMarkdown(lines[i].trim().replace(/^[-*]\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    if (/^\d+\.\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${renderInlineMarkdown(lines[i].trim().replace(/^\d+\.\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    const para = [trimmed];
    i++;
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^(#{1,3}\s+|[-*]\s+|\d+\.\s+|---+$)/.test(lines[i].trim()) &&
      !(lines[i].includes("|") && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|/.test(lines[i + 1]))
    ) {
      para.push(lines[i].trim());
      i++;
    }
    out.push(`<p>${renderInlineMarkdown(para.join(" "))}</p>`);
  }

  return out.join("\n");
}

function renderSnapshot(data) {
  state.snapshot = data;
  const c = data.coin;
  state.currentCoinId = c.id || state.currentCoinId;
  state.currentCoinQuery = c.id || state.currentCoinQuery;
  $("coin-input").value = c.id || state.currentCoinQuery;
  renderActiveTab();

  if (c.image) {
    $("coin-image").src = c.image;
    $("coin-image").alt = c.name;
    $("coin-image").hidden = false;
  } else {
    $("coin-image").hidden = true;
  }

  $("coin-name").textContent = c.name || c.id;
  $("coin-symbol").textContent = c.symbol || "";
  $("coin-rank").textContent = c.rank ? `#${c.rank}` : "#n/a";
  $("coin-desc").textContent = c.description || "Live CoinGecko market metrics.";
  $("coin-price").textContent = fmtExactUsd(c.price);

  const changes = [
    ["24h", c.change_24h],
    ["7d", c.change_7d],
    ["30d", c.change_30d],
    ["1y", c.change_1y],
  ];
  $("change-pills").innerHTML = changes
    .map(([label, v]) => {
      const cls = v === null || v === undefined ? "" : v >= 0 ? "up" : "down";
      return `<span class="chg-pill ${cls}">${label}: ${fmtPct(v)}</span>`;
    })
    .join("");

  $("m-mcap").textContent = fmtUsd(c.market_cap);
  $("m-vol").textContent = fmtUsd(c.volume_24h);
  $("m-hl").textContent = `${fmtExactUsd(c.high_24h)} / ${fmtExactUsd(c.low_24h)}`;
  $("m-ath").textContent = `${fmtExactUsd(c.ath)} (${fmtPct(c.ath_change_pct)})`;
  $("m-circ").textContent = fmtNum(c.circulating_supply);
  $("m-max").textContent = c.max_supply ? fmtNum(c.max_supply) : "Unlimited";

  document.querySelectorAll("#preset-pills .chip, .top-row").forEach((el) => {
    el.classList.toggle("active", el.dataset.coin === c.id);
  });

  renderChart();
  renderTechnicals(data.technicals || {}, c.price);
  renderTradeZones(data.trade_zones || {});
}

function renderTechnicals(t, currentPrice) {
  const regime = t.regime || "—";
  const regimeEl = $("regime-badge");
  regimeEl.textContent = regime;
  const rLower = regime.toLowerCase();
  regimeEl.className = "pill " + (
    rLower.includes("bullish") || rLower.includes("oversold")
      ? "pill-ok"
      : rLower.includes("bearish") || rLower.includes("overbought")
        ? "pill-warn"
        : "pill-subtle"
  );

  const rsi = t.rsi14;
  let rsiText = "n/a";
  let rsiCls = "neutral";
  if (rsi !== null && rsi !== undefined) {
    const stateLbl = rsi >= 70 ? "Overbought" : rsi <= 30 ? "Oversold" : "Neutral";
    rsiCls = rsi >= 70 ? "down" : rsi <= 30 ? "up" : "neutral";
    rsiText = `${rsi.toFixed(1)} (${stateLbl})`;
    $("rsi-marker").style.left = `${Math.max(0, Math.min(100, rsi))}%`;
  }
  $("rsi-val").textContent = rsiText;
  $("rsi-val").className = rsiCls;

  const smaLine = (val) => {
    if (val === null || val === undefined) return "n/a";
    const diff = currentPrice && val > 0 ? ((currentPrice - val) / val) * 100 : null;
    const pos = currentPrice >= val ? "above" : "below";
    const cls = currentPrice >= val ? "up" : "down";
    return `<span class="${cls}">${fmtExactUsd(val)} (${pos}, ${fmtPct(diff)})</span>`;
  };

  let macdHtml = "n/a";
  if (t.macd_line !== null && t.macd_line !== undefined) {
    const biasVal = t.macd_hist !== null && t.macd_hist !== undefined ? t.macd_hist : t.macd_line;
    const cls = biasVal >= 0 ? "up" : "down";
    const bias = biasVal >= 0 ? "Bullish" : "Bearish";
    macdHtml = `<span class="${cls}">${t.macd_line.toFixed(2)} | Sig ${t.macd_signal !== null ? t.macd_signal.toFixed(2) : "n/a"} (${bias})</span>`;
  }

  const momHtml = [
    ["5d", t.ret_5d],
    ["10d", t.ret_10d],
    ["30d", t.ret_30d],
    ["90d", t.ret_90d],
  ]
    .map(([lbl, v]) => {
      const cls = v === null || v === undefined ? "muted" : v >= 0 ? "up" : "down";
      return `<span class="${cls}">${lbl}: ${fmtPct(v)}</span>`;
    })
    .join(" · ");

  const cones = t.volatility_cones || {};
  const conesText = cones.days_5_pct !== null && cones.days_5_pct !== undefined
    ? `5d ±${cones.days_5_pct.toFixed(1)}% · 10d ±${cones.days_10_pct.toFixed(1)}% · 30d ±${cones.days_30_pct.toFixed(1)}%`
    : "n/a";

  const zScoreText = t.bollinger_zscore !== null && t.bollinger_zscore !== undefined
    ? `${t.bollinger_zscore >= 0 ? "+" : ""}${t.bollinger_zscore.toFixed(2)}σ`
    : "n/a";

  const rows = [
    ["SMA-7 / SMA-14", `${smaLine(t.sma7)} / ${smaLine(t.sma14)}`],
    ["SMA-30 / SMA-50", `${smaLine(t.sma30)} / ${smaLine(t.sma50)}`],
    ["EMA-12 / EMA-26", `${fmtExactUsd(t.ema12)} / ${fmtExactUsd(t.ema26)}`],
    ["MACD (12,26,9)", macdHtml],
    ["Bollinger Z-Score", zScoreText],
    ["Momentum", momHtml],
    ["90d Max Drawdown", t.max_drawdown_pct !== null && t.max_drawdown_pct !== undefined ? `<span class="down">${fmtPct(t.max_drawdown_pct)}</span>` : "n/a"],
    ["30d Log Volatility", t.vol_daily !== null && t.vol_daily !== undefined ? `${t.vol_daily.toFixed(2)}% daily (~${t.vol_ann.toFixed(1)}% ann.)` : "n/a"],
    ["1σ Expected Cones", conesText],
    ["Volume Trend (7d vs 30d)", t.vol_trend_pct !== null && t.vol_trend_pct !== undefined ? `${fmtUsd(t.vol7)} vs ${fmtUsd(t.vol30)} (${fmtPct(t.vol_trend_pct)})` : "n/a"],
  ];

  $("tech-list").innerHTML = rows
    .map(([k, v]) => `<div class="kv-row"><span class="kv-key">${k}</span><span class="kv-val">${v}</span></div>`)
    .join("");
}

function renderTradeZones(z) {
  if (!z || z.low30 === undefined) {
    $("zones-list").innerHTML = '<p class="muted small">Unavailable</p>';
    return;
  }
  const pos = Math.max(0, Math.min(100, z.range_pos_pct ?? 50));
  $("range-pos-val").textContent = `${pos.toFixed(1)}%`;
  $("range-fill").style.width = `${pos}%`;
  $("range-marker").style.left = `${pos}%`;
  $("range-low-lbl").textContent = `30-close Min: ${fmtExactUsd(z.low30)}`;
  $("range-high-lbl").textContent = `30-close Max: ${fmtExactUsd(z.high30)}`;

  const bbText = z.bb_mid !== null && z.bb_mid !== undefined
    ? `${fmtExactUsd(z.bb_lower)} / ${fmtExactUsd(z.bb_mid)} / ${fmtExactUsd(z.bb_upper)}`
    : "n/a";

  const rows = [
    ["7-close Min / Max", `${fmtExactUsd(z.low7)} / ${fmtExactUsd(z.high7)}`],
    ["20d Bollinger (L/M/U)", bbText],
    ["Rolling Pivot-Style Level (P)", fmtExactUsd(z.pivot)],
    ["Support Zones (S1 / S2)", `<span class="up">${fmtExactUsd(z.s1)} / ${fmtExactUsd(z.s2)}</span>`],
    ["Resistance Zones (R1 / R2)", `<span class="down">${fmtExactUsd(z.r1)} / ${fmtExactUsd(z.r2)}</span>`],
    ["Pivot R1/S1 Risk-Reward", z.risk_reward_r1_vs_s1 !== null && z.risk_reward_r1_vs_s1 !== undefined ? `${z.risk_reward_r1_vs_s1.toFixed(2)}x` : "n/a"],
    ["14d Avg Daily Move", z.adr14 !== null && z.adr14 !== undefined ? `${z.adr14.toFixed(2)}%` : "n/a"],
    ["Stop-Loss Buffer (1.5x ADR14)", z.stop_buf_pct !== null && z.stop_buf_pct !== undefined ? `-${z.stop_buf_pct.toFixed(2)}% (${fmtExactUsd(z.stop_low30)} below 30d low)` : "n/a"],
  ];

  $("zones-list").innerHTML = rows
    .map(([k, v]) => `<div class="kv-row"><span class="kv-key">${k}</span><span class="kv-val">${v}</span></div>`)
    .join("");
}

function renderChart() {
  const svg = $("price-chart");
  const snap = state.snapshot;
  if (!snap || !snap.chart || snap.chart.length < 2) {
    svg.innerHTML = "";
    return;
  }

  const pts = snap.chart.slice(-state.chartDays);
  $("chart-subtitle").textContent = `${pts.length} daily closes (${pts[0].date} → ${pts[pts.length - 1].date})`;

  const W = 800;
  const H = 260;
  const padL = 68;
  const padR = 16;
  const padT = 16;
  const padB = 28;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const t = snap.technicals || {};
  const z = snap.trade_zones || {};
  const prices = pts.map((p) => p.price);

  const extraVals = [];
  if (state.showOverlays) {
    if (t.sma30) extraVals.push(t.sma30);
    if (z.bb_upper) extraVals.push(z.bb_upper);
    if (z.bb_lower) extraVals.push(z.bb_lower);
  }

  let minP = Math.min(...prices, ...extraVals);
  let maxP = Math.max(...prices, ...extraVals);
  if (minP === maxP) {
    minP *= 0.98;
    maxP *= 1.02;
  }
  const margin = (maxP - minP) * 0.08;
  minP = Math.max(0, minP - margin);
  maxP += margin;

  const xOf = (idx) => padL + (idx / (pts.length - 1)) * plotW;
  const yOf = (val) => padT + ((maxP - val) / (maxP - minP)) * plotH;

  const isUp = prices[prices.length - 1] >= prices[0];
  const strokeColor = isUp ? "#10b981" : "#f43f5e";
  const gradId = "priceGrad";

  const pathD = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yOf(p.price).toFixed(1)}`).join(" ");
  const areaD = `${pathD} L${xOf(pts.length - 1).toFixed(1)},${(padT + plotH).toFixed(1)} L${xOf(0).toFixed(1)},${(padT + plotH).toFixed(1)} Z`;

  const gridParts = [];
  for (let g = 0; g <= 4; g++) {
    const frac = g / 4;
    const y = padT + frac * plotH;
    const v = maxP - frac * (maxP - minP);
    gridParts.push(`<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="rgba(139,155,180,0.14)" />`);
    gridParts.push(`<text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#8b9bb4" font-size="11">${escapeHtml(fmtExactUsd(v))}</text>`);
  }

  const xIndices = [0, Math.floor(pts.length / 2), pts.length - 1];
  for (const idx of xIndices) {
    const anchor = idx === 0 ? "start" : idx === pts.length - 1 ? "end" : "middle";
    gridParts.push(`<text x="${xOf(idx).toFixed(1)}" y="${H - 6}" text-anchor="${anchor}" fill="#8b9bb4" font-size="11">${pts[idx].date}</text>`);
  }

  const refParts = [];
  if (state.showOverlays) {
    const addRef = (val, label, color) => {
      if (val === null || val === undefined) return;
      const y = yOf(val);
      if (y < padT || y > padT + plotH) return;
      refParts.push(`<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="${color}" stroke-dasharray="4 4" stroke-width="1.2" opacity="0.8" />`);
      refParts.push(`<text x="${W - padR - 4}" y="${(y - 4).toFixed(1)}" text-anchor="end" fill="${color}" font-size="10" font-weight="600">${label}</text>`);
    };
    addRef(z.bb_upper, `BB Upper ${fmtExactUsd(z.bb_upper)}`, "#f43f5e");
    addRef(t.sma30, `SMA-30 ${fmtExactUsd(t.sma30)}`, "#38bdf8");
    addRef(z.bb_lower, `BB Lower ${fmtExactUsd(z.bb_lower)}`, "#10b981");
  }

  svg.innerHTML = `
    <defs>
      <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="${strokeColor}" stop-opacity="0.32" />
        <stop offset="100%" stop-color="${strokeColor}" stop-opacity="0.01" />
      </linearGradient>
    </defs>
    ${gridParts.join("")}
    ${refParts.join("")}
    <path d="${areaD}" fill="url(#${gradId})" />
    <path d="${pathD}" fill="none" stroke="${strokeColor}" stroke-width="2.2" stroke-linejoin="round" />
    <line id="hover-line" x1="0" y1="${padT}" x2="0" y2="${padT + plotH}" stroke="#94a3b8" stroke-dasharray="3 3" visibility="hidden" />
    <circle id="hover-dot" cx="0" cy="0" r="4.5" fill="${strokeColor}" stroke="#fff" stroke-width="1.5" visibility="hidden" />
  `;

  svg.onmousemove = (ev) => {
    const rect = svg.getBoundingClientRect();
    const relX = ((ev.clientX - rect.left) / rect.width) * W;
    const clamped = Math.max(padL, Math.min(W - padR, relX));
    const idx = Math.round(((clamped - padL) / plotW) * (pts.length - 1));
    const pt = pts[idx];
    const cx = xOf(idx);
    const cy = yOf(pt.price);

    const hl = svg.querySelector("#hover-line");
    const hd = svg.querySelector("#hover-dot");
    if (hl && hd) {
      hl.setAttribute("x1", cx.toFixed(1));
      hl.setAttribute("x2", cx.toFixed(1));
      hl.setAttribute("visibility", "visible");
      hd.setAttribute("cx", cx.toFixed(1));
      hd.setAttribute("cy", cy.toFixed(1));
      hd.setAttribute("visibility", "visible");
    }

    const tip = $("chart-tooltip");
    tip.innerHTML = `<strong>${pt.date}</strong><br/>${fmtExactUsd(pt.price)}`;
    tip.hidden = false;
    const tipX = Math.min(rect.width - 130, Math.max(8, (cx / W) * rect.width + 10));
    const tipY = Math.max(8, (cy / H) * rect.height - 44);
    tip.style.left = `${tipX}px`;
    tip.style.top = `${tipY}px`;
  };

  svg.onmouseleave = () => {
    const hl = svg.querySelector("#hover-line");
    const hd = svg.querySelector("#hover-dot");
    if (hl) hl.setAttribute("visibility", "hidden");
    if (hd) hd.setAttribute("visibility", "hidden");
    $("chart-tooltip").hidden = true;
  };
}

async function loadTopCoins() {
  try {
    const data = await apiGet("/api/top?limit=10");
    $("top-tbody").innerHTML = data.coins
      .map((c) => {
        const cls24 = c.change_24h >= 0 ? "up" : "down";
        const cls7 = c.change_7d >= 0 ? "up" : "down";
        const active = c.id === state.currentCoinId ? "active" : "";
        return `
          <tr class="top-row ${active}" data-coin="${escapeHtml(c.id)}">
            <td class="muted">${c.rank ?? ""}</td>
            <td>
              <div class="top-coin">
                ${c.image ? `<img src="${escapeHtml(c.image)}" alt="" />` : ""}
                <div>
                  <div><strong>${escapeHtml(c.symbol)}</strong></div>
                  <div class="muted small">${escapeHtml(c.name)}</div>
                </div>
              </div>
            </td>
            <td class="num">${fmtExactUsd(c.price)}</td>
            <td class="num ${cls24}">${fmtPct(c.change_24h)}</td>
            <td class="num ${cls7}">${fmtPct(c.change_7d)}</td>
          </tr>`;
      })
      .join("");

    document.querySelectorAll(".top-row").forEach((row) => {
      row.addEventListener("click", () => selectCoin(row.dataset.coin));
    });
  } catch (err) {
    $("top-tbody").innerHTML = `<tr><td colspan="5" class="muted">${escapeHtml(err.message)}</td></tr>`;
  }
}

async function loadTrending() {
  try {
    const data = await apiGet("/api/trending");
    $("trending-pills").innerHTML = data.coins
      .slice(0, 6)
      .map((c) => {
        const cls = c.change_24h === null || c.change_24h === undefined ? "muted" : c.change_24h >= 0 ? "up" : "down";
        const pct = c.change_24h !== null && c.change_24h !== undefined ? `<span class="${cls}">${fmtPct(c.change_24h)}</span>` : "";
        return `<button type="button" class="chip" data-coin="${escapeHtml(c.id)}">${escapeHtml(c.symbol)} ${pct}</button>`;
      })
      .join("");

    $("trending-pills").querySelectorAll(".chip").forEach((btn) => {
      btn.addEventListener("click", () => selectCoin(btn.dataset.coin));
    });
  } catch {
    $("trending-pills").innerHTML = '<span class="muted small">Unavailable</span>';
  }
}

let searchDebounce = null;
function setupSearchAutocomplete() {
  const input = $("coin-input");
  const box = $("autocomplete");

  input.addEventListener("input", () => {
    clearTimeout(searchDebounce);
    const q = input.value.trim();
    if (q.length < 2) {
      box.hidden = true;
      return;
    }
    searchDebounce = setTimeout(async () => {
      try {
        const data = await apiGet(`/api/search?q=${encodeURIComponent(q)}`);
        if (!data.coins.length) {
          box.hidden = true;
          return;
        }
        box.innerHTML = data.coins
          .map(
            (c) => `
            <div class="ac-item" data-coin="${escapeHtml(c.id)}" role="option">
              <div class="ac-left">
                ${c.thumb ? `<img src="${escapeHtml(c.thumb)}" alt="" />` : ""}
                <span><strong>${escapeHtml(c.name)}</strong> (${escapeHtml(c.symbol)})</span>
              </div>
              <span class="muted small">${c.rank ? `#${c.rank}` : ""}</span>
            </div>`
          )
          .join("");
        box.hidden = false;
        box.querySelectorAll(".ac-item").forEach((item) => {
          item.addEventListener("click", () => {
            box.hidden = true;
            selectCoin(item.dataset.coin);
          });
        });
      } catch {
        box.hidden = true;
      }
    }, 280);
  });

  document.addEventListener("click", (ev) => {
    if (!ev.target.closest(".search-input-wrap")) {
      box.hidden = true;
    }
  });
}

function activeOutputMarkdown() {
  const tab = state.activeTab;
  if (state.jobCoinId === state.currentCoinId && state.jobOutputs[tab]) return state.jobOutputs[tab];
  if (tab === "report" && state.latestReportCoinId === state.currentCoinId) return state.latestReportMarkdown;
  return "";
}

function renderActiveTab() {
  $("markdown-output").innerHTML = renderMarkdown(activeOutputMarkdown());
}

function updateStepper(stages) {
  (stages || []).forEach((st) => {
    const el = document.querySelector(`.step[data-stage="${st.key}"]`);
    if (!el) return;
    el.classList.remove("pending", "running", "done", "failed");
    el.classList.add(st.status);
  });
}

function applyJobState(job) {
  updateStepper(job.stages);
  state.jobOutputs = job.outputs || {};
  try {
    state.jobCoinId = state.jobOutputs._market_snapshot
      ? JSON.parse(state.jobOutputs._market_snapshot).snapshot.coin.id
      : job.coin.toLowerCase();
  } catch {
    state.jobCoinId = job.coin.toLowerCase();
  }
  $("crew-timer").hidden = false;
  $("crew-timer").textContent = `${Number(job.elapsed_s || 0).toFixed(1)}s`;

  const analyzeBtn = $("analyze-btn");
  if (job.status === "queued") {
    analyzeBtn.disabled = true;
    analyzeBtn.classList.add("running");
    $("crew-status-text").textContent = `Queued analysis for "${job.coin}"; waiting for a worker…`;
    renderActiveTab();
  } else if (job.status === "running") {
    analyzeBtn.disabled = true;
    analyzeBtn.classList.add("running");
    const activeStage = (job.stages || []).find((s) => s.status === "running");
    $("crew-status-text").textContent = `Running 5-agent crew for "${job.coin}" — current stage: ${activeStage ? activeStage.label : "working"}…`;
    if (!state.jobOutputs[state.activeTab]) {
      const doneStages = (job.stages || []).filter((s) => s.status === "done");
      if (doneStages.length) {
        const latestKey = doneStages[doneStages.length - 1].key;
        setActiveTab(latestKey);
      }
    } else {
      renderActiveTab();
    }
  } else if (job.status === "completed") {
    stopPolling();
    analyzeBtn.disabled = false;
    analyzeBtn.classList.remove("running");
    $("crew-status-text").textContent = `Completed 5-agent analysis for "${job.coin}" in ${Number(job.elapsed_s || 0).toFixed(1)}s.`;
    if (state.jobOutputs.report) {
      state.latestReportMarkdown = state.jobOutputs.report;
      state.latestReportCoinId = state.jobCoinId;
    }
    setActiveTab("report");
  } else if (job.status === "failed") {
    stopPolling();
    analyzeBtn.disabled = false;
    analyzeBtn.classList.remove("running");
    $("crew-status-text").textContent = `Analysis failed for "${job.coin}".`;
    showError(job.error || "Crew execution failed.");
  }
}

function stopPolling() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

function startPolling(jobId) {
  stopPolling();
  state.activeJobId = jobId;
  state.pollTimer = setInterval(async () => {
    try {
      const job = await apiGet(`/api/jobs/${jobId}`);
      applyJobState(job);
    } catch (err) {
      stopPolling();
      $("analyze-btn").disabled = false;
      $("analyze-btn").classList.remove("running");
      showError(err.message);
    }
  }, 2000);
}

async function runCrewAnalysis() {
  showError("");
  const coin = $("coin-input").value.trim() || state.currentCoinId || "bitcoin";
  $("analyze-btn").disabled = true;
  $("analyze-btn").classList.add("running");

  try {
    const res = await fetch("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ coin }),
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 409 && data.job) {
      showError(data.error);
      applyJobState(data.job);
      startPolling(data.job.job_id);
      return;
    }
    if (!res.ok) {
      throw new Error(data.error || `Failed to start analysis (${res.status})`);
    }
    applyJobState(data);
    startPolling(data.job_id);
  } catch (err) {
    $("analyze-btn").disabled = false;
    $("analyze-btn").classList.remove("running");
    showError(err.message);
  }
}

function setActiveTab(tabKey) {
  state.activeTab = tabKey;
  document.querySelectorAll("#output-tabs .tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.tab === tabKey);
  });
  renderActiveTab();
}

async function selectCoin(query) {
  showError("");
  const q = (query || "bitcoin").trim();
  $("load-btn").disabled = true;
  $("load-btn").textContent = "Loading…";
  try {
    const data = await apiGet(`/api/snapshot?coin=${encodeURIComponent(q)}`);
    renderSnapshot(data);
  } catch (err) {
    showError(err.message);
  } finally {
    $("load-btn").disabled = false;
    $("load-btn").textContent = "Load Data";
  }
}

async function loadInitialState() {
  try {
    const health = await apiGet("/api/health");
    $("model-badge").textContent = `Model: ${health.model}`;
    $("agents-badge").textContent = `${health.agents}-Agent Crew`;
    const k = health.keys_configured || {};
    const ready = Boolean(health.analysis_ready);
    $("keys-badge").textContent = !ready ? "Analysis Unavailable" : health.worker_online ? "Worker Online" : "Worker Offline";
    $("keys-badge").className = `pill ${ready ? "pill-ok" : "pill-warn"}`;
  } catch {
    $("keys-badge").textContent = "Server Offline";
  }

  try {
    const latest = await apiGet("/api/latest-report");
    if (latest.exists && latest.markdown) {
      state.latestReportMarkdown = latest.markdown;
      state.latestReportCoinId = latest.coin_id || null;
      $("crew-status-text").textContent = `Saved report for ${latest.coin_id || "unknown coin"} (${new Date(latest.updated_at).toLocaleString()}).`;
    } else {
      state.latestReportMarkdown = "";
    }
    renderActiveTab();
  } catch {
    renderActiveTab();
  }

  try {
    const jobsRes = await apiGet("/api/jobs");
    const running = (jobsRes.jobs || []).find((j) => j.status === "running");
    if (running) {
      applyJobState(running);
      startPolling(running.job_id);
    }
  } catch {
    // ignore
  }
}

document.addEventListener("DOMContentLoaded", () => {
  setupSearchAutocomplete();

  $("search-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    $("autocomplete").hidden = true;
    selectCoin($("coin-input").value);
  });

  $("analyze-btn").addEventListener("click", runCrewAnalysis);
  $("refresh-top-btn").addEventListener("click", loadTopCoins);

  $("preset-pills").querySelectorAll(".chip").forEach((btn) => {
    btn.addEventListener("click", () => selectCoin(btn.dataset.coin));
  });

  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.chartDays = Number(btn.dataset.days) || 90;
      renderChart();
    });
  });

  $("overlay-toggle").addEventListener("change", (ev) => {
    state.showOverlays = ev.target.checked;
    renderChart();
  });

  document.querySelectorAll("#output-tabs .tab").forEach((btn) => {
    btn.addEventListener("click", () => setActiveTab(btn.dataset.tab));
  });

  $("copy-btn").addEventListener("click", async () => {
    const md = activeOutputMarkdown();
    if (!md) return;
    await navigator.clipboard.writeText(md);
    const orig = $("copy-btn").textContent;
    $("copy-btn").textContent = "Copied!";
    setTimeout(() => { $("copy-btn").textContent = orig; }, 1400);
  });

  $("download-btn").addEventListener("click", () => {
    const md = activeOutputMarkdown();
    if (!md) return;
    const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${state.currentCoinId || "crypto"}-${state.activeTab}.md`;
    a.click();
    URL.revokeObjectURL(url);
  });

  loadInitialState();
  loadTopCoins();
  loadTrending();
  selectCoin("bitcoin");
});
