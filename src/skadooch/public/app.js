// ============================================================================
// Skadooch — Dashboard v2.0
// Real-time WebSocket connection with correct API field mappings
// ============================================================================

const WS_URL = `ws://${location.host}/api/ws`;
const API_BASE = `${location.protocol}//${location.host}`;

// ---- State ----
let ws = null;
let wsRetry = 0;
let equityChart = null;
let equityHistory = [];
let lastTradeCount = 0;
let killSwitchActive = false;
let lastData = null;

// ---- DOM Cache ----
const $ = (id) => document.getElementById(id);

// ---- Init ----
document.addEventListener("DOMContentLoaded", () => {
  initChart();
  connectWebSocket();
  startClock();
  // Fallback: load initial data via REST in case WS takes a moment
  fetchInitialData();
});

// ============================================================================
// WEBSOCKET — primary real-time connection
// ============================================================================
function connectWebSocket() {
  ws = new WebSocket(WS_URL);

  ws.onopen = () => {
    wsRetry = 0;
    setConnectionStatus("connected");
    $("headerSubtext").textContent = "Live feed active";
  };

  ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data);
      lastData = data;
      renderAll(data);
    } catch (e) {
      console.error("WS parse error:", e);
    }
  };

  ws.onclose = () => {
    setConnectionStatus("disconnected");
    $("headerSubtext").textContent = "Reconnecting...";
    const delay = Math.min(1000 * Math.pow(2, wsRetry), 10000);
    wsRetry++;
    setTimeout(connectWebSocket, delay);
  };

  ws.onerror = () => {
    ws.close();
  };
}

function setConnectionStatus(state) {
  const el = $("connectionStatus");
  if (state === "connected") {
    el.textContent = "● Connected (WebSocket)";
    el.classList.add("connected");
  } else {
    el.textContent = "● Disconnected — retrying";
    el.classList.remove("connected");
  }
}

// ============================================================================
// REST FALLBACK — for initial load and equity curve history
// ============================================================================
async function fetchInitialData() {
  try {
    const [statusRes, curveRes, tradesRes] = await Promise.all([
      fetch(`${API_BASE}/status`),
      fetch(`${API_BASE}/api/equity-curve`),
      fetch(`${API_BASE}/api/trades?limit=20`),
    ]);
    if (statusRes.ok) {
      const data = await statusRes.json();
      lastData = data;
      renderAll(data);
    }
    if (curveRes.ok) {
      const curveData = await curveRes.json();
      if (Array.isArray(curveData) && curveData.length > 0) {
        equityHistory = curveData.map((d) => ({
          x: d.timestamp,
          y: d.equity,
        }));
        updateChartData();
      }
    }
    if (tradesRes.ok) {
      const trades = await tradesRes.json();
      renderTrades(trades);
    }
  } catch (e) {
    console.warn("Initial REST fetch failed, waiting for WS:", e);
  }
}

