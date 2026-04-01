from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import mean, pstdev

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


def _profit_factor(executions) -> float | str:
    gross_profit = sum(execution.realized_pnl for execution in executions if execution.realized_pnl > 0)
    gross_loss = sum(abs(execution.realized_pnl) for execution in executions if execution.realized_pnl < 0)
    if gross_loss == 0:
        return round(gross_profit, 2) if gross_profit == 0 else "inf"
    return round(gross_profit / gross_loss, 2)


def _expectancy(executions) -> float:
    winning = [execution.realized_pnl for execution in executions if execution.realized_pnl > 0]
    losing = [abs(execution.realized_pnl) for execution in executions if execution.realized_pnl < 0]
    trades = len(winning) + len(losing)
    if trades == 0:
        return 0.0
    avg_win = sum(winning) / len(winning) if winning else 0.0
    avg_loss = sum(losing) / len(losing) if losing else 0.0
    win_rate = len(winning) / trades if trades else 0.0
    return round((win_rate * avg_win) - ((1 - win_rate) * avg_loss), 2)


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


def _calmar_ratio(curve: list[float]) -> float:
    if len(curve) < 2 or curve[0] <= 0:
        return 0.0
    drawdown = _max_drawdown(curve)
    if drawdown <= 0:
        return 0.0
    total_return = (curve[-1] / curve[0]) - 1
    return round(total_return / drawdown, 4)


def _social_engagement_score(*, trade_count: int, win_rate: float, validation_score: float) -> float:
    return round(min(100.0, (trade_count * 2.5) + (win_rate * 0.35) + (validation_score * 20.0)), 2)


