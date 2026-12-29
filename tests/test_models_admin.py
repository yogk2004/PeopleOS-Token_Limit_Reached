"""Workstream F: what this machine can run, the local override file, plan/apply, keys and the
Models page API. No network: Ollama may be up or down, the assertions hold either way, and
every hosted key check is stubbed. A key value must never appear in a response, a log line or
an audit row."""

from __future__ import annotations

import json
import logging

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from peopleos.cli.main import app as cli_app
from peopleos.kernel.db import DbContext
from peopleos.kernel.hardware import (
    CANNOT_RUN,
    DOWNLOADABLE,
    INSTALLED,
    MachineSpecs,
    classify,
    estimate_tokens_per_s,
    measure_model,
)
from peopleos.kernel.models import admin, keys, local_config
from peopleos.kernel.models import config as config_module
from peopleos.kernel.models.config import ModelsConfig, load_models_config
from peopleos.kernel.models.fake import FakeProvider
from peopleos.kernel.models.local_config import PullTracker, apply_plan, build_plan
from tests.test_api import _login

runner = CliRunner()
WIDE = {"COLUMNS": "250"}
LOCALS = ("qwen2.5-1.5b-local", "qwen2.5-7b-local", "qwen2.5-14b-local")


def _local_models():
    cfg = load_models_config()
    return {k: cfg.models[k] for k in LOCALS}


# ---- classification with injected specs ----------------------------------------------------
def _statuses(specs, installed=frozenset(), ollama_ok=True):
    return {
        k: classify(m, specs, installed, ollama_ok=ollama_ok) for k, m in _local_models().items()
    }


def test_four_gb_machine_without_gpu_runs_only_the_small_model():
    fits = _statuses(MachineSpecs.injected(4, 2.5))
    assert fits["qwen2.5-1.5b-local"].status == DOWNLOADABLE
    assert fits["qwen2.5-7b-local"].status == CANNOT_RUN
    assert fits["qwen2.5-14b-local"].status == CANNOT_RUN
    assert "needs about 4.8 GB" in fits["qwen2.5-7b-local"].reason
    assert "no GPU" in fits["qwen2.5-7b-local"].reason


def test_eight_gb_machine_needs_a_gpu_for_the_7b():
    no_gpu = _statuses(MachineSpecs.injected(8, 5.0))
    with_gpu = _statuses(MachineSpecs.injected(8, 5.0, vram_total_gb=4))
    assert no_gpu["qwen2.5-7b-local"].status == CANNOT_RUN
    assert with_gpu["qwen2.5-7b-local"].status == DOWNLOADABLE
    assert with_gpu["qwen2.5-14b-local"].status == CANNOT_RUN
    assert "4 GB VRAM and 8 GB RAM" in with_gpu["qwen2.5-14b-local"].reason


def test_sixteen_gb_machine_can_download_everything_and_flags_the_borderline_one():
    no_gpu = _statuses(MachineSpecs.injected(16, 11.0))
    with_gpu = _statuses(MachineSpecs.injected(16, 11.0, vram_total_gb=8))
    assert {f.status for f in no_gpu.values()} == {DOWNLOADABLE}
    assert (
        no_gpu["qwen2.5-14b-local"].borderline
        and "borderline" in no_gpu["qwen2.5-14b-local"].reason
    )
    assert not with_gpu["qwen2.5-14b-local"].borderline
    # a model that fits by totals but not by what is free right now says so
    tight = _statuses(MachineSpecs.injected(16, 1.0))
    assert tight["qwen2.5-7b-local"].status == DOWNLOADABLE and tight["qwen2.5-7b-local"].borderline
    assert "tight right now" in tight["qwen2.5-7b-local"].reason


def test_installed_disk_and_ollama_down_cases():
    installed = _statuses(MachineSpecs.injected(16, 11.0), installed=frozenset({"qwen2.5:7b"}))
    assert installed["qwen2.5-7b-local"].status == INSTALLED
    full_disk = _statuses(MachineSpecs.injected(16, 11.0, disk_free_gb=3.0))
    assert full_disk["qwen2.5-7b-local"].status == CANNOT_RUN
    assert "GB of disk" in full_disk["qwen2.5-7b-local"].reason
    down = _statuses(MachineSpecs.injected(16, 11.0), ollama_ok=False)
    assert all(f.status == CANNOT_RUN and "Ollama" in f.reason for f in down.values())


