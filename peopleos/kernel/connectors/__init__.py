"""Connectors: ensure-before-act adapters to external systems (IT, Admin, payroll)."""

from peopleos.kernel.connectors.base import (
    Connector,
    ConnectorError,
    ConnectorRegistry,
    EnsureResult,
    HttpConnector,
)

__all__ = ["Connector", "ConnectorError", "ConnectorRegistry", "EnsureResult", "HttpConnector"]
