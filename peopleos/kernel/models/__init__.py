"""Model gateway: configuration, provider adapters, PII egress, cost meter, calibration.

Nothing in the kernel calls a model directly; everything goes through `ModelGateway.complete`,
which filters what the model may see, picks the cheapest model that works, fails over, records
the cost and logs the exact masked payload.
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

__all__ = [
    "ChatMessage",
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
    "ProviderConfig",
    "ProviderError",
    "TierConfig",
    "TokenVault",
    "build_gateway",
    "build_providers",
    "load_hardware_profiles",
    "load_models_config",
]
