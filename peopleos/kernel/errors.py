"""Kernel exceptions. Keep them few and explicit."""

from __future__ import annotations


class KernelError(Exception):
    """Base class for kernel errors."""


class DatabaseUnavailable(KernelError):
    """The database cannot be reached. The API turns this into a friendly 503."""

    friendly = (
        "PeopleOS cannot reach its database. The Postgres container has probably stopped. "
        "Fix: start Docker Desktop (after a reboot) and run `docker compose up -d db`, "
        "then retry. Your data is kept in the `pgdata` volume."
    )


class PolicyDenied(KernelError):
    """The Policy Decision Point denied an action."""


class ReservedDecision(KernelError):
    """An agent tried to complete a reserved decision. Always a REQUIRE_HUMAN, never ALLOW."""


class KillSwitchActive(KernelError):
    """A target (agent, skill, connector, workflow, pack or everything) is paused."""


class ConfigError(KernelError):
    """A configuration file is invalid."""


class ModelUnavailable(KernelError):
    """No provider for the requested tier is reachable; rules-only mode applies."""


class BudgetExceeded(KernelError):
    """The run's model-spend ceiling was reached; work goes to the human queue."""