def test_speed_is_estimated_until_measured_and_labelled_either_way():
    specs = MachineSpecs.injected(8, 5.0, vram_total_gb=4)
    model = _local_models()["qwen2.5-1.5b-local"]
    est = classify(model, specs, frozenset({"qwen2.5:1.5b"}))
    assert est.speed_source == "estimated" and est.tokens_per_s == estimate_tokens_per_s(1.3, specs)
    fake = FakeProvider("ollama", installed=["qwen2.5:1.5b"], latency_ms=5)
    fake.always = "one, two, three, four, five, six, seven, eight, nine, ten"
    measured = measure_model(fake, model)
    assert measured["ok"] and measured["tokens_per_s"] and measured["peak_ram_gb"] >= 0
    fit = classify(model, specs, frozenset({"qwen2.5:1.5b"}), measured=measured)
    assert fit.speed_source == "measured" and fit.tokens_per_s == measured["tokens_per_s"]
    assert fit.first_token_s is not None and fit.measured_at
    # faster on paper with more VRAM, slower without any: the estimate follows the hardware
    assert (estimate_tokens_per_s(4.8, MachineSpecs.injected(16, 11, vram_total_gb=8)) or 0) > (
        estimate_tokens_per_s(4.8, MachineSpecs.injected(16, 11)) or 0
    )


# ---- the local override file: plan and apply ------------------------------------------------
@pytest.fixture
def tmp_local(tmp_path, monkeypatch):
    path = tmp_path / "models.local.yaml"
    monkeypatch.setattr(config_module, "LOCAL_MODELS_PATH", path)
    config_module.clear_config_caches()
    yield path
    config_module.clear_config_caches()


class _PullingOllama(FakeProvider):
    """A fake Ollama whose pull() really installs the model (in memory)."""

    def __init__(self):
        super().__init__("ollama", installed=["qwen2.5:1.5b"])
        self.pulled: list[str] = []

    def pull(self, name, progress=None):
        if progress:
            progress({"status": "pulling", "total": 100, "completed": 50})
            progress({"status": "pulling", "total": 100, "completed": 100})
        self.pulled.append(name)
        assert self.installed is not None
        self.installed.append(name)


def _plan_for(cfg, ollama, specs):
    installed = set(ollama.installed or [])
    fits = {
        k: classify(m, specs, installed, ollama_ok=True)
        for k, m in cfg.models.items()
        if cfg.is_local(m)
    }
    env = {"GROQ_API_KEY": "x" * 20, "GEMINI_API_KEY": "y" * 20}
    return build_plan(cfg, fits, keys.key_status(cfg, env), ollama_ok=True, disk_free_gb=200.0)


def test_plan_and_apply_are_idempotent_on_a_temporary_local_file(tmp_local):
    base = ModelsConfig.load(use_local=False)
    assert not base.models["qwen2.5-7b-local"].enabled  # opt-in by default
    ollama = _PullingOllama()
    specs = MachineSpecs.injected(16, 11.0, vram_total_gb=8)
    assert _plan_for(load_models_config(), ollama, specs) == []  # nothing differs, nothing to do

    local_config.set_enabled("qwen2.5-7b-local", True)
    local_config.set_preference("lowest_cost")
    cfg = load_models_config()
    assert cfg.local_overrides == {
        "models": {"qwen2.5-7b-local": {"enabled": True}},
        "routing": {"preference": "lowest_cost"},
    }
    plan = _plan_for(cfg, ollama, specs)
    kinds = {(i.kind, i.subject) for i in plan}
    assert ("enable", "qwen2.5-7b-local") in kinds and ("preference", "lowest_cost") in kinds
    pull = next(i for i in plan if i.kind == "pull")
    assert pull.subject == "qwen2.5-7b-local" and pull.size_gb == 4.7 and not pull.blocked

    tracker = PullTracker()
    done = apply_plan(plan, ollama=ollama, tracker=tracker)
    assert ollama.pulled == ["qwen2.5:7b"]
    assert next(i for i in done if i.kind == "pull").done == "pulled"
    assert tracker.get("qwen2.5-7b-local")["percent"] == 100
    # second run: the model is installed, the override still differs from the catalogue (a fact,
    # not an action) and no download is planned
    again = _plan_for(load_models_config(), ollama, specs)
    assert [i.kind for i in again] == ["enable", "preference"]
    assert apply_plan(again, ollama=ollama, tracker=tracker) and ollama.pulled == ["qwen2.5:7b"]

    # putting the catalogue value back removes the override line instead of writing a duplicate
    local_config.set_enabled("qwen2.5-7b-local", False)
    local_config.set_preference("balanced")
    assert local_config.read_local() == {}