class ReportBuilder:
    def __init__(self, ledger: LedgerStore, report_dir: Path) -> None:
        self.ledger = ledger
        self.report_dir = report_dir

    def build(self, mode: str) -> DailyReport:
        self.report_dir.mkdir(parents=True, exist_ok=True)
        executions = self.ledger.list_executions()
        artifacts = self.ledger.list_artifacts()
        cycles = self.ledger.list_cycles()
        latest_cycle = self.ledger.latest_cycle() or {}
        portfolio = self.ledger.load_portfolio_state() or {}

        daily_report = self._build_report(
            report_kind="daily",
            mode=mode,
            executions=executions,
            artifacts=artifacts,
            cycles=cycles,
            latest_cycle=latest_cycle,
            portfolio=portfolio,
        )
        intraday_report = self._build_report(
            report_kind="intraday",
            mode=mode,
            executions=executions[-25:],
            artifacts=artifacts[-25:],
            cycles=cycles[-120:],
            latest_cycle=latest_cycle,
            portfolio=portfolio,
        )

        latest_payload = {
            "generated_at": datetime.now(UTC).isoformat(),
            "daily": self._serialize_report(daily_report),
            "intraday": self._serialize_report(intraday_report),
        }
        (self.report_dir / "latest.json").write_text(json.dumps(latest_payload, indent=2), encoding="utf-8")
        (self.report_dir / "daily-latest.json").write_text(
            json.dumps(latest_payload["daily"], indent=2),
            encoding="utf-8",
        )
        (self.report_dir / "intraday-latest.json").write_text(
            json.dumps(latest_payload["intraday"], indent=2),
            encoding="utf-8",
        )
        (self.report_dir / "latest.md").write_text(self._markdown(daily_report, intraday_report), encoding="utf-8")
        return daily_report

    def _build_report(
        self,
        *,
        report_kind: str,
        mode: str,
        executions,
        artifacts,
        cycles,
        latest_cycle: dict,
        portfolio: dict,
    ) -> DailyReport:
        realized = round(sum(item.realized_pnl for item in executions), 2)
        unrealized = round(
            sum(position.get("unrealized_pnl", 0.0) for position in latest_cycle.get("open_positions", [])),
            2,
        )
        fees_paid = round(sum(item.fee_paid for item in executions), 2)
        slippage_paid = round(sum(item.slippage_paid for item in executions), 2)
        expectancy = _expectancy(executions)
        equity_curve = [cycle.get("equity", 0.0) for cycle in cycles if cycle.get("equity") is not None]
        exposure_pct = round(
            sum(position.get("exposure_pct", 0.0) for position in latest_cycle.get("open_positions", [])),
            4,
        )
        validation_scores = [
            artifact.payload.get("validation_score", 0.0)
            for artifact in artifacts
            if artifact.artifact_type == "validation"
        ]
        validation_score = round(sum(validation_scores) / len(validation_scores), 4) if validation_scores else 0.0
        symbol_attribution = self._symbol_attribution(executions, latest_cycle.get("open_positions", []))
        winners = [execution for execution in executions if execution.realized_pnl > 0]
        win_rate = round((len(winners) / len(executions) * 100), 1) if executions else 0.0
        profit_factor = _profit_factor(executions)
        sharpe_ratio = _sharpe_ratio(equity_curve)
        sortino_ratio = _sortino_ratio(equity_curve)
        calmar_ratio = _calmar_ratio(equity_curve)
        social_engagement_score = _social_engagement_score(
            trade_count=len(executions),
            win_rate=win_rate,
            validation_score=validation_score,
        )

        chart_path = self.report_dir / f"{report_kind}_equity_curve.png"
        self._write_chart(chart_path, equity_curve)
        report_path = self.report_dir / f"{report_kind}-latest.json"
        goal_progress = portfolio.get("goal", {})
        active_targets = latest_cycle.get("targets", [])
        target_summary = ", ".join(
            f"{target['symbol']}:{target['target_weight']:.2f}" for target in active_targets
        ) if active_targets else "no active targets"
        social_posts = {
            "twitter_performance": (
                f"📊 Skadooch {report_kind.upper()} Update\n\n"
                f"{'🟢' if realized >= 0 else '🔴'} P&L: ${realized:+,.2f}\n"
                f"📈 Win Rate: {win_rate:.1f}%\n"
                f"⚡ Sharpe: {sharpe_ratio:.2f}\n"
                f"🛡️ Max DD: {_max_drawdown(equity_curve):.1%}\n"
                f"🔄 Trades: {len(executions)}\n\n"
                f"#AITrading #Skadooch @krakenfx @lablabai"
            ),
            "twitter_engineering": (
                f"🔧 Building in public: Skadooch AI Agent\n\n"
                f"• Multi-regime detection (6 states)\n"
                f"• Confluence scoring (2+ indicators)\n"
                f"• Profit-lock ratchet (2R→BE, 3R→lock 50%)\n"
                f"• Graduated drawdown response\n\n"
                f"Cycles run: {latest_cycle.get('runtime', {}).get('cycle_count', 0)}\n"
                f"Active targets: {target_summary}\n\n"
                f"#BuildInPublic #AITrading @krakenfx @lablabai"
            ),
            "twitter_daily": (
                f"📅 Day Recap | Skadooch AI Trading Agent\n\n"
                f"💰 Realized: ${realized:+,.2f}\n"
                f"📊 Unrealized: ${unrealized:+,.2f}\n"
                f"💸 Fees: ${fees_paid:.2f} | Slippage: ${slippage_paid:.2f}\n"
                f"🎯 Goal: ${goal_progress.get('remaining_to_goal', 0.0):,.0f} remaining\n\n"
                f"Autonomous 24/7 trading on @krakenfx 🤖\n"
                f"#AITrading #Crypto #Skadooch @lablabai"
            ),
            "engineering": (
                f"Skadooch {report_kind} build-in-public update: runtime={latest_cycle.get('runtime', {}).get('runtime_health', 'idle')}, "
                f"cycle_count={latest_cycle.get('runtime', {}).get('cycle_count', 0)}, targets={target_summary}."
            ),
            "performance": (
                f"Skadooch {report_kind} market update: realized={realized:.2f}, unrealized={unrealized:.2f}, "
                f"fees={fees_paid:.2f}, slippage={slippage_paid:.2f}, remaining_to_goal={goal_progress.get('remaining_to_goal', 0.0)}."
            ),
        }

        report = DailyReport(
            date=date.today().isoformat(),
            mode=mode,
            report_kind=report_kind,
            total_realized_pnl=realized,
            total_unrealized_pnl=unrealized,
            expectancy=expectancy,
            win_rate=win_rate,
            profit_factor=profit_factor,
            exposure_pct=exposure_pct,
            fees_paid=fees_paid,
            slippage_paid=slippage_paid,
            trade_count=len(executions),
            max_drawdown=_max_drawdown(equity_curve),
            validation_score=validation_score,
            report_path=str(report_path),
            chart_path=str(chart_path),
            social_post=social_posts["performance"],
            goal_progress=goal_progress,
            social_posts=social_posts,
            artifacts=[artifact.artifact_id for artifact in artifacts],
            symbol_attribution=symbol_attribution,
            portfolio_risk=latest_cycle.get("risk_state", {}),
            active_regimes=latest_cycle.get("regimes", {}),
            sharpe_ratio=sharpe_ratio,
            sortino_ratio=sortino_ratio,
            calmar_ratio=calmar_ratio,
            social_engagement_score=social_engagement_score,
        )
        report_path.write_text(json.dumps(self._serialize_report(report), indent=2), encoding="utf-8")
        return report

    @staticmethod
    def _serialize_report(report: DailyReport) -> dict:
        return asdict(report)

    @staticmethod
    def _symbol_attribution(executions, open_positions) -> dict[str, dict[str, float | int]]:
        attribution: dict[str, dict[str, float | int]] = {}
        for execution in executions:
            current = attribution.setdefault(
                execution.symbol,
                {
                    "trades": 0,
                    "realized_pnl": 0.0,
                    "unrealized_pnl": 0.0,
                    "notional": 0.0,
                    "fees_paid": 0.0,
                    "slippage_paid": 0.0,
                },
            )
            current["trades"] += 1
            current["realized_pnl"] = round(float(current["realized_pnl"]) + execution.realized_pnl, 2)
            current["notional"] = round(float(current["notional"]) + execution.notional, 2)
            current["fees_paid"] = round(float(current["fees_paid"]) + execution.fee_paid, 2)
            current["slippage_paid"] = round(float(current["slippage_paid"]) + execution.slippage_paid, 2)

        for position in open_positions:
            current = attribution.setdefault(
                position["symbol"],
                {
                    "trades": 0,
                    "realized_pnl": 0.0,
                    "unrealized_pnl": 0.0,
                    "notional": 0.0,
                    "fees_paid": 0.0,
                    "slippage_paid": 0.0,
                },
            )
            current["unrealized_pnl"] = round(float(position.get("unrealized_pnl", 0.0)), 2)
        return attribution

    @staticmethod
    def _write_chart(chart_path: Path, equity_curve: list[float]) -> None:
        chart_path.parent.mkdir(parents=True, exist_ok=True)
        points = equity_curve if equity_curve else [0.0]
        plt.figure(figsize=(8, 4))
        plt.plot(range(1, len(points) + 1), points, color="#0F766E", linewidth=2)
        plt.title("Skadooch Equity Curve")
        plt.xlabel("Cycle")
        plt.ylabel("Equity")
        plt.tight_layout()
        plt.savefig(chart_path)
        plt.close()

    @staticmethod
    def _markdown(daily_report: DailyReport, intraday_report: DailyReport) -> str:
        return "\n".join(
            [
                f"# Skadooch Reports ({daily_report.date})",
                "",
                "## Daily",
                "",
                f"- Realized PnL: `{daily_report.total_realized_pnl}`",
                f"- Unrealized PnL: `{daily_report.total_unrealized_pnl}`",
                f"- Win rate: `{daily_report.win_rate}`",
                f"- Profit factor: `{daily_report.profit_factor}`",
                f"- Remaining to goal: `{daily_report.goal_progress.get('remaining_to_goal', 0.0)}`",
                "",
                "## Intraday",
                "",
                f"- Trades: `{intraday_report.trade_count}`",
                f"- Expectancy: `{intraday_report.expectancy}`",
                f"- Validation score: `{intraday_report.validation_score}`",
                "",
                "## Social Drafts",
                "",
                intraday_report.social_posts.get("engineering", ""),
                "",
                daily_report.social_posts.get("performance", ""),
            ]
        )
