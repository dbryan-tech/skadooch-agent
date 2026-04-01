from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from skadooch.schemas.models import (
    AlphaSignal,
    ExecutionResult,
    FeatureVector,
    PortfolioRiskState,
    PortfolioTarget,
    RegimeState,
    TradeIntent,
    ValidationArtifact,
    ValidationBundle,
    to_dict,
)


from skadooch.chain_signer import Erc8004Signer

@dataclass(slots=True)
class SandboxExecutor:
    wallet_address: str
    artifact_dir: Path
    chain_id: int
    risk_router_address: str
    private_key: str | None = None

    def execute_target(
        self,
        feature_vector: FeatureVector,
        regime_state: RegimeState,
        alpha_signal: AlphaSignal,
        portfolio_target: PortfolioTarget,
        risk_state: PortfolioRiskState,
    ) -> tuple[ExecutionResult, ValidationBundle, ValidationArtifact]:
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        signer = Erc8004Signer(self.private_key)
        now = datetime.now(UTC)
        intent_id = f"intent-{uuid4().hex[:12]}"
        intent = TradeIntent(
            intent_id=intent_id,
            symbol=portfolio_target.symbol,
            side=portfolio_target.side,
            quantity=portfolio_target.quantity,
            limit_price=feature_vector.latest_price,
            chain_id=self.chain_id,
            risk_router_address=self.risk_router_address,
            wallet_address=self.wallet_address,
            created_at=now,
            metadata={
                "target_weight": portfolio_target.target_weight,
                "signal_score": portfolio_target.signal_score,
                "regime": regime_state.regime,
            },
        )
        validation_bundle = ValidationBundle(
            bundle_id=f"bundle-{uuid4().hex[:12]}",
            symbol=portfolio_target.symbol,
            feature_vector=feature_vector,
            regime_state=regime_state,
            alpha_signal=alpha_signal,
            portfolio_target=portfolio_target,
            risk_state=risk_state,
            created_at=now,
        )

        signed_intent = signer.sign_trade_intent(
            chain_id=self.chain_id,
            verifying_contract=self.risk_router_address or "0x0000000000000000000000000000000000000000",
            symbol=portfolio_target.symbol,
            side=portfolio_target.side,
            quantity=str(portfolio_target.quantity),
            limit_price=str(feature_vector.latest_price),
            risk_budget_bps=100,  # Example configurable
            signal_family="Skadooch-R1",
            validation_hash=validation_bundle.bundle_id,
            nonce=int(now.timestamp()),
            deadline=int(now.timestamp() + 3600),
        )

        # Sign validation artifact for on-chain recording
        validation_registry = self.risk_router_address or "0x0000000000000000000000000000000000000000"
        signed_validation = signer.sign_validation_artifact(
            chain_id=self.chain_id,
            verifying_contract=validation_registry,
            artifact_id=f"artifact-{uuid4().hex[:12]}",
            intent_id=intent_id,
            symbol=portfolio_target.symbol,
            regime=regime_state.regime,
            validation_score=int(alpha_signal.score * 10000),
            target_weight_bps=int(portfolio_target.target_weight * 10000),
            nonce=int(now.timestamp()),
        )

        # Mock TEE Attestation (Optional Hackathon Requirement)
        import hashlib
        m = hashlib.sha256()
        m.update((intent_id + str(now.timestamp())).encode("utf-8"))
        tee_hash = m.hexdigest()

        payload = {
            "artifact_type": "validation",
            "intent_id": intent_id,
            "validation_score": round(alpha_signal.score, 4),
            "risk_metrics": {
                "expected_edge_bps": round(feature_vector.expected_edge_bps, 2),
                "risk_efficiency": round(feature_vector.risk_efficiency, 4),
                "volatility_regime": "high" if feature_vector.atr_pct > 0.05 else "normal",
                "confidence_score": round(portfolio_target.signal_score * max(0.5, feature_vector.risk_efficiency), 4),
            },
            "market_context": {
                "regime": regime_state.regime,
                "adx_trend_strength": round(feature_vector.adx, 2),
                "liquidity_score": round(feature_vector.liquidity_score, 4),
            },
            "execution_intent": to_dict(intent),
            "eip712_signature": signed_intent,
            "validation_signature": signed_validation,
            "validation_bundle": to_dict(validation_bundle),
            "tee_attestation": {
                "enclave_id": f"intel-sgx-{uuid4().hex[:8]}",
                "quote_hash": f"0x{tee_hash}",
                "timestamp": now.isoformat(),
                "verifiable_proof": "mock-zk-snark-proof-bytes",
            },
        }
        artifact_path = self.artifact_dir / f"{intent_id}-validation.json"
        artifact_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        artifact = ValidationArtifact(
            artifact_id=f"artifact-{uuid4().hex[:12]}",
            artifact_type="validation",
            intent_id=intent_id,
            path=str(artifact_path),
            created_at=now,
            payload=payload,
        )
        execution = ExecutionResult(
            execution_id=f"sandbox-{uuid4().hex[:12]}",
            mode="sandbox",
            accepted=True,
            symbol=portfolio_target.symbol,
            side=portfolio_target.side,
            quantity=portfolio_target.quantity,
            fill_price=feature_vector.latest_price,
            notional=round(portfolio_target.target_notional, 2),
            timestamp=now,
            reference=intent_id,
            raw={
                "target_weight": portfolio_target.target_weight,
                "signal_score": portfolio_target.signal_score,
                "bundle_id": validation_bundle.bundle_id,
            },
        )
        return execution, validation_bundle, artifact
