from __future__ import annotations

import json

from typer.testing import CliRunner

from skadooch.cli import app


def _write_market_csv(path, prices):
    rows = ["timestamp,price,volume,bid,ask"]
    for index, price in enumerate(prices):
        rows.append(
            f"2026-03-29T{9 + index:02d}:00:00+00:00,{price},{1000 + index * 5},{price - 0.1},{price + 0.1}"
        )
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


def test_backtest_command_runs_against_a_basket_fixture(tmp_path):
    btc = tmp_path / "btc.csv"
    eth = tmp_path / "eth.csv"
    sol = tmp_path / "sol.csv"
    _write_market_csv(btc, [100, 101, 103, 106, 109, 107, 111, 115])
    _write_market_csv(eth, [80, 82, 85, 89, 93, 91, 96, 102])
    _write_market_csv(sol, [50, 51, 52, 54, 56, 55, 58, 61])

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
    assert payload["trade_count"] >= 1
    assert payload["final_equity"] >= 10_000
    assert set(payload["symbol_attribution"]) == {"BTCUSD", "ETHUSD", "SOLUSD"}
