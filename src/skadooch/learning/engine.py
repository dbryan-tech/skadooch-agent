from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from skadooch.ledger.store import LedgerStore
from skadooch.schemas.models import ExecutionResult


@dataclass(slots=True)
class SymbolLearningProfile:
    symbol: str
    win_rate: float = 0.5
    profit_factor: float = 1.0
    total_trades: int = 0
    confidence_multiplier: float = 1.0
    avg_win_bps: float = 0.0
    avg_loss_bps: float = 0.0


@dataclass(slots=True)
class LearningMemory:
    timestamp: datetime
    symbols: dict[str, SymbolLearningProfile] = field(default_factory=dict)
    global_win_rate: float = 0.5
    recent_pnl: float = 0.0
    memory_span_hours: float = 24.0


class LearningEngine:
    def __init__(self, ledger: LedgerStore, memory_span_hours: float = 24.0) -> None:
        self.ledger = ledger
        self.memory_span_hours = memory_span_hours
        self.memory = LearningMemory(timestamp=datetime.now(UTC), memory_span_hours=memory_span_hours)

    def update(self) -> LearningMemory:
        now = datetime.now(UTC)
        cutoff = now - timedelta(hours=self.memory_span_hours)
        
        # Load recent executions (exits: sells for longs, buys for short covers)
        all_executions = self.ledger.list_executions()
        recent_exits = [
            ex for ex in all_executions
            if ex.timestamp >= cutoff and ex.realized_pnl != 0.0
        ]
        
        self.memory.timestamp = now
        self.memory.recent_pnl = sum(ex.realized_pnl for ex in recent_exits)
        
        if not recent_exits:
            return self.memory

        # Calculate global win rate
        winning_exits = [ex for ex in recent_exits if ex.realized_pnl > 0]
        self.memory.global_win_rate = len(winning_exits) / len(recent_exits)

        # Build symbol profiles
        symbol_map: dict[str, list[ExecutionResult]] = {}
        for ex in recent_exits:
            symbol_map.setdefault(ex.symbol, []).append(ex)

        for symbol, executions in symbol_map.items():
            wins = [ex for ex in executions if ex.realized_pnl > 0]
            losses = [ex for ex in executions if ex.realized_pnl <= 0]
            
            win_rate = len(wins) / len(executions)
            gross_profit = sum(ex.realized_pnl for ex in wins)
            gross_loss = sum(abs(ex.realized_pnl) for ex in losses)
            
            profit_factor = 99.0 if gross_loss == 0 else gross_profit / gross_loss
            
            # Calculate bps (approximation based on fill_price)
            win_bps_list = [(ex.realized_pnl / (ex.fill_price * ex.quantity)) * 10000 for ex in wins if ex.fill_price and ex.quantity]
            loss_bps_list = [(ex.realized_pnl / (ex.fill_price * ex.quantity)) * 10000 for ex in losses if ex.fill_price and ex.quantity]
            
            avg_win_bps = sum(win_bps_list) / len(win_bps_list) if win_bps_list else 0.0
            avg_loss_bps = sum(loss_bps_list) / len(loss_bps_list) if loss_bps_list else 0.0

            # Confidence Multiplier logic for Scalping
            # Base multiplier starts at 1.0. 
            # If win_rate > 55%, boost up to 1.30 max. 
            # If win_rate < 45%, penalize down to 0.70 min.
            # Scale it based on total trades to ensure statistical significance.
            significance = min(len(executions) / 10.0, 1.0) # max confidence at 10 trades
            ideal_win_rate = 0.50
            win_diff = win_rate - ideal_win_rate
            raw_multiplier = 1.0 + (win_diff * 2.0) # 60% win rate -> 1.0 + (0.10 * 2) = 1.20
            
            confidence_multiplier = 1.0 + ((raw_multiplier - 1.0) * significance)
            confidence_multiplier = max(0.70, min(1.30, confidence_multiplier))

            self.memory.symbols[symbol] = SymbolLearningProfile(
                symbol=symbol,
                win_rate=win_rate,
                profit_factor=profit_factor,
                total_trades=len(executions),
                confidence_multiplier=confidence_multiplier,
                avg_win_bps=avg_win_bps,
                avg_loss_bps=avg_loss_bps
            )

        return self.memory

    def get_memory(self) -> LearningMemory:
        return self.memory
