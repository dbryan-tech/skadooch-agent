let chartInstance = null;
const pnlHistory = [];
const maxDataPoints = 60; // 5 minutes if polling every 5s

document.addEventListener("DOMContentLoaded", () => {
    initChart();
    fetchStatus();
    setInterval(fetchStatus, 5000); // Poll every 5 seconds
});

function initChart() {
    const ctx = document.getElementById('pnlChart').getContext('2d');
    
    // Gradient fill
    const gradient = ctx.createLinearGradient(0, 0, 0, 400);
    gradient.addColorStop(0, 'rgba(16, 185, 129, 0.5)'); // success color
    gradient.addColorStop(1, 'rgba(16, 185, 129, 0.0)');

    chartInstance = new Chart(ctx, {
        type: 'line',
        data: {
            labels: [],
            datasets: [{
                label: 'Portfolio Drawdown %',
                data: [],
                borderColor: '#10b981',
                backgroundColor: gradient,
                borderWidth: 2,
                pointRadius: 0,
                pointHoverRadius: 4,
                fill: true,
                tension: 0.4
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { display: false }, tooltip: { mode: 'index', intersect: false } },
            scales: {
                x: { display: false, grid: { display: false } },
                y: { 
                    display: true, 
                    grid: { color: 'rgba(255, 255, 255, 0.05)' },
                    ticks: { color: '#94a3b8', font: { family: 'JetBrains Mono' } }
                }
            },
            interaction: { mode: 'nearest', axis: 'x', intersect: false }
        }
    });
}

function updateChart(drawdown) {
    const now = new Date().toLocaleTimeString();
    chartInstance.data.labels.push(now);
    chartInstance.data.datasets[0].data.push(drawdown * 100);

    if (chartInstance.data.labels.length > maxDataPoints) {
        chartInstance.data.labels.shift();
        chartInstance.data.datasets[0].data.shift();
    }
    
    chartInstance.update('none'); // Update without animation for smooth polling
}

async function fetchStatus() {
    try {
        const response = await fetch('/status');
        if (!response.ok) throw new Error('Network response was not ok');
        const data = await response.json();
        
        // Update basic metrics
        document.getElementById('modeBadge').textContent = (data.latest_mode || 'OFFLINE').toUpperCase();
        if (data.latest_mode === 'live') {
            document.getElementById('modeBadge').className = 'badge danger';
        } else if (data.latest_mode === 'paper' || data.latest_mode === 'sandbox') {
            document.getElementById('modeBadge').className = 'badge highlight';
        }

        const risk = data.portfolio_risk;
        if (risk && risk.equity !== undefined) {
             document.getElementById('navEquity').textContent = `$${parseFloat(risk.equity || 0).toFixed(2)}`;
             const pnl = parseFloat(risk.day_pnl || 0);
             const pnlEl = document.getElementById('navPnl');
             pnlEl.textContent = `${pnl >= 0 ? '+' : ''}$${pnl.toFixed(2)}`;
             pnlEl.className = `value ${pnl >= 0 ? 'success' : 'danger'}`;
             updateChart(risk.drawdown || 0);
        }

        document.getElementById('tradeCount').textContent = data.trade_count || 0;
        
        const killEl = document.getElementById('killSwitch');
        killEl.textContent = data.kill_switch_active ? 'ACTIVE' : 'SAFE';
        killEl.className = `value font-mono ${data.kill_switch_active ? 'danger' : 'success'}`;

        // Update Regimes List
        const regimeContainer = document.getElementById('regimeList');
        if (data.regimes && Object.keys(data.regimes).length > 0) {
            regimeContainer.innerHTML = '';
            for (const [symbol, regime] of Object.entries(data.regimes)) {
                const el = document.createElement('div');
                el.className = 'regime-item';
                const isUp = regime.includes('up') || regime.includes('buy');
                el.innerHTML = `
                    <span class="regime-symbol">${symbol}</span>
                    <span class="regime-badge ${isUp ? 'regime-up' : 'regime-down'}">${regime}</span>
                `;
                regimeContainer.appendChild(el);
            }
        }

        // Update Target List
        const targetContainer = document.getElementById('targetList');
        if (data.active_targets && data.active_targets.length > 0) {
            targetContainer.innerHTML = '';
            data.active_targets.forEach(target => {
                const el = document.createElement('div');
                el.className = 'regime-item';
                const isBuy = target.side === 'buy';
                el.innerHTML = `
                    <span class="regime-symbol">${target.symbol}</span>
                    <span class="regime-badge ${isBuy ? 'regime-up' : 'regime-down'}">${target.side.toUpperCase()} ${target.quantity}</span>
                `;
                targetContainer.appendChild(el);
            });
        }

    } catch (error) {
        console.error('Error fetching status:', error);
        document.getElementById('modeBadge').textContent = 'OFFLINE';
        document.getElementById('modeBadge').className = 'badge default';
    }
}
