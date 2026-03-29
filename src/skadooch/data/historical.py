from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

import duckdb

from skadooch.schemas.models import MarketSnapshot


def load_snapshots_from_csv(csv_path: Path, symbol: str) -> list[MarketSnapshot]:
    rows: list[dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        rows.extend(reader)

    return [
        MarketSnapshot(
            symbol=symbol,
            timestamp=datetime.fromisoformat(row["timestamp"]),
            price=float(row["price"]),
            volume=float(row["volume"]),
            bid=float(row["bid"]),
            ask=float(row["ask"]),
            source="csv",
            interval_minutes=60,
        )
        for row in rows
    ]


def load_market_snapshots(specs: list[str]) -> dict[str, list[MarketSnapshot]]:
    market: dict[str, list[MarketSnapshot]] = {}
    for spec in specs:
        symbol, _, path = spec.partition("=")
        if not symbol or not path:
            raise ValueError(f"invalid market spec: {spec}")
        market[symbol] = load_snapshots_from_csv(Path(path), symbol=symbol)
    return market


def archive_to_duckdb(csv_path: Path, target_db: Path, table_name: str = "ohlcv") -> None:
    target_db.parent.mkdir(parents=True, exist_ok=True)
    connection = duckdb.connect(str(target_db))
    connection.execute(
        f"""
        CREATE OR REPLACE TABLE {table_name} AS
        SELECT * FROM read_csv_auto(?)
        """,
        [str(csv_path)],
    )
    connection.close()