// ============================================================================
// RENDER — maps /status response fields to UI
// ============================================================================
function renderAll(d) {
  const t0 = performance.now();

  // ---- Header ----
  safeText("runtimeHealth", `<span class="dot pulse-dot"></span> ${d.runtime_health || "idle"}`);
  $("runtimeHealth").innerHTML = $("runtimeHealth").textContent;
  $("runtimeHealth").innerHTML = `<span class="dot ${d.runtime_health === "active" ? "pulse-dot" : "error"}"></span> ${d.runtime_health || "idle"}`;

  const mode = d.latest_mode || "paper";
  const modePill = $("agentMode");
  modePill.textContent = mode.toUpperCase();
  modePill.className = `tag-pill mode-pill ${mode === "live" ? "live" : ""}`;

  safeText("cycleCount", numberFormat(d.trade_count || 0));
  safeText("latencyMs", `${d.last_cycle_duration_ms || 0}ms`);
  safeText("lastUpdate", d.timestamp ? formatTime(d.timestamp) : "--");
  $("headerSubtext").textContent = d.runtime_health === "active"
    ? `Trading ${Object.keys(d.regimes || {}).length} markets • ${mode} mode`
    : `Agent ${d.runtime_health || "idle"} • ${mode} mode`;

  // ---- KPIs ----
  const equity = d.equity || 0;
  const cash = d.cash || 0;
  const totalPnl = d.total_pnl || 0;
  const dayPnl = d.day_pnl || 0;
  const exposurePct = d.exposure_pct || 0;
  const drawdown = d.drawdown || 0;
  const remainingToGoal = d.remaining_to_goal || 0;
  const profitTarget = d.profit_target || 0;
  const startingEquity = d.starting_equity || equity;
  const goalEquity = d.goal_equity || (startingEquity + profitTarget);

  animateValue("valEquity", `$${numberFormat(equity)}`);
  safeText("subEquity", `Cash $${numberFormat(cash)}`);

  const pnlEl = $("valTotalPnl");
  pnlEl.textContent = `${totalPnl >= 0 ? "+" : ""}$${numberFormat(totalPnl)}`;
  pnlEl.className = `k-val animate-value ${totalPnl >= 0 ? "green" : "red"}`;
  safeText("subDayPnl", `Day ${dayPnl >= 0 ? "+" : ""}$${numberFormat(dayPnl)}`);

  animateValue("valExposure", `${(exposurePct * 100).toFixed(1)}%`);
  const ddEl = $("subDrawdown");
  ddEl.textContent = `Max DD ${(drawdown * 100).toFixed(2)}%`;
  ddEl.className = `k-sub ${drawdown > 0.05 ? "red" : ""}`;

  animateValue("valGoalRemaining", `$${numberFormat(remainingToGoal)} left`);
  safeText("subGoal", `Target $${numberFormat(goalEquity)}`);

  // Goal progress bar
  const goalPct = profitTarget > 0 ? Math.max(0, Math.min(100, ((profitTarget - remainingToGoal) / profitTarget) * 100)) : 0;
  $("goalBarFill").style.width = `${goalPct}%`;

  // ---- Equity Chart (with deduplication) ----
  if (d.equity) {
    const ts = d.timestamp || new Date().toISOString();
    // Deduplicate: skip if we already have this timestamp
    if (equityHistory.length === 0 || equityHistory[equityHistory.length - 1].x !== ts) {
      equityHistory.push({ x: ts, y: d.equity });
    }
    // Keep last 500 points
    if (equityHistory.length > 500) equityHistory = equityHistory.slice(-500);
    updateChartData();
  }

  // ---- Positions ----
  renderPositions(d.open_positions || []);

  // ---- Signals ----
  renderSignals(d.ranked_signals || []);

  // ---- Regime Map ----
  renderRegimes(d.regimes || {});

  // ---- Risk / Safety State ----
  renderSafety(d);

  // ---- Metrics (prefer WS-embedded, fallback to REST) ----
  if (d.metrics) {
    renderMetricsRow(d.metrics);
  } else {
    fetchMetricsRow();
  }

  // --- Latency ---
  const lat = Math.round(performance.now() - t0);
  safeText("latencyMs", `${lat}ms render`);
}

// ============================================================================
// METRICS ROW — fetched from /api/metrics
// ============================================================================
let lastMetricsFetch = 0;
async function fetchMetricsRow() {
  const now = Date.now();
  if (now - lastMetricsFetch < 3000) return;
  lastMetricsFetch = now;
  try {
    const res = await fetch(`${API_BASE}/api/metrics`);
    if (!res.ok) return;
    const m = await res.json();
    renderMetricsRow(m);
  } catch (e) {
    console.warn("Metrics fetch error:", e);
  }
}

