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
