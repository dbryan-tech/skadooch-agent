"""ERC-8004 EIP-712 Signature generation.

Creates cryptographic proof of agent identity and intent per the hackathon specs.
"""

from __future__ import annotations

import logging
from typing import Any

from eth_account import Account
from eth_account.messages import encode_typed_data

logger = logging.getLogger("skadooch.chain.signer")


class Erc8004Signer:
    def __init__(self, private_key: str | None = None) -> None:
        """Initialize the signer with a private key. If none provided, generates a new random one."""
        if not private_key or not private_key.startswith("0x"):
            # For demonstration and local testing, generate a random burner wallet
            # In production, the user should provide their funding wallet private key securely
            self._account = Account.create()
            logger.warning(
                "No valid private key provided. Generated a NEW random wallet: %s. "
                "WARNING: This wallet has no funds. Update .env with SKADOOCH_PRIVATE_KEY for live use.",
                self._account.address,
            )
        else:
            self._account = Account.from_key(private_key)
            logger.info("Signer initialized with wallet: %s", self._account.address)

    @property
    def address(self) -> str:
        return self._account.address

    @property
    def private_key(self) -> str:
        # Hex encoded starting with 0x
        return "0x" + self._account.key.hex()

    def sign_trade_intent(
        self,
        chain_id: int,
        verifying_contract: str,
        symbol: str,
        side: str,
        quantity: str,
        limit_price: str,
        risk_budget_bps: int,
        signal_family: str,
        validation_hash: str,
        nonce: int,
        deadline: int,
    ) -> dict[str, Any]:
        """Generate EIP-712 signature for a Trade Intent."""
        domain = {
            "name": "SkadoochRiskRouter",
            "version": "1",
            "chainId": chain_id,
            "verifyingContract": verifying_contract,
        }

        types = {
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
            "TradeIntent": [
                {"name": "trader", "type": "address"},
                {"name": "symbol", "type": "string"},
                {"name": "side", "type": "string"},
                {"name": "quantity", "type": "string"},
                {"name": "limitPrice", "type": "string"},
                {"name": "riskBudgetBps", "type": "uint256"},
                {"name": "signalFamily", "type": "string"},
                {"name": "validationHash", "type": "string"},
                {"name": "nonce", "type": "uint256"},
                {"name": "deadline", "type": "uint256"},
            ],
        }

        message = {
            "trader": self.address,
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "limitPrice": limit_price,
            "riskBudgetBps": risk_budget_bps,
            "signalFamily": signal_family,
            "validationHash": validation_hash,
            "nonce": nonce,
            "deadline": deadline,
        }

        structured_data = {
            "types": types,
            "primaryType": "TradeIntent",
            "domain": domain,
            "message": message,
        }

        signable_message = encode_typed_data(full_message=structured_data)
        signed = self._account.sign_message(signable_message)

        return {
            "message": message,
            "signature": "0x" + signed.signature.hex(),
            "signer": self.address,
        }

    def sign_validation_artifact(
        self,
        chain_id: int,
        verifying_contract: str,
        artifact_id: str,
        intent_id: str,
        symbol: str,
        regime: str,
        validation_score: int,  # score * 10000 as uint
        target_weight_bps: int,
        nonce: int,
    ) -> dict[str, Any]:
        """Generate EIP-712 signature for a Validation Artifact recording."""
        domain = {
            "name": "SkadoochValidationRegistry",
            "version": "1",
            "chainId": chain_id,
            "verifyingContract": verifying_contract,
        }
        types = {
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
            "ValidationArtifact": [
                {"name": "validator", "type": "address"},
                {"name": "artifactId", "type": "string"},
                {"name": "intentId", "type": "string"},
                {"name": "symbol", "type": "string"},
                {"name": "regime", "type": "string"},
                {"name": "validationScore", "type": "uint256"},
                {"name": "targetWeightBps", "type": "uint256"},
                {"name": "nonce", "type": "uint256"},
            ],
        }
        message = {
            "validator": self.address,
            "artifactId": artifact_id,
            "intentId": intent_id,
            "symbol": symbol,
            "regime": regime,
            "validationScore": validation_score,
            "targetWeightBps": target_weight_bps,
            "nonce": nonce,
        }
        structured_data = {
            "types": types,
            "primaryType": "ValidationArtifact",
            "domain": domain,
            "message": message,
        }
        signable_message = encode_typed_data(full_message=structured_data)
        signed = self._account.sign_message(signable_message)
        return {
            "message": message,
            "signature": "0x" + signed.signature.hex(),
            "signer": self.address,
        }

    def sign_reputation_update(
        self,
        chain_id: int,
        verifying_contract: str,
        agent_name: str,
        pnl_bps: int,  # PnL in basis points
        drawdown_bps: int,  # Max drawdown in basis points
        sharpe_x100: int,  # Sharpe * 100 as integer
        trade_count: int,
        winning_days: int,
        nonce: int,
    ) -> dict[str, Any]:
        """Generate EIP-712 signature for a Reputation Registry update."""
        domain = {
            "name": "SkadoochReputationRegistry",
            "version": "1",
            "chainId": chain_id,
            "verifyingContract": verifying_contract,
        }
        types = {
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
            "ReputationUpdate": [
                {"name": "agent", "type": "address"},
                {"name": "agentName", "type": "string"},
                {"name": "pnlBps", "type": "int256"},
                {"name": "drawdownBps", "type": "uint256"},
                {"name": "sharpeX100", "type": "int256"},
                {"name": "tradeCount", "type": "uint256"},
                {"name": "winningDays", "type": "uint256"},
                {"name": "nonce", "type": "uint256"},
            ],
        }
        message = {
            "agent": self.address,
            "agentName": agent_name,
            "pnlBps": pnl_bps,
            "drawdownBps": drawdown_bps,
            "sharpeX100": sharpe_x100,
            "tradeCount": trade_count,
            "winningDays": winning_days,
            "nonce": nonce,
        }
        structured_data = {
            "types": types,
            "primaryType": "ReputationUpdate",
            "domain": domain,
            "message": message,
        }
        signable_message = encode_typed_data(full_message=structured_data)
        signed = self._account.sign_message(signable_message)
        return {
            "message": message,
            "signature": "0x" + signed.signature.hex(),
            "signer": self.address,
        }
