export type ReputationSyncInput = {
  agentId: string;
  pnl: number;
  drawdown: number;
  validationScore: number;
  validationCount: number;
  sharpe: number;
  winningDays: number;
};

export function buildReputationSyncPayload(input: ReputationSyncInput) {
  return {
    agentId: input.agentId,
    pnl: input.pnl,
    drawdown: input.drawdown,
    validationScore: input.validationScore,
    validationCount: input.validationCount,
    sharpe: input.sharpe,
    winningDays: input.winningDays,
  };
}