function renderMetricsRow(m) {
  if (!m) return;

  safeText("mWinRate", `${((m.win_rate || 0)).toFixed(1)}%`);
  safeText("mProfitFactor", (typeof m.profit_factor === "number" ? m.profit_factor.toFixed(2) : (m.profit_factor || "0.00")));
  safeText("mExpectancy", `$${(m.expectancy || 0).toFixed(2)}`);
  safeText("mPace", `$${(m.pace_per_hour || 0).toFixed(0)}/hr`);
  safeText("mSharpe", (m.sharpe_ratio || 0).toFixed(2));
  safeText("mSortino", (m.sortino_ratio || 0).toFixed(2));
  safeText("mCalmar", (m.calmar_ratio || 0).toFixed(2));
  safeText("mFees", `$${(m.fees_paid || 0).toFixed(2)}`);

  const ptCount = m.profit_take_count || 0;
  const ptNet = m.net_profit_from_takes || 0;
  $("mProfitTakes").textContent = `${ptCount} ($${ptNet.toFixed(2)})`;

  safeText("memWinRate", `${((m.win_rate || 0)).toFixed(1)}%`);
  safeText("memProfitTakes", `$${ptNet.toFixed(2)}`);
  safeText("memStatus", (m.total_trades || 0) > 0
    ? `${m.total_trades} trades analyzed • ${(m.win_rate || 0).toFixed(0)}% win rate`
    : "Awaiting trade history..."
  );

  const newCount = m.total_trades || 0;
  if (lastTradeCount > 0 && newCount > lastTradeCount) {
    fetchAndToast();
  }
  lastTradeCount = newCount;
}

async function fetchAndToast() {
  try {
    const res = await fetch(`${API_BASE}/api/trades?limit=5`);
    if (!res.ok) return;
    const trades = await res.json();
    renderTrades(trades);
    // Show toast for most recent trade
    if (trades.length > 0) {
      const t = trades[0];
      const pnlStr = t.realized_pnl !== 0
        ? `P&L: ${t.realized_pnl >= 0 ? "+" : ""}$${t.realized_pnl.toFixed(2)}`
        : "";
      showToast(`${t.side.toUpperCase()} ${t.symbol} @ $${t.fill_price.toFixed(2)} ${pnlStr}`, t.realized_pnl < 0);
    }
  } catch (e) { /* silent */ }
}

// ============================================================================
// POSITIONS TABLE
// ============================================================================
function renderPositions(positions) {
  const tbody = $("positionsTbody");
  $("posCountBadge").textContent = positions.length;

  if (positions.length === 0) {
    tbody.innerHTML = '<tr><td colspan="7" class="empty-state">No open positions</td></tr>';
    return;
  }

  tbody.innerHTML = positions.map((p) => {
    const pnl = p.unrealized_pnl || 0;
    const pnlClass = pnl >= 0 ? "green" : "red";
    const qty = p.quantity || 0;
    const side = qty > 0 ? "LONG" : "SHORT";
    const sideClass = qty > 0 ? "green" : "red";
    const stopVal = p.trailing_stop_price || p.stop_price || 0;
    const tpVal = p.take_profit_1_price || p.take_profit_price || 0;

    return `<tr>
      <td><span class="${sideClass}">${p.symbol}</span> <span style="font-size:9px;color:var(--text-muted)">${side}</span></td>
      <td>${Math.abs(qty).toFixed(6)}</td>
      <td>$${(p.cost_basis || 0).toFixed(2)}</td>
      <td>$${(p.mark_price || 0).toFixed(2)}</td>
      <td class="${pnlClass}">${pnl >= 0 ? "+" : ""}$${pnl.toFixed(2)}</td>
      <td>${stopVal > 0 ? "$" + stopVal.toFixed(2) : "—"}</td>
      <td>${tpVal > 0 ? "$" + tpVal.toFixed(2) : "—"}</td>
    </tr>`;
  }).join("");
}