def test_plan_blocks_what_cannot_or_should_not_be_pulled(tmp_local):
    local_config.set_enabled("qwen2.5-14b-local", True)
    cfg = load_models_config()
    ollama = _PullingOllama()
    small = _plan_for(cfg, ollama, MachineSpecs.injected(8, 5.0, vram_total_gb=4))
    pull = next(i for i in small if i.kind == "pull")
    assert pull.blocked.startswith("needs about 9.5 GB")
    assert apply_plan(small, ollama=ollama, tracker=PullTracker())[-1].done == "skipped"
    assert ollama.pulled == []
    # an unvetted licence is never pulled on its own
    cfg2 = load_models_config().model_copy(deep=True)
    cfg2.models["qwen2.5-14b-local"].licence = "custom research licence"
    big = _plan_for(cfg2, ollama, MachineSpecs.injected(32, 24.0, vram_total_gb=16))
    assert "vetted" in next(i for i in big if i.kind == "pull").blocked
    # a hosted model without a key is a blocked key item, never a call
    cfg3 = load_models_config()
    fits = {
        k: classify(m, MachineSpecs.injected(16, 11), set(), ollama_ok=True)
        for k, m in cfg3.models.items()
        if cfg3.is_local(m)
    }
    no_keys = build_plan(cfg3, fits, keys.key_status(cfg3, {}), ollama_ok=True, disk_free_gb=100.0)
    key_items = [i for i in no_keys if i.kind == "key"]
    assert key_items and all(
        "set GROQ_API_KEY" in i.blocked or "set GEMINI_API_KEY" in i.blocked for i in key_items
    )


def test_custom_model_round_trip_and_validation(tmp_local):
    spec = local_config.CustomModelSpec(
        key="in-llm",
        name="llama-3.3-70b",
        base_url="https://llm.example.in/v1",
        region="IN",
        params_b=70,
    )
    local_config.add_custom_model(spec)
    cfg = load_models_config()
    assert cfg.models["in-llm"].provider == "custom_in_llm"
    custom = cfg.providers["custom_in_llm"]
    assert custom.api_key_env == "CUSTOM_IN_LLM_API_KEY"  # pragma: allowlist secret
    assert cfg.providers["custom_in_llm"].hosting.production_ok is False
    assert cfg.models["in-llm"].allowed_data_classes == ["P0", "P1"]
    assert cfg.models["in-llm"].price_confidence == "unverified"
    base = ModelsConfig.load(use_local=False)
    assert [i.kind for i in local_config.diff_items(base, cfg)] == ["custom_model"]
    with pytest.raises(Exception, match="base URL"):
        local_config.add_custom_model(
            local_config.CustomModelSpec(key="x2", name="m", base_url="ftp://nope")
        )
    with pytest.raises(Exception, match="P3"):
        local_config.add_custom_model(
            local_config.CustomModelSpec(
                key="x3", name="m", base_url="https://h/v1", allowed_data_classes=["P3"]
            )
        )
    local_config.remove_custom_model("in-llm")
    assert "in-llm" not in load_models_config().models


