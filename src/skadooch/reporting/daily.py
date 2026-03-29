from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt

from skadooch.ledger.store import LedgerStore
from skadooch.schemas.models import DailyReport


def _max_drawdown(curve: list[float]) -> float:
    if not curve:
        return 0.0
    running_max = curve[0]
    drawdown = 0.0
    for point in curve:
        running_max = max(running_max, point)
        if running_max:
            drawdown = max(drawdown, (running_max - point) / running_max)
    return round(drawdown, 4)


@dataclass(slots=True)
class ReportBuilder:
    ledger: LedgerStore
    report_dir: Path

    def build(self, mode: str) -> DailyReport:
        self.report_dir.mkdir(parents=True, exist_ok=True)
        executions = self.ledger.list_executions()
        artifacts = self.ledger.list_artifacts()
        latest_cycle = self.ledger.latest_cycle() or {}

        realized = round(sum(item.realized_pnl for item in executions), 2)
        unrealized = round(sum(item.unrealized_pnl for item in executions), 2)
        equity_curve = [execution.realized_pnl + execution.unrealized_pnl for execution in executions]
        validation_scores = [
            artifact.payload.get("validation_score", 0.0)
            for artifact in artifacts
            if artifact.artifact_type == "validation"
        ]
        validation_score = round(sum(validation_scores) / len(validation_scores), 4) if validation_scores else 0.0
        symbol_attribution = self._symbol_attribution(executions)

        chart_path = self.report_dir / "equity_curve.png"
        self._write_chart(chart_path, equity_curve)
        report_path = self.report_dir / "latest.json"
        markdown_path = self.report_dir / "latest.md"
        active_targets = latest_cycle.get("targets", [])
        target_summary = ", ".join(
            f"{target['symbol']}:{target['target_weight']:.2f}" for target in active_targets
        ) if active_targets else "no active targets"
        social_post = (
            "Skadooch daily update: "
            f"mode={mode}, trades={len(executions)}, validation_score={validation_score:.2f}, "
            f"targets={target_summary}. Built for the @krakenfx x @lablabai x @Surgexyz_ challenge."
        )

        report = DailyReport(
            date=date.today().isoformat(),
            mode=mode,
            total_realized_pnl=realized,
            total_unrealized_pnl=unrealized,
            trade_count=len(executions),
            max_drawdown=_max_drawdown(equity_curve),
            validation_score=validation_score,
            report_path=str(report_path),
            chart_path=str(chart_path),
            social_post=social_post,
            artifacts=[artifact.artifact_id for artifact in artifacts],
            symbol_attribution=symbol_attribution,
            portfolio_risk=latest_cycle.get("risk_state", {}),
            active_regimes=latest_cycle.get("regimes", {}),
        )

        report_payload = {
            "date": report.date,
            "mode": report.mode,
            "total_realized_pnl": report.total_realized_pnl,
            "total_unrealized_pnl": report.total_unrealized_pnl,
            "trade_count": report.trade_count,
            "max_drawdown": report.max_drawdown,
            "validation_score": report.validation_score,
            "report_path": report.report_path,
            "chart_path": report.chart_path,
            "social_post": report.social_post,
            "artifacts": report.artifacts,
            "symbol_attribution": report.symbol_attribution,
            "portfolio_risk": report.portfolio_risk,
            "active_regimes": report.active_regimes,
        }
        report_path.write_text(json.dumps(report_payload, indent=2), encoding="utf-8")
        markdown_path.write_text(
            "\n".join(
                [
                    f"# Skadooch Daily Report ({report.date})",
                    "",
                    f"- Mode: `{report.mode}`",
                    f"- Trades: `{report.trade_count}`",
                    f"- Validation score: `{report.validation_score:.2f}`",
                    f"- Active regimes: `{report.active_regimes}`",
                    f"- Portfolio risk: `{report.portfolio_risk}`",
                    "",
                    "## Social Draft",
                    "",
                    report.social_post,
                ]
            ),
            encoding="utf-8",
        )
        return report

    @staticmethod
    def _symbol_attribution(executions) -> dict[str, dict[str, float | int]]:
        attribution: dict[str, dict[str, float | int]] = {}
        for execution in executions:
            current = attribution.setdefault(
                execution.symbol,
                {"trades": 0, "realized_pnl": 0.0, "unrealized_pnl": 0.0, "notional": 0.0},
            )
            current["trades"] += 1
            current["realized_pnl"] = round(float(current["realized_pnl"]) + execution.realized_pnl, 2)
            current["unrealized_pnl"] = round(float(current["unrealized_pnl"]) + execution.unrealized_pnl, 2)
            current["notional"] = round(float(current["notional"]) + execution.notional, 2)
        return attribution

    @staticmethod
    def _write_chart(chart_path: Path, equity_curve: list[float]) -> None:
        chart_path.parent.mkdir(parents=True, exist_ok=True)
        points = equity_curve if equity_curve else [0.0]
        plt.figure(figsize=(8, 4))
        plt.plot(range(1, len(points) + 1), points, color="#0F766E", linewidth=2)
        plt.title("Skadooch Equity Curve")
        plt.xlabel("Event")
        plt.ylabel("PnL")
        plt.tight_layout()
        plt.savefig(chart_path)
        plt.close()
