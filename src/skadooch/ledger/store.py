from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from skadooch.schemas.models import CycleResult, ExecutionResult, ValidationArtifact, to_dict


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value)


class LedgerStore:
    def __init__(self, db_path: Path, artifact_dir: Path) -> None:
        self.db_path = Path(db_path)
        self.artifact_dir = Path(artifact_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS executions (
                    execution_id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    payload TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS artifacts (
                    artifact_id TEXT PRIMARY KEY,
                    artifact_type TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS cycles (
                    cycle_id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    payload TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS portfolio_state (
                    state_id TEXT PRIMARY KEY,
                    updated_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                )
                """
            )

    def record_execution(self, execution: ExecutionResult) -> None:
        payload = {
            "execution_id": execution.execution_id,
            "mode": execution.mode,
            "accepted": execution.accepted,
            "symbol": execution.symbol,
            "side": execution.side,
            "quantity": execution.quantity,
            "fill_price": execution.fill_price,
            "notional": execution.notional,
            "timestamp": execution.timestamp.isoformat(),
            "reference": execution.reference,
            "realized_pnl": execution.realized_pnl,
            "unrealized_pnl": execution.unrealized_pnl,
            "fee_paid": execution.fee_paid,
            "slippage_paid": execution.slippage_paid,
            "applied_slippage_bps": execution.applied_slippage_bps,
            "expected_edge_bps": execution.expected_edge_bps,
            "hold_duration_minutes": execution.hold_duration_minutes,
            "raw": execution.raw,
        }
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO executions (execution_id, mode, timestamp, payload)
                VALUES (?, ?, ?, ?)
                """,
                (
                    execution.execution_id,
                    execution.mode,
                    execution.timestamp.isoformat(),
                    json.dumps(payload),
                ),
            )

    def record_artifact(self, artifact: ValidationArtifact) -> None:
        payload = {
            "artifact_id": artifact.artifact_id,
            "artifact_type": artifact.artifact_type,
            "intent_id": artifact.intent_id,
            "path": artifact.path,
            "created_at": artifact.created_at.isoformat(),
            "payload": artifact.payload,
        }
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO artifacts (artifact_id, artifact_type, created_at, payload)
                VALUES (?, ?, ?, ?)
                """,
                (
                    artifact.artifact_id,
                    artifact.artifact_type,
                    artifact.created_at.isoformat(),
                    json.dumps(payload),
                ),
            )

    def record_cycle(self, cycle: CycleResult) -> None:
        payload = to_dict(cycle)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO cycles (cycle_id, mode, timestamp, payload)
                VALUES (?, ?, ?, ?)
                """,
                (
                    cycle.cycle_id,
                    cycle.mode,
                    cycle.timestamp.isoformat(),
                    json.dumps(payload),
                ),
            )

    def save_portfolio_state(self, payload: dict) -> None:
        updated_at = datetime.now(UTC).isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO portfolio_state (state_id, updated_at, payload)
                VALUES (?, ?, ?)
                """,
                (
                    "default",
                    updated_at,
                    json.dumps(payload),
                ),
            )

    def load_portfolio_state(self) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM portfolio_state WHERE state_id = ?",
                ("default",),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def list_executions(self) -> list[ExecutionResult]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM executions ORDER BY timestamp ASC"
            ).fetchall()
        return [self._deserialize_execution(json.loads(row[0])) for row in rows]

    def list_artifacts(self) -> list[ValidationArtifact]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM artifacts ORDER BY created_at ASC"
            ).fetchall()
        return [self._deserialize_artifact(json.loads(row[0])) for row in rows]

    def list_cycles(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM cycles ORDER BY timestamp ASC"
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def latest_execution(self) -> ExecutionResult | None:
        executions = self.list_executions()
        return executions[-1] if executions else None

    def latest_artifact(self) -> ValidationArtifact | None:
        artifacts = self.list_artifacts()
        return artifacts[-1] if artifacts else None

    def latest_cycle(self) -> dict | None:
        cycles = self.list_cycles()
        return cycles[-1] if cycles else None

    def artifact_payload(self, artifact_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM artifacts WHERE artifact_id = ?",
                (artifact_id,),
            ).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def _deserialize_execution(payload: dict) -> ExecutionResult:
        return ExecutionResult(
            execution_id=payload["execution_id"],
            mode=payload["mode"],
            accepted=payload["accepted"],
            symbol=payload["symbol"],
            side=payload["side"],
            quantity=payload["quantity"],
            fill_price=payload["fill_price"],
            notional=payload["notional"],
            timestamp=_parse_datetime(payload["timestamp"]),
            reference=payload["reference"],
            realized_pnl=payload.get("realized_pnl", 0.0),
            unrealized_pnl=payload.get("unrealized_pnl", 0.0),
            fee_paid=payload.get("fee_paid", 0.0),
            slippage_paid=payload.get("slippage_paid", 0.0),
            applied_slippage_bps=payload.get("applied_slippage_bps", 0.0),
            expected_edge_bps=payload.get("expected_edge_bps", 0.0),
            hold_duration_minutes=payload.get("hold_duration_minutes", 0.0),
            raw=payload.get("raw", {}),
        )

    @staticmethod
    def _deserialize_artifact(payload: dict) -> ValidationArtifact:
        return ValidationArtifact(
            artifact_id=payload["artifact_id"],
            artifact_type=payload["artifact_type"],
            intent_id=payload["intent_id"],
            path=payload["path"],
            created_at=_parse_datetime(payload["created_at"]),
            payload=payload["payload"],
        )