# ---- keys: .env only, never shown ---------------------------------------------------------
@pytest.fixture
def tmp_env(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("HARDWARE_PROFILE=ram_4gb\n# a comment\nOTHER=1\n", encoding="utf-8")
    monkeypatch.setattr(keys, "ENV_PATH", path)
    return path


def test_set_env_value_rewrites_one_line_and_keeps_the_rest(tmp_env):
    keys.set_env_value("GROQ_API_KEY", "gsk_test_000000000001", tmp_env)
    keys.set_env_value("GROQ_API_KEY", "gsk_test_000000000002", tmp_env)
    text = tmp_env.read_text(encoding="utf-8")
    assert text.count("GROQ_API_KEY=") == 1 and "gsk_test_000000000002" in text
    assert "HARDWARE_PROFILE=ram_4gb" in text and "# a comment" in text and "OTHER=1" in text
    stored = keys.read_env_file(tmp_env)["GROQ_API_KEY"]
    assert stored == "gsk_test_000000000002"  # pragma: allowlist secret
    keys.set_env_value("GROQ_API_KEY", "", tmp_env)
    assert "GROQ_API_KEY" not in keys.read_env_file(tmp_env)
    with pytest.raises(ValueError):
        keys.set_env_value("lower-case", "x", tmp_env)
    status = keys.key_status(load_models_config(), {"GEMINI_API_KEY_2": "k" * 12})
    assert status["gemini"]["present"] and status["gemini"]["present_vars"] == ["GEMINI_API_KEY_2"]
    assert not status["groq"]["present"] and status["ollama"]["needs_key"] is False
    assert (
        keys.scrub("HTTP 401 for key gsk_secret_value_1", ["gsk_secret_value_1"])
        == "HTTP 401 for key [key]"
    )


# ---- the Models page API ---------------------------------------------------------------------
@pytest.fixture(scope="module")
def client(kernel):
    from peopleos.api.app import create_app

    return TestClient(create_app())


def test_models_page_refuses_non_entitled_roles(client, settings):
    for email in ("ravi.nair@tbo.example", "meera.rao@tbo.example", "tara.bose@tbo.example"):
        h = _login(client, email, settings)
        assert client.get("/api/models/admin", headers=h).status_code == 403, email
        assert (
            client.put(
                "/api/models/admin/settings", json={"preference": "lowest_cost"}, headers=h
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/models/admin/step-up", json={"password": settings.demo_password}, headers=h
            ).status_code
            == 403
        )


def test_models_page_shows_machine_models_keys_and_choices_without_values(
    client, settings, tmp_local, tmp_env
):
    h = _login(client, "kavya.iyer@tbo.example", settings)
    r = client.get("/api/models/admin", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (
        body["machine"]["specs"]["source"] == "measured"
        and body["machine"]["specs"]["ram_total_gb"]
    )
    local = {m["key"]: m for m in body["local"]}
    assert set(LOCALS) <= set(local)
    assert all(
        m["status"] in {"installed", "downloadable", "cannot_run"} and m["reason"]
        for m in local.values()
    )
    hosted = {m["key"]: m for m in body["hosted"]}
    assert "gpt-oss-20b-groq" in hosted and hosted["gpt-oss-20b-groq"]["key_env"] == [
        "GROQ_API_KEY"
    ]
    assert set(hosted["gpt-oss-20b-groq"]) & {"value", "key", "api_key"} == {
        "key"
    }  # "key" is the model key
    text = r.text
    for secret in (settings.groq_api_key, settings.gemini_api_key, settings.gemini_api_key_2):
        assert not secret or secret not in text
    assert [c["task_class"] for c in body["choices"]] == [
        "simple",
        "explain",
        "moderate",
        "complex",
    ]
    assert all("est_cost_inr_per_1000" in c for c in body["choices"])
    assert body["routing"]["preference"] in {"lowest_cost", "balanced", "best_quality"}
    assert isinstance(body["plan"], list) and "by_model" in body["spend"]


def test_toggle_and_preference_write_the_local_file_and_show_in_the_plan(
    client, settings, tmp_local, kernel
):
    h = _login(client, "kavya.iyer@tbo.example", settings)
    r = client.put(
        "/api/models/admin/settings",
        json={"models": {"gemini-3.5-flash": False}, "preference": "lowest_cost"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["local_file"]["present"] and body["local_file"]["overrides"]["models"][
        "gemini-3.5-flash"
    ] == {"enabled": False}
    hosted = {m["key"]: m for m in body["hosted"]}
    assert (
        hosted["gemini-3.5-flash"]["enabled"] is False and hosted["gemini-3.5-flash"]["overridden"]
    )
    assert body["routing"]["preference"] == "lowest_cost"
    kinds = {(i["kind"], i["subject"]) for i in body["plan"]}
    assert ("disable", "gemini-3.5-flash") in kinds and ("preference", "lowest_cost") in kinds
    assert kernel.gateway.config.routing.preference == "lowest_cost"  # live, no restart
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        row = conn.execute(
            "select output_summary from audit_event where action = 'models.settings_changed' order by seq desc limit 1"
        ).fetchone()
    assert row and row["output_summary"]["changes"]["gemini-3.5-flash"] == {"enabled": False}
    # unknown model and bad preference are refused, nothing written
    assert (
        client.put(
            "/api/models/admin/settings", json={"models": {"nope": True}}, headers=h
        ).status_code
        == 400
    )
    assert (
        client.put(
            "/api/models/admin/settings", json={"preference": "fastest"}, headers=h
        ).status_code
        == 400
    )
    # back to the catalogue values: the file empties and the plan is clean again
    r = client.put(
        "/api/models/admin/settings",
        json={"models": {"gemini-3.5-flash": True}, "preference": "balanced"},
        headers=h,
    )
    assert r.status_code == 200 and not r.json()["local_file"]["present"]
    assert not [i for i in r.json()["plan"] if i["kind"] in ("enable", "disable", "preference")]


def test_custom_model_over_the_api(client, settings, tmp_local, tmp_env):
    h = _login(client, "kavya.iyer@tbo.example", settings)
    r = client.post(
        "/api/models/admin/custom",
        json={
            "key": "my-llm",
            "name": "llama-3.3-70b",
            "base_url": "https://llm.example.in/v1",
            "region": "IN",
            "price_in_usd_per_mtok": 0.1,
            "price_out_usd_per_mtok": 0.3,
        },
        headers=h,
    )
    assert r.status_code == 200, r.text
    hosted = {m["key"]: m for m in r.json()["hosted"]}
    assert hosted["my-llm"]["custom"] and hosted["my-llm"]["provider"] == "custom_my_llm"
    assert (
        hosted["my-llm"]["key_env"] == ["CUSTOM_MY_LLM_API_KEY"]
        and not hosted["my-llm"]["key_present"]
    )
    assert any(i["kind"] == "key" and i["subject"] == "my-llm" for i in r.json()["plan"])
    assert (
        client.post(
            "/api/models/admin/custom",
            json={"key": "bad", "name": "m", "base_url": "nope"},
            headers=h,
        ).status_code
        == 400
    )
    r = client.delete("/api/models/admin/custom/my-llm", headers=h)
    assert r.status_code == 200 and "my-llm" not in {m["key"] for m in r.json()["hosted"]}


def test_key_change_needs_step_up_and_never_leaks_the_value(
    client, settings, tmp_env, kernel, monkeypatch, caplog
):
    secret = "gsk_test_secret_0123456789abcdef"  # pragma: allowlist secret
    seen: list[str] = []

    def fake_validate(provider, model, *secrets):
        seen.append(secrets[0] if secrets else "")
        return True, "answered in 3 ms (fake)"

    monkeypatch.setattr(admin, "validate_key", fake_validate)
    h = _login(client, "kavya.iyer@tbo.example", settings)
    # without a step-up token, or with a token for something else, nothing is stored
    assert (
        client.put(
            "/api/models/admin/keys/GROQ_API_KEY",
            json={"value": secret, "step_up_token": "su_nope"},
            headers=h,
        ).status_code
        == 403
    )
    bad = client.post("/api/models/admin/step-up", json={"password": "wrong-password"}, headers=h)
    assert bad.status_code == 401
    tok = client.post(
        "/api/models/admin/step-up", json={"password": settings.demo_password}, headers=h
    ).json()["step_up_token"]
    assert client.put(
        "/api/models/admin/keys/NOT_A_KEY", json={"value": secret, "step_up_token": tok}, headers=h
    ).status_code in (400, 403)
    tok = client.post(
        "/api/models/admin/step-up", json={"password": settings.demo_password}, headers=h
    ).json()["step_up_token"]
    with caplog.at_level(logging.DEBUG):
        r = client.put(
            "/api/models/admin/keys/GROQ_API_KEY",
            json={"value": secret, "step_up_token": tok},
            headers=h,
        )
    assert r.status_code == 200, r.text
    assert (
        r.json()["env"] == "GROQ_API_KEY" and r.json()["validated"] is True and r.json()["present"]
    )
    assert secret not in r.text and seen == [secret]
    assert keys.read_env_file(tmp_env)["GROQ_API_KEY"] == secret  # stored in .env, nowhere else
    assert secret not in caplog.text
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        rows = conn.execute(
            "select action, output_summary from audit_event where action like 'models.key%' order by seq desc limit 5"
        ).fetchall()
        assert (
            rows
            and rows[0]["action"] == "models.key_set"
            and rows[0]["output_summary"]["env"] == "GROQ_API_KEY"
        )
        assert secret not in json.dumps([dict(r_) for r_ in rows], default=str)
    # the token is one-time
    assert (
        client.put(
            "/api/models/admin/keys/GROQ_API_KEY",
            json={"value": secret, "step_up_token": tok},
            headers=h,
        ).status_code
        == 403
    )
    # a key the provider rejects is not stored
    monkeypatch.setattr(
        admin, "validate_key", lambda provider, model, *s: (False, "HTTP 401 invalid api key")
    )
    tok = client.post(
        "/api/models/admin/step-up", json={"password": settings.demo_password}, headers=h
    ).json()["step_up_token"]
    r = client.put(
        "/api/models/admin/keys/GEMINI_API_KEY",
        json={"value": "AIza-bad-key-000000", "step_up_token": tok},
        headers=h,
    )
    assert r.status_code == 422 and "GEMINI_API_KEY" not in keys.read_env_file(tmp_env)
    # the page shows presence only
    page = client.get("/api/models/admin", headers=h)
    groq = next(m for m in page.json()["hosted"] if m["provider"] == "groq")
    assert groq["key_present"] is True and secret not in page.text


def test_apply_endpoint_is_idempotent_and_audited(client, settings, tmp_local, tmp_env, kernel):
    h = _login(client, "kavya.iyer@tbo.example", settings)
    first = client.post("/api/models/admin/apply", headers=h)
    assert first.status_code == 200, first.text
    second = client.post("/api/models/admin/apply", headers=h)
    assert second.status_code == 200
    assert [i["kind"] for i in second.json()["applied"]] == [
        i["kind"] for i in first.json()["applied"]
    ]
    assert not any(
        i["kind"] == "pull" and i["done"] == "started"
        for i in second.json()["applied"]
        if not i["blocked"]
    )
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        n = conn.execute(
            "select count(*) as n from audit_event where action = 'models.apply'"
        ).fetchone()["n"]
    assert n >= 2


# ---- CLI ---------------------------------------------------------------------------------------
def test_hardware_plan_cli_with_injected_specs():
    r = runner.invoke(
        cli_app, ["hardware", "plan", "--json", "--ram-gb", "16", "--vram-gb", "8"], env=WIDE
    )
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert data["specs"]["source"] == "injected" and data["ram_total_gb"] == 16
    fits = {m["key"]: m for m in data["models"]}
    assert fits["qwen2.5-14b-local"]["status"] in {"downloadable", "installed"}
    assert [c["task_class"] for c in data["choices"]] == [
        "simple",
        "explain",
        "moderate",
        "complex",
    ]
    r = runner.invoke(
        cli_app, ["hardware", "check", "--json", "--no-record", "--no-measure"], env=WIDE
    )
    assert r.exit_code in (0, 1), r.output
    data = json.loads(r.output)
    assert {m["key"] for m in data["models"]} >= set(LOCALS) and data["disk_free_gb"] is not None


def test_what_if_plan_does_not_need_ollama(monkeypatch):
    """A what-if (--ram-gb/--vram-gb) asks whether the models would fit, so it must give the same
    answer on a machine without Ollama (the CI runner has none); a real machine without Ollama
    cannot run any local model and says why."""
    from dataclasses import replace

    from peopleos.cli import hardware as cli_hardware

    class _Down:
        def health(self):
            return {"ok": False, "detail": "connection refused"}

        def installed_models(self):
            return []

    monkeypatch.setattr(cli_hardware, "_ollama", lambda: _Down())
    what_if = MachineSpecs.injected(16, vram_total_gb=8)
    m = cli_hardware.measure("ram_4gb", specs=what_if)
    fits = {f["key"]: f for f in m["models"]}
    assert m["verdict"] == "ollama-unreachable"
    assert fits["qwen2.5-14b-local"]["status"] == "downloadable"
    assert fits["qwen2.5-1.5b-local"]["status"] == "downloadable"
    real = cli_hardware.measure("ram_4gb", specs=replace(what_if, source="measured"))
    assert {f["status"] for f in real["models"]} == {"cannot_run"}
    assert all("Ollama is not reachable" in f["reason"] for f in real["models"])


def test_models_plan_and_key_status_cli(tmp_local, tmp_env):
    r = runner.invoke(cli_app, ["models", "plan", "--json"], env=WIDE)
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert data["overrides"] == {} and isinstance(data["plan"], list)
    r = runner.invoke(cli_app, ["models", "key", "status"], env=WIDE)
    assert r.exit_code == 0 and "GROQ_API_KEY" in r.output and "no key needed" in r.output
    # a key from stdin with validation off lands in .env and is not echoed
    r = runner.invoke(
        cli_app,
        ["models", "key", "set", "GROQ_API_KEY", "--stdin", "--no-validate"],
        input="gsk_cli_secret_000000000000\n",
        env=WIDE,
    )
    assert r.exit_code == 0, r.output
    assert "gsk_cli_secret" not in r.output
    stored = keys.read_env_file(tmp_env)["GROQ_API_KEY"]
    assert stored == "gsk_cli_secret_000000000000"  # pragma: allowlist secret
