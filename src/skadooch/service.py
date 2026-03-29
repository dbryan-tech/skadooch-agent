from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles

from skadooch.config import Settings
from skadooch.ledger.store import LedgerStore


def create_app(
    ledger: LedgerStore | None = None,
    report_dir: Path | None = None,
    agent_name: str | None = None,
    wallet_address: str | None = None,
    social_handle: str | None = None,
) -> FastAPI:
    settings = Settings()
    if ledger is None:
        ledger = LedgerStore(settings.ledger_path, settings.artifact_dir)
    if report_dir is None:
        report_dir = settings.report_dir
    if agent_name is None:
        agent_name = settings.agent_name
    if wallet_address is None:
        wallet_address = settings.wallet_address
    if social_handle is None:
        social_handle = settings.social_handle

    app = FastAPI(title="Skadooch API", version="0.2.0")

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    public_dir = Path(__file__).parent / "public"
    public_dir.mkdir(parents=True, exist_ok=True)
    
    @app.get("/")
    def serve_dashboard():
        return FileResponse(public_dir / "index.html")

    app.mount("/static", StaticFiles(directory=str(public_dir)), name="static")

    @app.get("/status")
    def status() -> dict:
        latest_execution = ledger.latest_execution()
        latest_artifact = ledger.latest_artifact()
        latest_cycle = ledger.latest_cycle() or {}
        return {
            "latest_mode": latest_execution.mode if latest_execution else latest_cycle.get("mode", "idle"),
            "latest_reference": latest_execution.reference if latest_execution else None,
            "trade_count": len(ledger.list_executions()),
            "latest_artifact_id": latest_artifact.artifact_id if latest_artifact else None,
            "regimes": latest_cycle.get("regimes", {}),
            "active_targets": latest_cycle.get("targets", []),
            "portfolio_risk": latest_cycle.get("risk_state", {}),
            "kill_switch_active": latest_cycle.get("risk_state", {}).get("kill_switch_active", False),
        }

    @app.get("/agent.json")
    def agent_registration() -> dict:
        return {
            "name": agent_name,
            "wallet_address": wallet_address,
            "social_handle": social_handle,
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
        report_path = Path(report_dir) / "latest.json"
        if not report_path.exists():
            raise HTTPException(status_code=404, detail="report not found")
        return JSONResponse(json.loads(report_path.read_text(encoding="utf-8")))

    return app
