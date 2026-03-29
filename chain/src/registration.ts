export type AgentRegistrationInput = {
  name: string;
  walletAddress: `0x${string}`;
  apiBaseUrl: string;
  socialHandle?: string;
};

export function buildAgentRegistration(input: AgentRegistrationInput) {
  return {
    name: input.name,
    walletAddress: input.walletAddress,
    socialHandle: input.socialHandle ?? null,
    capabilities: [
      "backtest",
      "paper-cycle",
      "sandbox-cycle",
      "report-daily",
      "sync-reputation",
      "serve-api",
    ],
    endpoints: {
      health: `${input.apiBaseUrl}/health`,
      status: `${input.apiBaseUrl}/status`,
      reports: `${input.apiBaseUrl}/reports/latest`,
      artifacts: `${input.apiBaseUrl}/artifacts/{id}`,
    },
  };
}