// ============================================================================
// TRADES TABLE
// ============================================================================
function renderTrades(trades) {
  const tbody = $("executionsTbody");
  $("tradeCountBadge").textContent = trades.length;

  if (!trades || trades.length === 0) {
    tbody.innerHTML = '<tr><td colspan="6" class="empty-state">No trades yet</td></tr>';
    return;
  }

  tbody.innerHTML = trades.slice(0, 15).map((t) => {
    const pnl = t.realized_pnl || 0;
    const pnlClass = pnl > 0 ? "green" : pnl < 0 ? "red" : "";
    const sideClass = t.side === "buy" ? "green" : "red";
    const timeStr = t.timestamp ? formatTime(t.timestamp) : "--";

    return `<tr>
      <td>${timeStr}</td>
      <td>${t.symbol}</td>
      <td class="${sideClass}">${(t.side || "").toUpperCase()}</td>
      <td>$${(t.fill_price || 0).toFixed(2)}</td>
      <td>${(t.quantity || 0).toFixed(6)}</td>
      <td class="${pnlClass}">${pnl !== 0 ? (pnl >= 0 ? "+" : "") + "$" + pnl.toFixed(2) : "—"}</td>
    </tr>`;
  }).join("");
}

// ============================================================================
// SIGNALS
// ============================================================================
function renderSignals(signals) {
  const container = $("signalsList");
  $("signalCountBadge").textContent = signals.length;

  if (!signals || signals.length === 0) {
    container.innerHTML = '<div class="empty-state">Awaiting signal scans...</div>';
    return;
  }

  container.innerHTML = signals.map((s) => {
    const actionColor = s.action === "buy" ? "var(--accent-green)" :
                        s.action === "sell" ? "var(--accent-red)" : "var(--text-dim)";
    const accepted = s.action !== "hold";
    const score = s.score || 0;
    const barWidth = Math.min(100, score * 100);
    const regimePill = regimeColor(s.regime);
    const rationale = (s.rationale || []).join(" • ");

    return `<div class="signal-row ${accepted ? "accepted" : "rejected"}">
      <span class="s-sym">${s.symbol}</span>
      <span class="s-action" style="color:${actionColor}">${(s.action || "hold").toUpperCase()}</span>
      <div class="s-bar-bg"><div class="s-bar-fill" style="width:${barWidth}%;background:${actionColor}"></div></div>
      <span class="s-score">${(score * 100).toFixed(0)}%</span>
      <div class="s-regime">
        <span class="r-pill ${regimePill}">${s.regime || "unknown"}</span>
        ${rationale ? ` — ${rationale}` : ""}
      </div>
    </div>`;
  }).join("");
}

// ============================================================================
// REGIMES
// ============================================================================
function renderRegimes(regimes) {
  const container = $("regimeList");
  const entries = Object.entries(regimes || {});

  if (entries.length === 0) {
    container.innerHTML = '<div class="empty-state">Loading regime matrices...</div>';
    return;
  }

  // Build chart tabs
  const tabsEl = $("chartTabs");
  tabsEl.innerHTML = '<button class="c-tab active" data-symbol="TOTAL" onclick="switchChartTab(\'TOTAL\')">Total Equity</button>';
  entries.forEach(([sym]) => {
    tabsEl.innerHTML += `<button class="c-tab" data-symbol="${sym}" onclick="switchChartTab('${sym}')">${sym}</button>`;
  });

  container.innerHTML = entries.map(([sym, regime]) => {
    const regimeStr = typeof regime === "string" ? regime : (regime?.regime || "unknown");
    const pillClass = regimeColor(regimeStr);
    return `<div class="r-row">
      <span class="r-sym">${sym}</span>
      <span class="r-pill ${pillClass}">${regimeStr.replace(/_/g, " ")}</span>
    </div>`;
  }).join("");
}

