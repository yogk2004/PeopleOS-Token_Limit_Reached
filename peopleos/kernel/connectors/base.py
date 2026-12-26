"""Connector contract.

`ensure(resource, key, payload)` is the only way a skill creates something outside PeopleOS: it
looks the resource up by its business key first, creates it only when absent, and always sends an
idempotency key so a retried request cannot create a duplicate. A transient failure raises
`ConnectorError(retryable=True)`; the engine retries with backoff and, when retries run out, opens an
outage task for the connector's owner instead of failing silently.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from peopleos.kernel.errors import KernelError
from peopleos.kernel.registry.models import ConnectorDef


class ConnectorError(KernelError):
    def __init__(self, message: str, retryable: bool = True, status: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status


@dataclass
class EnsureResult:
    status: str  # created | exists
    resource: str
    key: str
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def created(self) -> bool:
        return self.status == "created"

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "resource": self.resource,
            "key": self.key,
            "data": self.data,
        }


class Connector(Protocol):
    name: str
    owner_role: str

    def ensure(
        self, resource: str, key: str, payload: dict[str, Any], idem_key: str
    ) -> EnsureResult: ...

    def get(self, resource: str, key: str) -> dict[str, Any] | None: ...

    def call(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        idem_key: str,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]: ...

    def health(self) -> bool: ...


class HttpConnector:
    """A thin httpx adapter. Works against the mock services and any REST system with the same shape."""

    def __init__(
        self,
        definition: ConnectorDef,
        client: httpx.Client | None = None,
        base_url: str | None = None,
    ) -> None:
        self.definition = definition
        self.name = definition.name
        self.owner_role = definition.owner_role
        url = (
            base_url
            or definition.base_url
            or (os.environ.get(definition.base_url_env, "") if definition.base_url_env else "")
        )
        if not url and client is None:
            raise ConnectorError(f"connector {self.name}: no base URL configured", retryable=False)
        self.base_url = url.rstrip("/")
        self._client = client or httpx.Client(timeout=definition.timeout_seconds)
        self._auth = os.environ.get(definition.auth_env, "") if definition.auth_env else ""

    def _headers(self, idem_key: str | None, extra: dict[str, str] | None = None) -> dict[str, str]:
        h = {"Accept": "application/json"}
        if idem_key:
            h[self.definition.idempotency_header] = idem_key
        if self._auth:
            h["Authorization"] = f"Bearer {self._auth}"
        if extra:
            h.update(extra)
        return h

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}" if self.base_url else path

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        idem_key: str | None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        try:
            return self._client.request(
                method, self._url(path), json=payload, headers=self._headers(idem_key, headers)
            )
        except httpx.TimeoutException as exc:
            raise ConnectorError(
                f"{self.name}: timeout on {method} {path}", retryable=True
            ) from exc
        except httpx.HTTPError as exc:
            raise ConnectorError(f"{self.name}: {exc}", retryable=True) from exc

    def get(self, resource: str, key: str) -> dict[str, Any] | None:
        resp = self._request("GET", f"/{resource}/{key}", None, None)
        if resp.status_code == 404:
            return None
        if resp.status_code >= 500:
            raise ConnectorError(
                f"{self.name}: {resp.status_code} on GET {resource}/{key}",
                retryable=True,
                status=resp.status_code,
            )
        if resp.status_code >= 400:
            raise ConnectorError(
                f"{self.name}: {resp.status_code} on GET {resource}/{key}: {resp.text[:200]}",
                retryable=False,
                status=resp.status_code,
            )
        data = resp.json()
        return data if isinstance(data, dict) else {"data": data}

    def ensure(
        self, resource: str, key: str, payload: dict[str, Any], idem_key: str
    ) -> EnsureResult:
        existing = self.get(resource, key)
        if existing is not None:
            return EnsureResult("exists", resource, key, existing)
        resp = self._request("POST", f"/{resource}", {**payload, "key": key}, idem_key)
        if resp.status_code in (200, 201, 409):
            # 409 = the service already holds it (a duplicate from an earlier lost reply): re-read.
            data = self.get(resource, key) if resp.status_code == 409 else resp.json()
            return EnsureResult(
                "exists" if resp.status_code != 201 else "created", resource, key, data or {}
            )
        if resp.status_code >= 500 or resp.status_code in (408, 425, 429):
            raise ConnectorError(
                f"{self.name}: {resp.status_code} on POST {resource}",
                retryable=True,
                status=resp.status_code,
            )
        raise ConnectorError(
            f"{self.name}: {resp.status_code} on POST {resource}: {resp.text[:200]}",
            retryable=False,
            status=resp.status_code,
        )

    def call(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        idem_key: str,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        resp = self._request(method, path, payload, idem_key, headers)
        if resp.status_code >= 500 or resp.status_code in (408, 425, 429):
            raise ConnectorError(
                f"{self.name}: {resp.status_code} on {method} {path}",
                retryable=True,
                status=resp.status_code,
            )
        if resp.status_code >= 400:
            raise ConnectorError(
                f"{self.name}: {resp.status_code} on {method} {path}: {resp.text[:200]}",
                retryable=False,
                status=resp.status_code,
            )
        if not resp.content:
            return {}
        data = resp.json()
        return data if isinstance(data, dict) else {"data": data}

    def health(self) -> bool:
        try:
            return self._request("GET", "/health", None, None).status_code < 500
        except ConnectorError:
            return False


class ConnectorRegistry:
    """Instantiated connectors by name. Tests inject clients; production reads base URLs from env."""

    def __init__(self) -> None:
        self._instances: dict[str, Connector] = {}

    def register(self, connector: Connector) -> None:
        self._instances[connector.name] = connector

    def get(self, name: str) -> Connector:
        try:
            return self._instances[name]
        except KeyError:
            raise ConnectorError(f"connector {name} is not configured", retryable=False) from None

    def has(self, name: str) -> bool:
        return name in self._instances

    def names(self) -> list[str]:
        return sorted(self._instances)
