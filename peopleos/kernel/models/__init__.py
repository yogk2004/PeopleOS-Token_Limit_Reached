"""Model gateway: configuration, provider adapters, PII egress, cost meter, calibration.

Nothing in the kernel calls a model directly; everything goes through `ModelGateway.complete`,
which filters what the model may see, asks the router for the cheapest capable model on this
machine, escalates only on a weak answer, fails over on errors, records the cost of every attempt
and logs the exact masked payload with the routing decision.
"""

from peopleos.kernel.models.config import (
    HardwareProfile,
    HardwareProfiles,
    ModelConfig,
    ModelsConfig,
    ProviderConfig,
    TierConfig,
    load_hardware_profiles,
    load_models_config,
)
from peopleos.kernel.models.egress import EgressFilter, EgressResult, EgressViolation, TokenVault
from peopleos.kernel.models.gateway import GatewayCall, ModelGateway, build_gateway
from peopleos.kernel.models.providers import (
    ChatMessage,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ProviderError,
    build_providers,
)
from peopleos.kernel.models.router import (
    Candidate,
    Capacity,
    ComplexityResult,
    ComplexityScorer,
    Plan,
    Quality,
    Router,
)

__all__ = [
    "Candidate",
    "Capacity",
    "ChatMessage",
    "ComplexityResult",
    "ComplexityScorer",
    "EgressFilter",
    "EgressResult",
    "EgressViolation",
    "GatewayCall",
    "HardwareProfile",
    "HardwareProfiles",
    "ModelConfig",
    "ModelGateway",
    "ModelProvider",
    "ModelRequest",
    "ModelResponse",
    "ModelsConfig",
    "Plan",
    "ProviderConfig",
    "ProviderError",
    "Quality",
    "Router",
    "TierConfig",
    "TokenVault",
    "build_gateway",
    "build_providers",
    "load_hardware_profiles",
    "load_models_config",
]
