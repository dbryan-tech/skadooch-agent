"""FastAPI service powering the Skadooch control-room dashboard."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, pstdev
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from skadooch.config import Settings
from skadooch.ledger.store import LedgerStore
from skadooch.learning.engine import LearningEngine


def _profit_factor(gross_profit: float, gross_loss: float) -> float | str:
    if gross_loss == 0:
        return round(gross_profit, 2) if gross_profit == 0 else "inf"
    return round(gross_profit / gross_loss, 2)


def _expectancy(win_count: int, loss_count: int, avg_win: float, avg_loss: float) -> float:
    total = win_count + loss_count
    if total == 0:
        return 0.0
    win_rate = win_count / total
    loss_rate = loss_count / total
    return round((win_rate * avg_win) - (loss_rate * avg_loss), 2)


def _curve_returns(curve: list[float]) -> list[float]:
    returns: list[float] = []
    for previous, current in zip(curve[:-1], curve[1:], strict=True):
        if previous:
            returns.append((current / previous) - 1)
    return returns


def _sharpe_ratio(curve: list[float]) -> float:
    returns = _curve_returns(curve)
    if len(returns) < 2:
        return 0.0
    volatility = pstdev(returns)
    if volatility <= 0:
        return 0.0
    return round((mean(returns) / volatility) * (len(returns) ** 0.5), 4)


def _sortino_ratio(curve: list[float]) -> float:
    returns = _curve_returns(curve)
    downside = [value for value in returns if value < 0]
    if len(returns) < 2 or not downside:
        return 0.0
    downside_volatility = pstdev(downside) if len(downside) > 1 else abs(downside[0])
    if downside_volatility <= 0:
        return 0.0
    return round((mean(returns) / downside_volatility) * (len(returns) ** 0.5), 4)


def _calmar_ratio(curve: list[float], max_drawdown: float) -> float:
    if len(curve) < 2 or curve[0] <= 0 or max_drawdown <= 0:
        return 0.0
    total_return = (curve[-1] / curve[0]) - 1
    return round(total_return / max_drawdown, 4)


def _social_engagement_score(*, trade_count: int, win_rate: float, latest_reports: dict) -> float:
    daily = latest_reports.get("daily", {}) if isinstance(latest_reports, dict) else {}
    if "social_engagement_score" in daily:
        return float(daily["social_engagement_score"])
    return round(min(100.0, (trade_count * 2.5) + (win_rate * 0.35)), 2)


def create_app(
    ledger: LedgerStore | None = None,
    report_dir: Path | None = None,
    agent_name: str | None = None,
    wallet_address: str | None = None,
    social_handle: str | None = None,
) -> FastAPI:
    settings = Settings()
    ledger = ledger or LedgerStore(settings.ledger_path, settings.artifact_dir)
    report_dir = report_dir or settings.report_dir
    agent_name = agent_name or settings.agent_name
    wallet_address = wallet_address or settings.wallet_address
    social_handle = social_handle or settings.social_handle

    app = FastAPI(title="Skadooch API", version="1.1.0", description="Trading agent control room")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # --- Metrics cache to avoid repeated full scans ---
    _metrics_cache: dict = {"data": None, "at": 0.0}
    _METRICS_TTL = 5.0  # seconds

    public_dir = Path(__file__).parent / "public"
    public_dir.mkdir(parents=True, exist_ok=True)

    def _portfolio() -> dict:
        return ledger.load_portfolio_state() or {}

    def _cycles() -> list[dict]:
        return ledger.list_cycles()

    def _latest_cycle() -> dict:
        return ledger.latest_cycle() or {}

    def _runtime() -> dict:
        cycle = _latest_cycle()
        runtime = cycle.get("runtime")
        if runtime:
            return runtime
        return _portfolio().get(
            "runtime",
            {
                "runtime_health": "idle",
                "last_cycle_at": None,
                "last_success_at": None,
                "last_cycle_duration_ms": 0,
                "data_freshness_sec": 0.0,
                "regime_freshness_sec": 0.0,
                "execution_freshness_sec": 0.0,
                "cycle_count": len(_cycles()),
                "heartbeat_at": None,
            },
        )

    def _executions():
        return ledger.list_executions()

    def _artifacts():
        return ledger.list_artifacts()

    def _latest_reports() -> dict:
        report_path = Path(report_dir) / "latest.json"
        if not report_path.exists():
            return {}
        return json.loads(report_path.read_text(encoding="utf-8"))

    def _metrics_payload() -> dict:
        import time as _time
        now = _time.monotonic()
        if _metrics_cache["data"] is not None and (now - _metrics_cache["at"]) < _METRICS_TTL:
            return _metrics_cache["data"]

        executions = _executions()
        cycles = _cycles()
        portfolio = _portfolio()
        goal = portfolio.get("goal", {})
        winning = [execution for execution in executions if execution.realized_pnl > 0]
        losing = [execution for execution in executions if execution.realized_pnl < 0]
        gross_profit = round(sum(execution.realized_pnl for execution in winning), 2)
        gross_loss = round(sum(abs(execution.realized_pnl) for execution in losing), 2)
        avg_win = gross_profit / len(winning) if winning else 0.0
        avg_loss = gross_loss / len(losing) if losing else 0.0
        realized_pnl = round(sum(execution.realized_pnl for execution in executions), 2)
        fees_paid = round(sum(execution.fee_paid for execution in executions), 2)
        slippage_paid = round(sum(execution.slippage_paid for execution in executions), 2)
        win_rate = round((len(winning) / len(executions) * 100), 1) if executions else 0.0
        equity_points = [cycle.get("equity", 0.0) for cycle in cycles if cycle.get("equity") is not None]
        running_peak = 0.0
        max_drawdown = 0.0
        for point in equity_points:
            running_peak = max(running_peak, point)
            if running_peak:
                max_drawdown = max(max_drawdown, (running_peak - point) / running_peak)
        open_positions = _latest_cycle().get("open_positions", [])
        unrealized_pnl = round(sum(position.get("unrealized_pnl", 0.0) for position in open_positions), 2)
        latest_reports = _latest_reports()
        avg_hold_minutes = round(
            sum(execution.hold_duration_minutes for execution in executions if execution.hold_duration_minutes > 0)
            / len([execution for execution in executions if execution.hold_duration_minutes > 0]),
            2,
        ) if any(execution.hold_duration_minutes > 0 for execution in executions) else 0.0

        # Profit-take tracking
        profit_takes = [
            execution for execution in executions
            if execution.realized_pnl > 0
            and isinstance(execution.raw, dict)
            and any("profit-take" in str(r) for r in execution.raw.get("exit_reason", []))
        ]
        profit_take_count = len(profit_takes)
        net_profit_from_takes = round(sum(ex.realized_pnl for ex in profit_takes), 2)

        result = {
            "total_trades": len(executions),
            "winning_trades": len(winning),
            "losing_trades": len(losing),
            "win_rate": win_rate,
            "realized_pnl": realized_pnl,
            "unrealized_pnl": unrealized_pnl,
            "profit_factor": _profit_factor(gross_profit, gross_loss),
            "expectancy": _expectancy(len(winning), len(losing), avg_win, avg_loss),
            "max_drawdown_pct": round(max_drawdown * 100, 2),
            "sharpe_ratio": _sharpe_ratio(equity_points),
            "sortino_ratio": _sortino_ratio(equity_points),
            "calmar_ratio": _calmar_ratio(equity_points, max_drawdown),
            "avg_hold_minutes": avg_hold_minutes,
            "fees_paid": fees_paid,
            "slippage_paid": slippage_paid,
            "cycle_count": len(cycles),
            "current_equity": portfolio.get("equity", settings.starting_cash),
            "pace_per_hour": goal.get("pace_per_hour", 0.0),
            "profit_take_count": profit_take_count,
            "net_profit_from_takes": net_profit_from_takes,
            "social_engagement_score": _social_engagement_score(
                trade_count=len(executions),
                win_rate=win_rate,
                latest_reports=latest_reports,
            ),
        }
        _metrics_cache["data"] = result
        _metrics_cache["at"] = now
        return result


    @app.get("/")
    def serve_dashboard():
        return FileResponse(public_dir / "index.html")

    app.mount("/static", StaticFiles(directory=str(public_dir)), name="static")

    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "timestamp": datetime.now(UTC).isoformat(), "agent": agent_name}

    @app.get("/status")
    def status() -> dict:
        latest_execution = ledger.latest_execution()
        latest_cycle = _latest_cycle()
        latest_artifacts = [
            {
                "artifact_id": artifact.artifact_id,
                "artifact_type": artifact.artifact_type,
                "created_at": artifact.created_at.isoformat(),
                "intent_id": artifact.intent_id,
            }
            for artifact in _artifacts()[-5:]
        ]
        portfolio = _portfolio()
        runtime = _runtime()
        metrics = _metrics_payload()
        goal = portfolio.get("goal", {})
        broker_status = portfolio.get("broker_status", {})
        contest_state = latest_cycle.get("contest_state") or portfolio.get("contest_state", {})
        broker_connection = "disconnected"
        if broker_status:
            if broker_status.get("can_trade", False):
                broker_connection = "trading_enabled"
            elif broker_status.get("read_only", False):
                broker_connection = "read_only"
            elif broker_status.get("connected", False):
                broker_connection = "connected_observe_only"

        return {
            "agent_name": agent_name,
            "latest_mode": latest_cycle.get("mode", latest_execution.mode if latest_execution else "idle"),
            "latest_reference": latest_execution.reference if latest_execution else None,
            "trade_count": metrics["total_trades"],
            "latest_artifact_id": latest_artifacts[-1]["artifact_id"] if latest_artifacts else None,
            "regimes": latest_cycle.get("regimes", {}),
            "active_targets": latest_cycle.get("targets", []),
            "portfolio_risk": latest_cycle.get("risk_state", {}),
            "kill_switch_active": latest_cycle.get("risk_state", {}).get("kill_switch_active", False),
            "equity": portfolio.get("equity", settings.starting_cash),
            "starting_equity": portfolio.get("starting_equity", settings.starting_cash),
            "goal_equity": goal.get("goal_equity", settings.starting_cash + settings.profit_target),
            "profit_target": goal.get("profit_target", settings.profit_target),
            "remaining_to_goal": goal.get("remaining_to_goal", settings.profit_target),
            "elapsed_seconds": goal.get("elapsed_seconds", 0.0),
            "total_pnl": portfolio.get("total_pnl", 0.0),
            "day_pnl": portfolio.get("day_pnl", 0.0),
            "drawdown": latest_cycle.get("risk_state", {}).get("drawdown", 0.0),
            "cash": portfolio.get("cash", settings.starting_cash),
            "exposure_pct": round(
                sum(position.get("exposure_pct", 0.0) for position in latest_cycle.get("open_positions", [])),
                4,
            ),
            "runtime_health": runtime.get("runtime_health", "idle"),
            "last_cycle_at": runtime.get("last_cycle_at"),
            "last_cycle_duration_ms": runtime.get("last_cycle_duration_ms", 0),
            "data_freshness_sec": runtime.get("data_freshness_sec", 0.0),
            "regime_freshness_sec": runtime.get("regime_freshness_sec", 0.0),
            "execution_freshness_sec": runtime.get("execution_freshness_sec", 0.0),
            "broker_connection": broker_connection,
            "broker_status": broker_status,
            "contest_state": contest_state,
            "positions": portfolio.get("positions", {}),
            "open_positions": latest_cycle.get("open_positions", []),
            "ranked_signals": latest_cycle.get("ranked_signals", []),
            "risk_flags": latest_cycle.get("risk_state", {}).get("reasons", []),
            "latest_artifacts": latest_artifacts,
            "latest_reports": _latest_reports(),
            "timestamp": datetime.now(UTC).isoformat(),
            "metrics": metrics,
        }

    @app.websocket("/api/ws")
    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        try:
            while True:
                # Poll the local status() method and send it to the connected client
                payload = status()
                await websocket.send_json(payload)
                await asyncio.sleep(2.0)
        except WebSocketDisconnect:
            pass

    @app.post("/api/control/flatten")
    def control_flatten():
        """Emergency endpoint to flatten all positions."""
        control_path = Path(settings.artifact_dir) / "control.json"
        controls = {}
        if control_path.exists():
            try:
                controls = json.loads(control_path.read_text())
            except json.JSONDecodeError:
                pass
        controls["flatten"] = True
        control_path.write_text(json.dumps(controls))
        return {"status": "flatten_initiated"}

    @app.post("/api/control/kill-switch")
    def control_kill_switch():
        """Toggle kill switch to pause or resume trading."""
        control_path = Path(settings.artifact_dir) / "control.json"
        controls = {}
        if control_path.exists():
            try:
                controls = json.loads(control_path.read_text())
            except json.JSONDecodeError:
                pass
        controls["kill_switch"] = not controls.get("kill_switch", False)
        control_path.write_text(json.dumps(controls))
        return {"status": "kill_switch_toggled", "active": controls["kill_switch"]}

    @app.get("/api/export")
    def export_data():
        """Export ledger for competition submission."""
        import shutil
        export_file = Path(settings.artifact_dir) / "skadooch_export.sqlite"
        if not Path(settings.ledger_path).exists():
            raise HTTPException(status_code=404, detail="Ledger not found")
        shutil.copy2(settings.ledger_path, export_file)
        return FileResponse(export_file, media_type="application/octet-stream", filename="skadooch_ledger.sqlite")

    @app.get("/api/trades")
    def trades(limit: int = 50):
        executions = _executions()
        recent = executions[-limit:] if len(executions) > limit else executions
        recent.reverse()
        return [
            {
                "execution_id": execution.execution_id,
                "mode": execution.mode,
                "symbol": execution.symbol,
                "side": execution.side,
                "quantity": execution.quantity,
                "fill_price": execution.fill_price,
                "notional": execution.notional,
                "realized_pnl": execution.realized_pnl,
                "fee_paid": execution.fee_paid,
                "slippage_paid": execution.slippage_paid,
                "applied_slippage_bps": execution.applied_slippage_bps,
                "expected_edge_bps": execution.expected_edge_bps,
                "hold_duration_minutes": execution.hold_duration_minutes,
                "timestamp": execution.timestamp.isoformat(),
                "accepted": execution.accepted,
            }
            for execution in recent
        ]

    @app.get("/api/equity-curve")
    def equity_curve():
        return [
            {
                "timestamp": cycle.get("timestamp", ""),
                "equity": cycle.get("equity", 0.0),
                "pnl": cycle.get("total_pnl", 0.0),
                "remaining_to_goal": cycle.get("goal", {}).get("remaining_to_goal", 0.0),
                "positions": {
                    pos["symbol"]: pos.get("unrealized_pnl", 0.0)
                    for pos in cycle.get("open_positions", [])
                }
            }
            for cycle in _cycles()
        ]

    @app.get("/api/dashboard")
    def dashboard():
        """Aggregated payload for dashboard consumers and test harness."""
        latest_cycle = _latest_cycle()
        portfolio = _portfolio()
        runtime_data = _runtime()
        m = _metrics_payload()
        goal = portfolio.get("goal", {})
        executions_raw = _executions()
        recent_executions = executions_raw[-50:]
        recent_executions.reverse()
        contest_state = latest_cycle.get("contest_state") or portfolio.get("contest_state", {})
        equity_curve_data = [
            {"timestamp": c.get("timestamp", ""), "equity": c.get("equity", 0.0), "pnl": c.get("total_pnl", 0.0)}
            for c in _cycles()
        ]

        learning_engine = LearningEngine(ledger)
        memory = learning_engine.update()

        return {
            "runtime": runtime_data,
            "broker_status": portfolio.get("broker_status", {}),
            "contest_state": contest_state,
            "performance": {
                "equity": portfolio.get("equity", settings.starting_cash),
                "realized_pnl": m["realized_pnl"],
                "unrealized_pnl": m["unrealized_pnl"],
                "exposure_pct": round(
                    sum(pos.get("exposure_pct", 0.0) for pos in latest_cycle.get("open_positions", [])), 4
                ),
                "win_rate": m["win_rate"],
                "expectancy": m["expectancy"],
                "pace_per_hour": m["pace_per_hour"],
                "max_drawdown_pct": m["max_drawdown_pct"],
                "sharpe_ratio": m["sharpe_ratio"],
                "sortino_ratio": m["sortino_ratio"],
                "calmar_ratio": m["calmar_ratio"],
                "profit_factor": m["profit_factor"],
                "social_engagement_score": m["social_engagement_score"],
                "fees_paid": m["fees_paid"],
                "slippage_paid": m["slippage_paid"],
                "trade_count": m["total_trades"],
                "profit_take_count": m["profit_take_count"],
                "net_profit_from_takes": m["net_profit_from_takes"],
            },
            "goal_progress": {
                "starting_cash": portfolio.get("starting_equity", settings.starting_cash),
                "goal_equity": goal.get("goal_equity", settings.starting_cash + settings.profit_target),
                "profit_target": goal.get("profit_target", settings.profit_target),
                "remaining_to_goal": goal.get("remaining_to_goal", settings.profit_target),
                "elapsed_seconds": goal.get("elapsed_seconds", 0.0),
                "pace_per_hour": goal.get("pace_per_hour", 0.0),
            },
            "open_positions": latest_cycle.get("open_positions", []),
            "executions": [
                {
                    "execution_id": ex.execution_id,
                    "symbol": ex.symbol,
                    "side": ex.side,
                    "quantity": ex.quantity,
                    "fill_price": ex.fill_price,
                    "realized_pnl": ex.realized_pnl,
                    "fee_paid": ex.fee_paid,
                    "timestamp": ex.timestamp.isoformat(),
                }
                for ex in recent_executions
            ],
            "active_signals": latest_cycle.get("ranked_signals", []),
            "risk_state": latest_cycle.get("risk_state", {}),
            "active_regimes": latest_cycle.get("regimes", {}),
            "equity_curve": equity_curve_data,
            "reports": _latest_reports(),
            "learning": {
                "global_win_rate": memory.global_win_rate,
                "recent_pnl": memory.recent_pnl,
                "symbols": {
                    s: {
                        "win_rate": p.win_rate,
                        "profit_factor": p.profit_factor,
                        "total_trades": p.total_trades,
                        "confidence_multiplier": p.confidence_multiplier,
                    }
                    for s, p in memory.symbols.items()
                },
            },
        }

    @app.get("/api/metrics")
    def metrics():
        return _metrics_payload()

    @app.get("/api/signals")
    def signals():
        return _latest_cycle().get("ranked_signals", [])

    @app.get("/api/runtime")
    def runtime():
        return _runtime()

    @app.get("/api/learning")
    def learning():
        engine = LearningEngine(ledger)
        memory = engine.update()
        return {
            "global_win_rate": memory.global_win_rate,
            "recent_pnl": memory.recent_pnl,
            "symbols": {
                s: {
                    "win_rate": p.win_rate,
                    "profit_factor": p.profit_factor,
                    "total_trades": p.total_trades,
                    "confidence_multiplier": p.confidence_multiplier,
                    "avg_win_bps": p.avg_win_bps,
                    "avg_loss_bps": p.avg_loss_bps
                } for s, p in memory.symbols.items()
            }
        }

    @app.get("/api/positions")
    def positions():
        return _latest_cycle().get("open_positions", [])

    @app.get("/api/reports/latest")
    def reports_latest():
        reports = _latest_reports()
        if not reports:
            raise HTTPException(status_code=404, detail="report not found")
        return JSONResponse(reports)

    @app.get("/agent.json")
    def agent_registration() -> dict:
        return {
            "name": agent_name,
            "wallet_address": wallet_address,
            "social_handle": social_handle,
            "version": "1.1.0",
            "capabilities": [
                "backtest",
                "paper-cycle",
                "sandbox-cycle",
                "report-daily",
                "sync-reputation",
                "serve-api",
            ],
            "endpoints": {
                "health": "/health",
                "status": "/status",
                "trades": "/api/trades",
                "equity_curve": "/api/equity-curve",
                "metrics": "/api/metrics",
                "signals": "/api/signals",
                "runtime": "/api/runtime",
                "positions": "/api/positions",
                "reports_latest": "/api/reports/latest",
                "artifacts": "/artifacts/{id}",
                "reports": "/reports/latest",
            },
        }

    @app.get("/artifacts/{artifact_id}")
    def artifact(artifact_id: str):
        payload = ledger.artifact_payload(artifact_id)
        if payload is None:
            raise HTTPException(status_code=404, detail="artifact not found")
        return JSONResponse(payload["payload"] | {"artifact_id": payload["artifact_id"], "path": payload["path"]})

    @app.get("/reports/latest")
    def latest_report():
        reports = _latest_reports()
        if not reports:
            raise HTTPException(status_code=404, detail="report not found")
        if "daily" in reports:
            return JSONResponse(reports["daily"])
        return JSONResponse(reports)

    return app