function regimeColor(regime) {
  if (!regime) return "r-pill-yellow";
  if (regime.includes("up") || regime.includes("breakout")) return "r-pill-green";
  if (regime.includes("down")) return "r-pill-red";
  if (regime.includes("range") || regime.includes("mean")) return "r-pill-blue";
  if (regime.includes("choppy")) return "r-pill-yellow";
  return "r-pill-purple";
}

// ============================================================================
// SAFETY / RISK
// ============================================================================
function renderSafety(d) {
  // Read from the correct /status API field names
  const riskState = d.portfolio_risk || {};

  killSwitchActive = d.kill_switch_active || riskState.kill_switch_active || false;
  const dailyLossHit = riskState.daily_loss_stop || false;
  const cooldownActive = riskState.cooldown_active || false;
  const blockEntries = riskState.block_new_entries || false;

  setToggle("safKill", killSwitchActive);
  setToggle("safLoss", dailyLossHit);
  setToggle("safCool", cooldownActive);
  setToggle("safBlock", blockEntries);

  // Kill switch button state
  const btnKill = $("btnToggleKill");
  btnKill.className = `btn-kill ${killSwitchActive ? "active" : ""}`;
  btnKill.textContent = killSwitchActive ? "🟢 RESUME" : "🛑 KILL SWITCH";

  // Safety message
  const flags = d.risk_flags || riskState.reasons || [];
  const safetyMsg = $("safetyMessage");
  if (killSwitchActive) {
    safetyMsg.innerHTML = '<span class="warn-icon">🛑</span> Kill switch engaged — trading HALTED';
  } else if (flags.length > 0) {
    safetyMsg.innerHTML = `<span class="warn-icon">⚠️</span> ${flags[0]}`;
  } else {
    safetyMsg.innerHTML = '<span class="warn-icon">✅</span> All risk checks passed';
  }
}

function setToggle(id, active) {
  const el = $(id);
  el.textContent = active ? "ON" : "OFF";
  el.className = `s-val ${active ? "active" : ""}`;
}

// ============================================================================
// EMERGENCY CONTROLS — correct API endpoints
// ============================================================================
async function triggerFlatten() {
  if (!confirm("⚡ FLATTEN ALL positions? This cannot be undone.")) return;
  try {
    const res = await fetch(`${API_BASE}/api/control/flatten`, { method: "POST" });
    const data = await res.json();
    showToast(`Flatten initiated: ${data.status}`, false);
  } catch (e) {
    showToast("Flatten request failed!", true);
  }
}

async function toggleKillSwitch() {
  const action = killSwitchActive ? "RESUME trading" : "HALT all trading";
  if (!confirm(`🛑 ${action}?`)) return;
  try {
    const res = await fetch(`${API_BASE}/api/control/kill-switch`, { method: "POST" });
    const data = await res.json();
    killSwitchActive = data.active;
    showToast(`Kill switch: ${data.active ? "ENGAGED" : "RELEASED"}`, data.active);
  } catch (e) {
    showToast("Kill switch toggle failed!", true);
  }
}

// ============================================================================
// CHART
// ============================================================================
function initChart() {
  const ctx = $("equityChart").getContext("2d");

  const gradient = ctx.createLinearGradient(0, 0, 0, 340);
  gradient.addColorStop(0, "rgba(16, 185, 129, 0.15)");
  gradient.addColorStop(1, "rgba(16, 185, 129, 0.0)");

  equityChart = new Chart(ctx, {
    type: "line",
    data: {
      datasets: [{
        label: "Equity",
        data: [],
        borderColor: "#10B981",
        borderWidth: 2,
        backgroundColor: gradient,
        fill: true,
        tension: 0.3,
        pointRadius: 0,
        pointHitRadius: 10,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { intersect: false, mode: "index" },
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: "rgba(11, 15, 26, 0.95)",
          borderColor: "rgba(59, 130, 246, 0.2)",
          borderWidth: 1,
          titleFont: { family: "'JetBrains Mono'", size: 10 },
          bodyFont: { family: "'JetBrains Mono'", size: 12 },
          padding: 12,
          displayColors: false,
          callbacks: {
            label: (ctx) => `$${ctx.parsed.y.toFixed(2)}`,
          },
        },
      },
      scales: {
        x: {
          display: true,
          type: "category",
          grid: { color: "rgba(255,255,255,0.02)" },
          ticks: { color: "rgba(255,255,255,0.2)", font: { family: "'JetBrains Mono'", size: 9 }, maxTicksLimit: 8, maxRotation: 0 },
        },
        y: {
          display: true,
          grid: { color: "rgba(255,255,255,0.03)" },
          ticks: { color: "rgba(255,255,255,0.3)", font: { family: "'JetBrains Mono'", size: 10 }, callback: (v) => `$${v.toLocaleString()}` },
        },
      },
      animation: { duration: 500 },
    },
  });
}

