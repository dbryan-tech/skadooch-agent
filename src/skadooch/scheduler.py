"""Autonomous trading scheduler with PRISM sentiment, AI signals, and Kraken CLI paper trading."""

from __future__ import annotations

import json
import logging
import signal
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from skadooch.data.kraken import KrakenCliClient
from skadooch.data.live_feed import LiveMarketFeed
from skadooch.data.ws_feed import KrakenWebSocketFeed
from skadooch.execution.live import KrakenLiveExecutor
from skadooch.execution.paper import InMemoryPaperBroker
from skadooch.execution.sandbox import SandboxExecutor
from skadooch.ledger.store import LedgerStore
from skadooch.pipeline import PipelineConfig, TradingPipeline, reset_mt5_session
from skadooch.risk.engine import RiskConfig
from skadooch.strategy.engine import StrategyConfig

logger = logging.getLogger("skadooch.scheduler")

# --- MAXIMUM LIQUID PAIRS ON KRAKEN ---
ALL_KRAKEN_USD_PAIRS = [
    # Tier 1 — ultra-liquid, tightest spreads
    "BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD",
    # Tier 2 — high liquidity, good volatility
    "AVAXUSD", "LINKUSD", "DOTUSD", "ADAUSD",
    # Tier 3 — decent liquidity for diversification
    "MATICUSD", "ATOMUSD", "LTCUSD", "UNIUSD",
]


@dataclass(slots=True)
class SchedulerConfig:
    mode: str = "paper"
    cycle_interval_seconds: int = 10  # COMPETITION: very fast scanning
    symbols: list[str] = field(default_factory=lambda: list(ALL_KRAKEN_USD_PAIRS))
    starting_cash: float = 50_000.0
    profit_target: float = 1_000_000.0  # $1M target
    artifact_dir: Path = Path("artifacts")
    report_dir: Path = Path("reports")
    log_file: Path | None = None
    regime_interval_minutes: int = 5
    execution_interval_minutes: int = 1
    regime_window_size: int = 288
    execution_window_size: int = 288
    use_kraken_paper: bool = True  # DEFAULT: use Kraken CLI paper trading
    openrouter_api_key: str | None = None  # OpenRouter API key for AI signals
    mt5_login: int | None = None
    mt5_password: str | None = None
    mt5_server: str | None = None
    news_api_key: str | None = None


