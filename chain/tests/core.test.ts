import { describe, expect, it } from "vitest";
import { buildAgentRegistration, buildTradeIntentTypedData, buildValidationArtifact, buildReputationSyncPayload } from "../src/index.js";

describe("chain helpers", () => {
  it("builds agent registration metadata", () => {
    const registration = buildAgentRegistration({
      name: "Skadooch",
      walletAddress: "0x23327E2aA97f97893D583A97BB997e458713276b",
      apiBaseUrl: "http://localhost:8000",
      socialHandle: "@bryan_llc14224",
    });

    expect(registration.name).toBe("Skadooch");
    expect(registration.walletAddress).toMatch(/^0x/);
    expect(registration.capabilities).toContain("sandbox-cycle");
  });

  it("builds typed trade intent payloads", () => {
    const typedData = buildTradeIntentTypedData({
      chainId: 84532,
      verifyingContract: "0x0000000000000000000000000000000000000001",
      trader: "0x23327E2aA97f97893D583A97BB997e458713276b",
      symbol: "BTCUSD",
      side: "buy",
      quantity: "0.1",
      limitPrice: "65000",
      riskBudgetBps: 2400,
      signalFamily: "trend",
      validationHash: "0xabc123",
      nonce: "1",
      deadline: 1_800_000_000,
    });

    expect(typedData.domain.chainId).toBe(84532);
    expect(typedData.message.side).toBe("buy");
    expect(typedData.message.riskBudgetBps).toBe(2400);
    expect(typedData.message.signalFamily).toBe("trend");
    expect(typedData.primaryType).toBe("TradeIntent");
  });

  it("builds validation and reputation payloads", () => {
    const artifact = buildValidationArtifact({
      artifactId: "artifact-1",
      intentId: "intent-1",
      score: 0.92,
      validator: "skadooch-risk-engine",
      symbol: "BTCUSD",
      regime: "bullish",
      targetWeightBps: 2200,
      riskChecks: {
        dailyLossStop: false,
        drawdownKillSwitch: false,
        cooldownActive: false,
      },
    });
    const reputation = buildReputationSyncPayload({
      agentId: "skadooch",
      pnl: 125.4,
      drawdown: 0.03,
      validationScore: artifact.score,
      validationCount: 8,
      sharpe: 1.72,
      winningDays: 5,
    });

    expect(artifact.artifactType).toBe("validation");
    expect(artifact.bundle.regime).toBe("bullish");
    expect(artifact.bundle.riskChecks.dailyLossStop).toBe(false);
    expect(reputation.validationScore).toBe(0.92);
    expect(reputation.pnl).toBe(125.4);
    expect(reputation.validationCount).toBe(8);
    expect(reputation.sharpe).toBe(1.72);
  });
});
