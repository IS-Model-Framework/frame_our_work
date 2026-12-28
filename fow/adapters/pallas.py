from __future__ import annotations

import hashlib
import platform
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from ..domain import Receipt, WorkContract, utc_now


class PallasHarness(Protocol):
    profile_id: str

    def doctor(self, contract: WorkContract, repository: Mapping[str, Any]) -> dict[str, Any]: ...

    def run(
        self,
        contract: WorkContract,
        candidate: Mapping[str, Any],
        *,
        trial_id: str,
        independent: bool = False,
    ) -> Receipt: ...


@dataclass(frozen=True)
class SimulatedPallasHarness:
    """Deterministic harness for local product validation.

    Real TPU execution plugs in behind the same interface. The simulator makes the
    Work Contract, Trial, receipt, verification and approval path testable without
    claiming that a local run is hardware evidence.
    """

    profile_id: str = "pallas-sim-v2"
    signer: str = "unsigned-simulation"

    def doctor(self, contract: WorkContract, repository: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "profileId": self.profile_id,
            "signer": self.signer,
            "repositoryBindingId": repository["bindingId"],
            "repositoryRevision": repository["revision"],
            "platform": platform.platform(),
            "python": platform.python_version(),
            "jax": "not-run-local-simulator",
            "pallas": "not-run-local-simulator",
            "hardware": "simulated",
            "workload": dict(contract.workload),
            "baseline": {"latencyMs": 10.0, "memoryMb": 512.0, "correctness": "pass"},
            "status": "ready",
            "createdAt": utc_now(),
        }

    def run(
        self,
        contract: WorkContract,
        candidate: Mapping[str, Any],
        *,
        trial_id: str,
        independent: bool = False,
    ) -> Receipt:
        payload = dict(candidate.get("payload", candidate))
        config = dict(payload.get("config", payload))
        tile = int(config.get("tile", 64))
        pipeline = int(config.get("pipeline", 1))
        prefetch = int(config.get("prefetch", 0))

        if tile <= 0 or pipeline <= 0:
            metrics = {
                "compile": "failed",
                "correctness": "unknown",
                "latencyMs": None,
                "memoryMb": None,
                "reason": "invalid config",
            }
            invariants = {"compile": False, "correctness": False, "contract": False}
        else:
            improvement = min(0.38, (tile / 256.0) * 0.18 + pipeline * 0.035 + prefetch * 0.015)
            if tile > 192 and prefetch > 1:
                metrics = {
                    "compile": "pass",
                    "correctness": "fail",
                    "latencyMs": round(10.0 * (1 - improvement), 4),
                    "memoryMb": 980.0,
                    "reason": "simulated numerical tolerance failure",
                }
                invariants = {"compile": True, "correctness": False, "contract": True}
            elif tile >= 256 and pipeline >= 3:
                metrics = {
                    "compile": "fail",
                    "correctness": "unknown",
                    "latencyMs": None,
                    "memoryMb": 1200.0,
                    "reason": "simulated memory budget exceeded",
                }
                invariants = {"compile": False, "correctness": False, "contract": False}
            else:
                noise = 0.03 if independent else 0.0
                metrics = {
                    "compile": "pass",
                    "correctness": "pass",
                    "latencyMs": round(10.0 * (1 - improvement) + noise, 4),
                    "memoryMb": round(512 + tile * 0.8 + pipeline * 24 + prefetch * 18, 3),
                    "throughput": round(1000 / (10.0 * (1 - improvement) + noise), 4),
                }
                invariants = {"compile": True, "correctness": True, "contract": True}
        return Receipt(
            receipt_id=f"receipt_{hashlib.sha256((trial_id + str(independent)).encode()).hexdigest()[:12]}",
            kind="verification" if independent else "measurement",
            work_id=contract.work_id,
            trial_id=trial_id,
            contract_digest=contract.digest,
            candidate_digest=str(candidate.get("digest", "")) or None,
            profile_id=self.profile_id,
            metrics=metrics,
            invariants=invariants,
            trusted=False,
            signer=self.signer,
        )
