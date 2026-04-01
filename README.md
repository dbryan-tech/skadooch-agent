# ⚡ Skadooch — Autonomous AI Trading Agent

<div align="center">

**LabLab.ai AI Trading Agents Hackathon 2026 Submission**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)](https://python.org)
[![Kraken CLI](https://img.shields.io/badge/Kraken-CLI-5741D9?logo=kraken&logoColor=white)](https://github.com/krakenfx/kraken-cli)
[![ERC-8004](https://img.shields.io/badge/ERC--8004-Base%20Sepolia-0052FF?logo=ethereum&logoColor=white)](https://base.org)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

</div>

---

## 🎯 What is Skadooch?

**Skadooch** is a high-frequency, fully autonomous AI trading agent that combines sophisticated multi-regime market analysis with adaptive risk management to maximize risk-adjusted returns. Built for the LabLab.ai AI Trading Agents hackathon, it operates 24/7 on Kraken crypto markets with real-time sentiment integration and on-chain validation.

### Key Differentiators

| Feature | What It Does | Why It Wins |
|---------|-------------|-------------|
| **Multi-Regime Detection** | Classifies markets into 6 regimes using ADX + dual-timeframe analysis | Adapts strategy to market conditions instead of using one-size-fits-all |
| **Confluence Scoring** | Requires 2+ indicators to agree before trading | Eliminates noise trades that bleed capital |
| **Regime-Adaptive Sizing** | Sizes up 1.3x in trends, sizes down to 0.3x in chop | Concentrates capital where edge exists |
| **Profit-Lock Ratchet** | At 2R profit: breakeven stop. At 3R: locks 50% profit | Never gives back big winners |
| **Graduated Drawdown** | 5% DD → 50% size, 10% DD → MR-only, 15% DD → halt | Survives adverse markets instead of blowing up |
| **Real-Time Sentiment** | PRISM API Fear & Greed integration for conviction scoring | Overlays market psychology onto technical signals |
| **TWAP Execution** | Slices large orders across time to reduce market impact | Institutional-grade execution quality |
| **Dynamic Fee Tracking** | Tracks actual fees and adjusts edge calculations | Accurate cost accounting for thin-edge scalping |

---

## 🏗️ Architecture

```mermaid
graph TB
    subgraph DATA["📡 Data Layer"]
        WS[/"WebSocket Feed<br/>(sub-second ticks)"/]
        OHLC[/"Kraken CLI OHLC<br/>(1h regime + 5m exec)"/]
        OB[/"Order Book<br/>(imbalance scoring)"/]
        PRISM[/"PRISM API<br/>(sentiment + F&G)"/]
    end

    subgraph STRATEGY["🧠 Strategy Engine"]
        FV["Feature Vectors<br/>RSI, MACD, BB, ADX,<br/>ATR, VWAP, OBV,<br/>Ichimoku, Heikin Ashi"]
        RD["Regime Detection<br/>trending_up | trending_down<br/>choppy | mean_reversion<br/>breakout | strong_range"]
        AS["Alpha Signal Scoring<br/>Confluence ≥ 2 indicators"]
        RK["Signal Ranking"]
    end

    subgraph RISK["🛡️ Risk Engine"]
        PS["Position Sizing<br/>(Kelly + Regime-Adaptive)"]
        DD["Graduated Drawdown<br/>5% → 10% → 15% tiers"]
        PL["Profit-Lock Ratchet<br/>2R breakeven | 3R lock 50%"]
        EM["Emergency Controls<br/>flatten | kill-switch | resume"]
    end

    subgraph EXECUTION["⚡ Execution"]
        KC["Kraken CLI<br/>(circuit breaker + retry)"]
        LO["Limit → Market Fallback"]
        TWAP["TWAP Slicer<br/>(large orders)"]
        FT["Dynamic Fee Tracking"]
    end

    subgraph OUTPUT["📊 Output"]
        DASH["Glassmorphic Dashboard<br/>(real-time equity chart)"]
        API["FastAPI Control Room<br/>(REST + WebSocket)"]
        LED["SQLite Ledger<br/>(full audit trail)"]
        VAL["ERC-8004 Validation<br/>(on-chain artifacts)"]
    end

    DATA --> STRATEGY --> RISK --> EXECUTION --> OUTPUT
    EXECUTION --> LED
    WS -.-> |"live quotes"| OHLC
```

---

## 🚀 Getting Started

### Prerequisites

- Python 3.11+
- [Kraken CLI](https://github.com/krakenfx/kraken-cli) installed and in PATH
- Kraken API keys (read-only minimum for market data; trade permissions for live)

### Installation

```bash
# Clone the repository
git clone https://github.com/your-username/skadooch.git
cd skadooch

# Install the package
pip install -e .

# Copy environment template
cp .env.example .env
# Edit .env with your API keys
```

### Running the Agent

```bash
# 1. Start the autonomous trading loop (paper mode)
skadooch run --mode=paper --interval=60 --cash=50000 --target=5000

# 2. In a separate terminal, launch the dashboard
skadooch serve-api --host 0.0.0.0 --port 8000

# 3. Open the dashboard at http://localhost:8000
```

### Other Commands

```bash
# Test Kraken CLI connectivity
skadooch test-kraken

# MT5 terminal readiness as JSON (non-zero exit when trading is blocked)
skadooch test-mt5

# MT5 preflight detail for terminal flags and symbol eligibility
skadooch mt5-preflight

# MT5 broker balance, equity, and open-position snapshot
skadooch mt5-status

# Archive the local ledger and seed a fresh MT5 contest session from broker balance
skadooch mt5-reset-session

# Run a historical backtest
skadooch backtest --csv data/btc_1h.csv --symbol BTCUSD

# Run walk-forward parameter optimization
skadooch auto-tune --csv data/btc_1h.csv --symbol BTCUSD

# Generate daily performance report
skadooch report-daily

# Generate ERC-8004 agent identity payload
skadooch agent-identity

# Generate reputation sync payload
skadooch sync-reputation
```

### Headway MT5 Workflow

Use this path for the Headway demo account and MetaTrader 5 instead of Kraken:

```bash
# 1. Install the project with MT5 support
pip install -e .

# 2. Verify terminal readiness
skadooch test-mt5

# 3. Reset to a clean contest session seeded from the live broker balance
skadooch mt5-reset-session

# 4. Start the MT5 contest lane
skadooch run --mode=mt5-paper --interval=60
```

Required `.env` values:

```bash
MT5_LOGIN=4467762
MT5_PASSWORD=your_mt5_password_here
MT5_SERVER=Headway-Demo
MT5_LEVERAGE=1000
SKADOOCH_MT5_PROFILE=safe
```

Required MetaTrader 5 desktop settings:

- `Tools -> Options -> Expert Advisors -> Allow algorithmic trading`
- `Tools -> Options -> Expert Advisors -> Disable automatic trading via external Python API` must be unchecked
- Keep the Headway terminal logged into the same account while the agent is running

Operational notes:

- `test-mt5` returns JSON on stdout and exits non-zero when the terminal can connect but still cannot trade.
- Trades placed by the agent will appear automatically in the MetaTrader desktop and mobile apps as long as they are logged into the same Headway account.
- If preflight reports `tradeapi_disabled=true` or `trade_allowed=false`, the agent will stay read-only and refuse autonomous execution.
- Symbols that are missing, close-only, or broker-disabled are filtered out automatically from the active MT5 symbol set.

---

## 🧠 Strategy Philosophy

### Quality Over Quantity

Skadooch rejects the "trade everything" approach. Instead, it uses a **conviction-first framework**:

1. **Dual-Timeframe Analysis**: 1-hour candles for regime detection, 5-minute candles for execution timing
2. **Confluence Requirement**: Minimum 2 confirming indicators from {RSI, MACD, Bollinger Bands, Volume Surge, Order Book Imbalance, VWAP, Support/Resistance}
3. **Edge Threshold**: Only enters trades with ≥5 bps expected edge after fees
4. **Session Awareness**: Boosts signals during US/EU overlap hours, penalizes Asian session signals

### Six Market Regimes

| Regime | ADX Range | Strategy |
|--------|-----------|----------|
| `trending_up` | >25, +DI dominant | Trend-following, size up 1.3x |
| `trending_down` | >25, -DI dominant | Short selling, size at 0.8x |
| `breakout` | Rising >20 | Immediate entry on confirmed breakout |
| `mean_reversion` | <20, narrow BB | Fade extremes with limit orders |
| `choppy` | <18 | Minimal exposure, 0.3x size |
| `strong_range` | 20-24 | Range-bound trades at S/R levels |

### Risk Management Tiers

```
Drawdown < 5%  → Full position sizing
Drawdown 5-10% → 50% position sizing
Drawdown 10-15% → 25% sizing, mean-reversion ONLY
Drawdown ≥ 15% → Kill switch, all trading halted
```

---

## 📊 Dashboard

The Skadooch Command Center provides real-time monitoring:

- **KPI Strip**: Equity, P&L, Win Rate, Sharpe Ratio, Max Drawdown, Cycle Count
- **Equity Curve**: Live Chart.js chart with drawdown overlay
- **Market Regime Heatmap**: Color-coded regime state for each traded pair
- **Signal Cards**: Active signals with score bars and regime context
- **Position Table**: Live mark-to-market with stops, exposure, and regime tags
- **Activity Feed**: Real-time trade execution log
- **Emergency Controls**: One-click flatten and kill-switch buttons

---

## 🐳 Deployment

### Docker

```bash
docker build -t skadooch-agent .
docker run -p 8000:8000 --env-file .env skadooch-agent
```

### Cloud (Google Cloud Run)

```bash
gcloud run deploy skadooch-agent \
  --source . \
  --region us-central1 \
  --allow-unauthenticated \
  --set-env-vars="$(cat .env | tr '\n' ',')"
```

---

## 📁 Project Structure

```
skadooch/
├── src/skadooch/
│   ├── cli.py              # Typer CLI entry point
│   ├── config.py            # Environment configuration
│   ├── pipeline.py          # Core trading pipeline + backtest engine
│   ├── scheduler.py         # 24/7 autonomous scheduler
│   ├── service.py           # FastAPI control room
│   ├── market.py            # Market data normalization
│   ├── strategy/
│   │   ├── engine.py        # Multi-indicator strategy engine
│   │   └── indicators.py    # Pure-Python indicator library
│   ├── risk/
│   │   └── engine.py        # Risk management + position sizing
│   ├── execution/
│   │   ├── live.py          # Kraken live/paper executor
│   │   ├── paper.py         # In-memory paper broker
│   │   └── sandbox.py       # ERC-8004 sandbox executor
│   ├── data/
│   │   ├── kraken.py        # Kraken CLI client (circuit breaker)
│   │   ├── live_feed.py     # Live market data feed
│   │   ├── ws_feed.py       # WebSocket real-time ticker
│   │   ├── prism.py         # PRISM API sentiment client
│   │   └── historical.py    # Historical data loaders
│   ├── learning/
│   │   ├── engine.py        # Adaptive learning engine
│   │   └── tuning.py        # Walk-forward optimizer
│   ├── ledger/
│   │   └── store.py         # SQLite trade ledger
│   └── public/              # Dashboard static files
├── chain/                   # ERC-8004 TypeScript SDK
├── tests/                   # Comprehensive test suite
├── Dockerfile               # Multi-stage production image
└── pyproject.toml           # Package configuration
```

---

## 🔗 Competition Details

- **Hackathon**: [LabLab.ai AI Trading Agents](https://lablab.ai/ai-hackathons/ai-trading-agents)
- **Duration**: March 30 — April 12, 2026
- **Challenges**: Kraken Challenge (PnL ranking) + ERC-8004 Challenge (on-chain validation)
- **Agent Name**: Skadooch
- **Social**: @bryan_llc14224

---

## 📄 License

MIT License. See [LICENSE](LICENSE) for details.
