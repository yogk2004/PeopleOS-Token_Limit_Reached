"""Wire the kernel together from configuration. One place builds the engine for the API, the
worker, the CLI and the tests."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from peopleos.company.loader import CompanyConfig, default_company
from peopleos.kernel.connectors.base import ConnectorRegistry, HttpConnector
from peopleos.kernel.controls import KillSwitch
from peopleos.kernel.db import Database, DbContext, get_db
from peopleos.kernel.engine.executor import AgentRunner, Engine
from peopleos.kernel.models.agent_runner import GatewayAgentRunner
from peopleos.kernel.models.gateway import ModelGateway, build_gateway
from peopleos.kernel.pdp.governance import Governance
from peopleos.kernel.pdp.pdp import PolicyDecisionPoint
from peopleos.kernel.pdp.registry import ReservedRegistry
from peopleos.kernel.registry.loader import DEFAULT_PACKS_DIR, Registry
from peopleos.kernel.rules.calendar import WorkingCalendar
from peopleos.kernel.rules.engine import RuleEngine, load_rules
from peopleos.kernel.tasks.service import HumanTaskService
from peopleos.settings import REPO_ROOT, Settings, get_settings


@dataclass
class Kernel:
    settings: Settings
    db: Database
    company: CompanyConfig
    registry: Registry
    governance: Governance
    reserved: ReservedRegistry
    kill_switch: KillSwitch
    pdp: PolicyDecisionPoint
    rules: RuleEngine
    calendar: WorkingCalendar
    tasks: HumanTaskService
    connectors: ConnectorRegistry
    engine: Engine
    gateway: ModelGateway | None = None


def build_rules(
    company: CompanyConfig, registry: Registry | None = None
) -> tuple[RuleEngine, WorkingCalendar]:
    calendar = WorkingCalendar(company.holiday_dates(), company.working_week())
    functions = calendar.functions()
    rules = load_rules(REPO_ROOT / "policies", functions)
    for extra in registry.policy_dirs if registry else []:
        for rid, rule in load_rules(extra, functions).items():
            if rid in rules:
                raise ValueError(f"pack rule {rid} collides with a kernel rule")
            rules[rid] = rule
    return RuleEngine(rules, functions), calendar


def build_connectors(
    registry: Registry, settings: Settings, client: httpx.Client | None = None
) -> ConnectorRegistry:
    connectors = ConnectorRegistry()
    for cdef in registry.connectors.values():
        base = cdef.base_url or settings.mocks_base_url
        if cdef.kind in ("http", "mock"):
            connectors.register(
                HttpConnector(cdef, client=client, base_url=base if client is None else "")
            )
    return connectors


def build_kernel(
    db: Database | None = None,
    settings: Settings | None = None,
    pack_roots: list[Path] | None = None,
    agent_runner: AgentRunner | None = None,
    http_client: httpx.Client | None = None,
    worker_id: str = "worker-1",
    load_registry_from_db: bool = True,
    gateway: ModelGateway | None = None,
    model_client: httpx.Client | None = None,
) -> Kernel:
    settings = settings or get_settings()
    db = db or get_db()
    company = default_company()
    registry = Registry.load(pack_roots or [DEFAULT_PACKS_DIR])
    governance = Governance.load()
    reserved = ReservedRegistry.load()
    if load_registry_from_db:
        try:
            with db.tx(ctx=DbContext.system()) as conn:
                reserved = ReservedRegistry.load(conn=conn)
        except Exception:  # noqa: BLE001 - database may be down; the file is the fallback
            pass
    kill_switch = KillSwitch()
    pdp = PolicyDecisionPoint(reserved, governance, kill_switch)
    rules, calendar = build_rules(company, registry)
    if load_registry_from_db:
        try:
            with db.tx(ctx=DbContext.system()) as conn:
                rules.load_overrides(conn, force=True)
        except Exception:  # noqa: BLE001 - database may be down; the files are the fallback
            pass
    tasks = HumanTaskService(company)
    connectors = build_connectors(registry, settings, client=http_client)
    if agent_runner is None:
        gateway = gateway or build_gateway(settings, governance, client=model_client)
        agent_runner = GatewayAgentRunner(gateway)
    if gateway is not None and load_registry_from_db:
        # The candidate pool follows the latest hardware check and the measured eval accuracy.
        try:
            with db.tx(ctx=DbContext.system()) as conn:
                gateway.refresh_pool(conn)
        except Exception:  # noqa: BLE001 - database may be down; the live look taken at build stands
            pass
    engine = Engine(
        db,
        registry,
        pdp,
        tasks,
        rules,
        company,
        connectors=connectors,
        kill_switch=kill_switch,
        agent_runner=agent_runner,
        worker_id=worker_id,
    )
    return Kernel(
        settings,
        db,
        company,
        registry,
        governance,
        reserved,
        kill_switch,
        pdp,
        rules,
        calendar,
        tasks,
        connectors,
        engine,
        gateway,
    )


_kernel: Kernel | None = None


def get_kernel() -> Kernel:
    global _kernel
    if _kernel is None:
        _kernel = build_kernel()
    return _kernel


def set_kernel(kernel: Kernel | None) -> None:
    global _kernel
    _kernel = kernel


def kernel_summary(k: Kernel) -> dict[str, Any]:
    return {
        "company": k.company.company.get("name"),
        "packs": sorted(k.registry.packs),
        "workflows": sorted(k.registry.workflows),
        "rules": sorted(k.rules.rules),
        "reserved_version": k.reserved.version,
        "connectors": k.connectors.names(),
        "hardware_profile": k.gateway.profile_key if k.gateway else None,
        "models": {t: k.gateway.route_preview(t) for t in k.gateway.config.tiers}
        if k.gateway
        else {},
        "routing_preference": k.gateway.config.routing.preference if k.gateway else None,
    }
