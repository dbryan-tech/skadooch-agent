export type ValidationArtifactInput = {
  artifactId: string;
  intentId: string;
  score: number;
  validator: string;
  symbol: string;
  regime: string;
  targetWeightBps: number;
  riskChecks: {
    dailyLossStop: boolean;
    drawdownKillSwitch: boolean;
    cooldownActive: boolean;
  };
};

export function buildValidationArtifact(input: ValidationArtifactInput) {
  return {
    artifactId: input.artifactId,
    artifactType: "validation",
    intentId: input.intentId,
    score: input.score,
    validator: input.validator,
    bundle: {
      symbol: input.symbol,
      regime: input.regime,
      targetWeightBps: input.targetWeightBps,
      riskChecks: input.riskChecks,
    },
  };
}