class AutonomousScheduler:
    """Runs the trading agent in a continuous loop with sentiment + AI signals."""

    def __init__(
        self,
        config: SchedulerConfig,
        strategy_config: StrategyConfig,
        risk_config: RiskConfig,
        kraken_client: KrakenCliClient,
        ledger: LedgerStore,
        sandbox_executor: SandboxExecutor | None = None,
        prism_client=None,
    ) -> None:
        self.config = config
        self.ledger = ledger
        self.prism_client = prism_client
        self.kraken_client = kraken_client
        self._sentiment_cache: dict = {}
        self._sentiment_refresh_cycles = 20
        self._mt5_preflight_status: dict[str, object] = {}

        # Start WebSocket feed for sub-second price updates (Kraken only)
        self.ws_feed = None
        
        # --- MT5 or Kraken Setup ---
        if config.mode.startswith("mt5"):
            from skadooch.data.mt5 import MT5Client, MT5MarketFeed
            from skadooch.execution.mt5 import MT5Executor
            
            self._mt5_client = MT5Client(
                login=config.mt5_login,
                password=config.mt5_password,
                server=config.mt5_server,
            )
            self.feed = MT5MarketFeed(
                client=self._mt5_client,
                symbols=config.symbols,
                regime_window_size=config.regime_window_size,
                execution_window_size=config.execution_window_size,
                regime_interval_minutes=config.regime_interval_minutes,
                execution_interval_minutes=config.execution_interval_minutes,
            )
            execution_broker = MT5Executor(client=self._mt5_client, mode=config.mode)
            self.kraken_executor = None # Not used
        else:
            self.ws_feed = KrakenWebSocketFeed(symbols=config.symbols)
            self.feed = LiveMarketFeed(
                client=kraken_client,
                symbols=config.symbols,
                regime_window_size=config.regime_window_size,
                execution_window_size=config.execution_window_size,
                regime_interval_minutes=config.regime_interval_minutes,
                execution_interval_minutes=config.execution_interval_minutes,
                ws_feed=self.ws_feed,
            )
            self.kraken_executor = KrakenLiveExecutor(
                client=kraken_client,
                mode="live" if config.mode == "live" else "paper",
                fee_rate=0.0012,  # Maker limit order fee
            )

            # Use Kraken CLI paper trading by default
            if config.use_kraken_paper and config.mode == "paper":
                execution_broker = self.kraken_executor
            elif config.mode == "live":
                execution_broker = self.kraken_executor
            else:
                execution_broker = InMemoryPaperBroker()
                
        # --- News Feed Setup ---
        from skadooch.data.news import NewsFetcher
        from skadooch.config import Settings
        
        dummy_settings = Settings(news_api_key=config.news_api_key)
        self._news_fetcher = NewsFetcher(settings=dummy_settings)
        self._news_data_cache: dict[str, list[dict]] = {}

        self.pipeline = TradingPipeline(
            config=PipelineConfig(
                report_dir=config.report_dir,
                artifact_dir=config.artifact_dir,
                starting_cash=config.starting_cash,
                profit_target=config.profit_target,
            ),
            strategy_config=strategy_config,
            risk_config=risk_config,
            ledger=ledger,
            paper_broker=execution_broker,
            sandbox_executor=sandbox_executor
            or SandboxExecutor(
                wallet_address="0x0000000000000000000000000000000000000000",
                artifact_dir=config.artifact_dir,
                chain_id=84532,
                risk_router_address="0x0000000000000000000000000000000000000000",
            ),
        )

        # --- AI Signal Engine (OpenRouter) ---
        self._ai_engine = None
        if config.openrouter_api_key:
            try:
                from skadooch.strategy.ai_signals import AISignalEngine
                self._ai_engine = AISignalEngine(
                    api_key=config.openrouter_api_key,
                    refresh_interval_seconds=120.0,
                )
                logger.info("✅ AI Signal Engine initialized (OpenRouter)")
            except Exception as exc:
                logger.warning("AI Signal Engine init failed: %s", exc)

        self._running = False
        self._cycle_count = 0
        self._start_time: datetime | None = None
        self._broker_state_synced = False
        self._current_interval = config.cycle_interval_seconds
        self._last_tune_time = time.monotonic()
        self._tune_interval_hours = 4.0

    def _initialize_mt5_runtime(self) -> None:
        if not self.config.mode.startswith("mt5"):
            return

        status = self._mt5_client.preflight(self.config.symbols)
        self._mt5_preflight_status = status
        active_symbols = list(status.get("active_symbols", []))
        if active_symbols:
            self.config.symbols = active_symbols
            if hasattr(self.feed, "symbols"):
                self.feed.symbols = list(active_symbols)

        if not status.get("can_trade", False):
            reasons = ", ".join(status.get("reasons", [])) or "MT5 preflight failed"
            raise RuntimeError(reasons)

        self.pipeline.paper_broker.initialize()
        broker_status = self.pipeline.paper_broker.get_portfolio_status()
        reset_mt5_session(
            ledger=self.ledger,
            config=self.pipeline.config,
            broker_status=broker_status,
            archive_dir=self.config.artifact_dir / "archives",
        )

        market = self.feed.fetch_all()
        if not market:
            raise RuntimeError("unable to seed MT5 session: no market data available")

        synced = self.pipeline.sync_broker_state(broker_status, market)
        broker_positions = broker_status.get("positions", {}) if isinstance(broker_status.get("positions"), dict) else {}
        synced_positions = {
            symbol: round(float(quantity or 0.0), 6)
            for symbol, quantity in synced.positions.items()
            if abs(float(quantity or 0.0)) > 0
        }
        normalized_broker_positions = {
            symbol: round(float(quantity or 0.0), 6)
            for symbol, quantity in broker_positions.items()
            if abs(float(quantity or 0.0)) > 0
        }
        if synced_positions != normalized_broker_positions:
            raise RuntimeError("broker and ledger disagree on open positions after MT5 sync")

        self._broker_state_synced = True
        logger.info("MT5 integration initialized: %s", ", ".join(self.config.symbols))

    def _run_optimizer_bg(self) -> None:
        try:
            logger.info("Starting background auto-tuning...")
            market = self.feed.fetch_all()
            if market:
                from skadooch.learning.tuning import run_optimizer
                from skadooch.strategy.engine import StrategyEngine
                from skadooch.risk.engine import RiskEngine
                
                best_strat, best_risk = run_optimizer(market, initial_cash=self.config.starting_cash)
                self.pipeline.strategy_config = best_strat
                self.pipeline.risk_config = best_risk
                self.pipeline.strategy = StrategyEngine(best_strat)
                self.pipeline.risk = RiskEngine(best_risk)
                logger.info("Auto-tuning complete. Live configuration updated.")
        except Exception as exc:
            logger.error("Background tuning failed: %s", exc)

    def run(self) -> None:
        self._running = True
        self._start_time = datetime.now(UTC)
        signal.signal(signal.SIGINT, self._shutdown_handler)
        signal.signal(signal.SIGTERM, self._shutdown_handler)

        logger.info("=" * 60)
        logger.info("🚀 SKADOOCH AUTONOMOUS TRADER v3.0 — COMPETITION MODE")
        logger.info("mode=%s cycle=%ds symbols=%d cash=$%.2f target=$%.2f",
                     self.config.mode, self.config.cycle_interval_seconds,
                     len(self.config.symbols),
                     self.config.starting_cash, self.config.profit_target)
        logger.info("prism=%s ai_signals=%s kraken_paper=%s ws_feed=enabled",
                     self.prism_client is not None,
                     self._ai_engine is not None,
                     self.config.use_kraken_paper)
        logger.info("symbols: %s", ", ".join(self.config.symbols))
        logger.info("=" * 60)

        # Start WebSocket real-time feed if Kraken
        if self.ws_feed:
            try:
                self.ws_feed.start()
                logger.info("✅ WebSocket real-time feed started")
            except Exception as exc:
                logger.warning("WebSocket feed failed to start: %s (continuing without)", exc)

        # Initialize Kraken paper trading session
        if not self.config.mode.startswith("mt5") and self.config.use_kraken_paper and self.config.mode == "paper":
            try:
                self.kraken_executor.initialize(starting_balance=self.config.starting_cash)
                logger.info("✅ Kraken CLI paper trading initialized with $%.2f", self.config.starting_cash)
            except Exception as exc:
                logger.warning("Kraken paper init: %s (continuing with internal broker)", exc)

        if self.config.mode.startswith("mt5"):
            self._initialize_mt5_runtime()

        # Initialize MT5 session
        if self.config.mode.startswith("mt5"):
            try:
                self.pipeline.paper_broker.initialize()
                logger.info("✅ MT5 integration initialized")
            except Exception as exc:
                logger.warning("MT5 init failed: %s", exc)

        while self._running:
            cycle_start = time.monotonic()
            self._cycle_count += 1
            try:
                self._run_cycle()
            except Exception as exc:
                logger.error("cycle %d failed: %s", self._cycle_count, exc, exc_info=True)

            elapsed = time.monotonic() - cycle_start
            sleep_time = max(0, self._current_interval - elapsed)
            end_sleep = time.monotonic() + sleep_time
            while time.monotonic() < end_sleep and self._running:
                time.sleep(min(2.0, end_sleep - time.monotonic()))
                
            if time.monotonic() - self._last_tune_time > self._tune_interval_hours * 3600:
                self._last_tune_time = time.monotonic()
                threading.Thread(target=self._run_optimizer_bg, daemon=True).start()

        logger.info("=" * 60)
        logger.info("SKADOOCH SHUTDOWN COMPLETE")
        logger.info("total_cycles=%d", self._cycle_count)
        if self._start_time:
            logger.info("runtime_minutes=%.1f", (datetime.now(UTC) - self._start_time).total_seconds() / 60)
        logger.info("=" * 60)

        try:
            self.ws_feed.stop()
        except Exception:
            pass

    def _run_cycle(self) -> None:
        self._check_control_file()

        # Fetch PRISM sentiment periodically
        if self.prism_client and self._cycle_count % self._sentiment_refresh_cycles == 1:
            self._refresh_sentiment()

        market = self.feed.fetch_all()
        if not market:
            logger.warning("no market data available, skipping cycle")
            return

        should_sync_broker = (
            self.pipeline.paper_broker is not None
            and (self.config.mode.startswith("mt5") or not self._broker_state_synced)
        )
        if should_sync_broker:
            try:
                broker_state = self.pipeline.paper_broker.get_portfolio_status()
                if broker_state:
                    self.pipeline.sync_broker_state(broker_state, market)
                    logger.info("broker portfolio state synchronized")
            except Exception as exc:
                logger.warning("Kraken portfolio sync failed: %s", exc)
            finally:
                self._broker_state_synced = True

        # --- News Feed Updates ---
        if self._cycle_count % self._sentiment_refresh_cycles == 1:
            for symbol in market:
                if symbol not in ["BTCUSD", "ETHUSD", "SOLUSD"]: # Focus news on trad-fi markets
                    try:
                        self._news_data_cache[symbol] = self._news_fetcher.fetch_latest_headlines(symbol)
                    except Exception as e:
                        logger.warning("News fetch failed for %s: %s", symbol, e)
                        
        # --- AI Signal Evaluation (every 2 minutes, cached) ---
        if self._ai_engine and self._cycle_count % 6 == 1:
            self._refresh_ai_signals(market)

        if self.config.mode == "sandbox":
            cycle = self.pipeline.run_sandbox_cycle(market, sentiment_data=self._sentiment_cache or None)
        elif self.config.mode == "live":
            self.kraken_executor.refresh_dead_man_switch()
            cycle = self.pipeline.run_live_cycle(market, sentiment_data=self._sentiment_cache or None)
        else:
            cycle = self.pipeline.run_paper_cycle(market, sentiment_data=self._sentiment_cache or None)

        # Adaptive Polling — faster when active
        has_positions = bool(cycle.open_positions)
        has_executions = bool(cycle.executions)
        has_high_score_signals = any(sig.score > 0.40 for sig in cycle.ranked_signals)
        is_active = has_positions or has_executions or has_high_score_signals
        self._current_interval = 2 if is_active else self.config.cycle_interval_seconds

        # Enhanced logging
        positions_count = len(cycle.open_positions) if cycle.open_positions else 0
        executions_count = len(cycle.executions) if cycle.executions else 0
        remaining = cycle.goal.get("remaining_to_goal", 0.0)

        logger.info(
            "💰 Portfolio: equity=$%.2f pnl=$%.2f dd=%.2f%%",
            cycle.equity,
            cycle.total_pnl,
            cycle.risk_state.drawdown * 100,
        )

        if self._sentiment_cache:
            fg = self._sentiment_cache.get("fear_greed", {})
            logger.info(
                "   🧠 Sentiment: F&G=%s (%s)",
                fg.get("value", "?"), fg.get("classification", "unknown"),
            )

        # Log every signal during supervision (ensures visibility)
        for sig in cycle.ranked_signals:
            if sig.accepted or sig.score > 0.01:
                logger.info(
                    "   %s: regime=%s action=%s score=%.2f style=%s %s",
                    sig.symbol, sig.regime, sig.action, sig.score, sig.style,
                    f"REJECTED:{sig.reject_reason}" if sig.reject_reason else "✅ ACCEPTED"
                )

        for ex in (cycle.executions or []):
            logger.info(
                "   🔥 EXECUTED: %s %s qty=%.6f @ $%.2f notional=$%.2f pnl=$%.2f",
                ex.side.upper(), ex.symbol, ex.quantity, ex.fill_price, ex.notional, ex.realized_pnl
            )

        logger.info(
            "cycle=%d pnl=$%.2f equity=$%.2f positions=%d executions=%d remaining=$%.2f health=%s interval=%ds",
            self._cycle_count, cycle.total_pnl, cycle.equity, positions_count, executions_count,
            remaining, cycle.runtime.runtime_health if cycle.runtime else "unknown",
            self._current_interval,
        )

    def _refresh_ai_signals(self, market: dict) -> None:
        """Query AI model for signal quality assessment."""
        if not self._ai_engine:
            return
        try:
            # Build market context for AI
            from skadooch.strategy.engine import StrategyEngine
            strategy = self.pipeline.strategy
            try:
                strategy_output = strategy.evaluate_market(market, memory=None, sentiment_data=self._sentiment_cache or None)
            except ValueError:
                return

            ai_context = {}
            for symbol, feature in strategy_output.feature_vectors.items():
                bb_range = max(feature.bb_upper - feature.bb_lower, 1e-9)
                ai_context[symbol] = {
                    "price": feature.latest_price,
                    "rsi": feature.rsi,
                    "macd_histogram": feature.macd_histogram,
                    "adx": feature.adx,
                    "bb_position": (feature.latest_price - feature.bb_lower) / bb_range,
                    "heikin_ashi_bias": feature.heikin_ashi_bias,
                    "volume_surge": feature.volume_surge,
                    "order_book_imbalance": feature.order_book_imbalance,
                    "trend_quality": feature.trend_quality,
                    "atr_pct": feature.atr_pct,
                    "regime": strategy_output.regimes[symbol].regime,
                    "entry_trigger": feature.entry_trigger,
                    "technical_action": strategy_output.signals[symbol].action,
                    "technical_score": strategy_output.signals[symbol].score,
                }
            
            fg = self._sentiment_cache.get("fear_greed", {})
            ai_context["_fear_greed"] = fg.get("value", 50)
            ai_context["_sentiment_trend"] = fg.get("classification", "neutral")

            results = self._ai_engine.evaluate(ai_context, news_data=self._news_data_cache)
            
            # Store AI results in sentiment cache for pipeline access
            self._sentiment_cache["ai_signals"] = {
                symbol: {
                    "direction": r.direction,
                    "confidence": r.confidence,
                    "agrees": r.ai_agrees_with_technical,
                }
                for symbol, r in results.items()
            }
            logger.info("🤖 AI signals refreshed: %d symbols analysed", len(results))
        except Exception as exc:
            logger.warning("AI signal refresh failed: %s", exc)

    def _refresh_sentiment(self) -> None:
        try:
            fear_greed = self.prism_client.get_fear_greed_index()
            self._sentiment_cache["fear_greed"] = fear_greed
            logger.info(
                "🧠 Sentiment refreshed: F&G=%s (%s)",
                fear_greed.get("value", "?"),
                fear_greed.get("classification", "unknown"),
            )
        except Exception as exc:
            logger.warning("PRISM sentiment fetch failed: %s", exc)

        try:
            market_sentiment = self.prism_client.get_market_sentiment()
            self._sentiment_cache["market"] = market_sentiment
        except Exception as exc:
            logger.warning("PRISM market sentiment failed: %s", exc)

    def _shutdown_handler(self, signum: int, frame) -> None:
        logger.info("shutdown signal received (signal=%d), finishing current cycle", signum)
        self._running = False

    def _check_control_file(self) -> None:
        control_path = self.config.artifact_dir / "control.json"
        if not control_path.exists():
            return
        try:
            controls = json.loads(control_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return

        changed = False

        if controls.get("flatten"):
            logger.warning("⚠️ CONTROL: Emergency flatten triggered via API")
            try:
                market = self.feed.fetch_all()
                if market:
                    results = self.pipeline.emergency_flatten(market, mode=self.config.mode)
                    logger.warning("Emergency flatten complete: %d positions closed", len(results))
            except Exception as exc:
                logger.error("Emergency flatten failed: %s", exc)
            controls["flatten"] = False
            changed = True

        if controls.get("kill_switch"):
            logger.warning("⚠️ CONTROL: Kill switch ACTIVE — trading paused")
            self._running = False
            controls["kill_switch"] = False
            changed = True

        if changed:
            try:
                control_path.write_text(json.dumps(controls), encoding="utf-8")
            except OSError as exc:
                logger.error("Failed to update control file: %s", exc)
