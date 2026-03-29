export type TradeIntentInput = {
  chainId: number;
  verifyingContract: `0x${string}`;
  trader: `0x${string}`;
  symbol: string;
  side: "buy" | "sell";
  quantity: string;
  limitPrice: string;
  riskBudgetBps: number;
  signalFamily: string;
  validationHash: string;
  nonce: string;
  deadline: number;
};

export function buildTradeIntentTypedData(input: TradeIntentInput) {
  return {
    domain: {
      name: "SkadoochRiskRouter",
      version: "1",
      chainId: input.chainId,
      verifyingContract: input.verifyingContract,
    },
    primaryType: "TradeIntent",
    types: {
      TradeIntent: [
        { name: "trader", type: "address" },
        { name: "symbol", type: "string" },
        { name: "side", type: "string" },
        { name: "quantity", type: "string" },
        { name: "limitPrice", type: "string" },
        { name: "riskBudgetBps", type: "uint256" },
        { name: "signalFamily", type: "string" },
        { name: "validationHash", type: "string" },
        { name: "nonce", type: "uint256" },
        { name: "deadline", type: "uint256" },
      ],
    },
    message: {
      trader: input.trader,
      symbol: input.symbol,
      side: input.side,
      quantity: input.quantity,
      limitPrice: input.limitPrice,
      riskBudgetBps: input.riskBudgetBps,
      signalFamily: input.signalFamily,
      validationHash: input.validationHash,
      nonce: input.nonce,
      deadline: input.deadline,
    },
  };
}
