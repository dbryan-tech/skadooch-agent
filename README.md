# Skadooch

Skadooch is a dual-mode, risk-first trading agent for the lablab.ai AI Trading Agents challenge.

The current engine is built around a deterministic multi-asset crypto basket for `BTC`, `ETH`, and `SOL`, with regime detection, capped portfolio allocation, validation artifacts, and sandbox-first execution.

## Modes

- `paper`: Kraken CLI paper trading with live market data
- `sandbox`: ERC-8004-style signed trade intents and validation artifacts
- `live`: disabled by default while `max_real_risk=0`

## Engine

- Multi-timeframe feature extraction per symbol: momentum, volatility, pullback depth, and benchmark correlation
- Regime-aware alpha ensemble: trend-following, pullback mean reversion, defensive suppression in choppy markets
- Portfolio risk controls: per-symbol caps, total exposure cap, daily loss stop, drawdown kill-switch, cooldown after losses
- Evidence-rich cycle outputs: regimes, targets, execution intents, validation bundles, daily reports, and social drafts

## Commands

```bash
skadooch backtest --market BTCUSD=data/btc.csv --market ETHUSD=data/eth.csv --market SOLUSD=data/sol.csv
skadooch paper-cycle --market BTCUSD=data/btc.csv --market ETHUSD=data/eth.csv --market SOLUSD=data/sol.csv
skadooch sandbox-cycle --market BTCUSD=data/btc.csv --market ETHUSD=data/eth.csv --market SOLUSD=data/sol.csv
skadooch report-daily
skadooch sync-reputation
skadooch serve-api
```

Legacy single-market input still works through `--csv` plus `--symbol`, but basket mode is the intended competition path.

## Runtime

- Copy `.env.example` to `.env` and fill the PRISM key plus the final Surge registry/router addresses when you receive them
- On Windows, prefer WSL for the Kraken runtime. If `kraken` is not on the non-login shell path, set `SKADOOCH_KRAKEN_COMMAND=/home/hp/.cargo/bin/kraken`
- Default runtime storage is controlled by `SKADOOCH_LEDGER_PATH`, `SKADOOCH_ARTIFACT_DIR`, and `SKADOOCH_REPORT_DIR`

## Layout

- `src/skadooch/`: Python agent core
- `apps/api/`: FastAPI app entrypoint
- `chain/`: TypeScript chain payload and ERC-8004 helpers
- `tests/`: Python tests
- `docs/competition/`: persistent project memory and runbooks