function updateChartData() {
  if (!equityChart || equityHistory.length === 0) return;
  equityChart.data.labels = equityHistory.map((p) => formatTime(p.x));
  equityChart.data.datasets[0].data = equityHistory.map((p) => p.y);
  equityChart.update("none");
}

function switchChartTab(symbol) {
  // Update active tab styling
  document.querySelectorAll(".c-tab").forEach((tab) => {
    tab.classList.toggle("active", tab.dataset.symbol === symbol);
  });

  if (symbol === "TOTAL" || !lastData) {
    // Show total equity
    updateChartData();
    return;
  }

  // Per-symbol PnL: extract from open_positions unrealized_pnl over time
  // For now, filter equity curve positions if available
  const positions = (lastData.open_positions || []).filter(p => p.symbol === symbol);
  if (positions.length > 0) {
    const pos = positions[0];
    // Show a single-point annotation for the symbol's current PnL
    if (equityChart && equityChart.data.datasets.length > 0) {
      equityChart.options.plugins.annotation = {
        annotations: {
          symbolPnl: {
            type: 'label',
            content: `${symbol}: ${pos.unrealized_pnl >= 0 ? '+' : ''}$${pos.unrealized_pnl.toFixed(2)}`,
            position: { x: 'end', y: 'start' },
            backgroundColor: pos.unrealized_pnl >= 0 ? 'rgba(16,185,129,0.8)' : 'rgba(239,68,68,0.8)',
            color: '#fff',
            font: { family: "'JetBrains Mono'", size: 11 },
            padding: 6,
          }
        }
      };
      equityChart.update('none');
    }
  }
}

// ============================================================================
// TOAST NOTIFICATIONS
// ============================================================================
function showToast(message, isLoss) {
  const container = $("toastContainer");
  const toast = document.createElement("div");
  toast.className = `toast ${isLoss ? "loss" : ""}`;
  toast.textContent = message;
  container.appendChild(toast);
  setTimeout(() => toast.remove(), 4000);
}

// ============================================================================
// CLOCK
// ============================================================================
function startClock() {
  const updateClock = () => {
    const now = new Date();
    $("clockClock").textContent = now.toUTCString().split(" ")[4];
    $("footerClock").textContent = now.toLocaleString();
  };
  updateClock();
  setInterval(updateClock, 1000);
}

// ============================================================================
// UTILS
// ============================================================================
function safeText(id, text) {
  const el = $(id);
  if (el && el.textContent !== String(text)) el.textContent = text;
}

function animateValue(id, text) {
  const el = $(id);
  if (el && el.textContent !== text) {
    el.textContent = text;
    el.classList.add("flash");
    setTimeout(() => el.classList.remove("flash"), 600);
  }
}

function numberFormat(n) {
  return Number(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function formatTime(isoStr) {
  if (!isoStr) return "--";
  try {
    const d = new Date(isoStr);
    return d.toLocaleTimeString("en-US", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
  } catch {
    return isoStr;
  }
}
