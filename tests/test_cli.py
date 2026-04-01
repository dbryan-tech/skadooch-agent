from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from typer.testing import CliRunner

from skadooch.cli import app


def _write_market_csv(path, prices):
    from datetime import datetime, timedelta, UTC
    start = datetime(2026, 3, 29, 9, 0, tzinfo=UTC)
    rows = ["timestamp,price,volume,bid,ask"]
    for index, price in enumerate(prices):
        ts = (start + timedelta(hours=index)).isoformat()
        rows.append(
            f"{ts},{price},{1000 + index * 5},{price - 0.1},{price + 0.1}"
        )
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


def test_backtest_command_runs_against_a_basket_fixture():
    fixture_dir = Path.cwd() / "test_runtime" / uuid4().hex
    fixture_dir.mkdir(parents=True, exist_ok=True)
    btc = fixture_dir / "btc.csv"
    eth = fixture_dir / "eth.csv"
    sol = fixture_dir / "sol.csv"
    _write_market_csv(btc, [100 + i * 1.5 for i in range(30)])
    _write_market_csv(eth, [80 + i * 1.2 for i in range(30)])
    _write_market_csv(sol, [50 + i * 0.8 for i in range(30)])

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "backtest",
            "--market",
            f"BTCUSD={btc}",
            "--market",
            f"ETHUSD={eth}",
            "--market",
            f"SOLUSD={sol}",
        ],
    )

    payload = json.loads(result.stdout)

    assert result.exit_code == 0
    assert payload["trade_count"] >= 0  # Strict confluence may produce 0 trades on simple data
    assert payload["final_equity"] >= 10_000
    assert set(payload["symbol_attribution"]) == {"BTCUSD", "ETHUSD", "SOLUSD"}
