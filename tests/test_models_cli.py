"""`peopleos hardware ...` and `peopleos models list` behave and never hide a missing model."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from peopleos.cli.main import app

runner = CliRunner()
WIDE = {"COLUMNS": "250"}  # rich wraps table cells in a narrow terminal


def test_hardware_show_lists_profiles():
    r = runner.invoke(app, ["hardware", "show"], env=WIDE)
    assert r.exit_code == 0, r.output
    assert "ram_4gb" in r.output and "ram_16gb" in r.output


def test_hardware_check_reports_missing_models_instead_of_mocking():
    r = runner.invoke(app, ["hardware", "check", "--profile", "ram_16gb", "--json", "--no-record"])
    assert r.exit_code in (0, 1), r.output
    data = json.loads(r.output)
    assert data["ram_total_gb"] > 0 and data["verdict"] in {
        "ok",
        "tight-memory",
        "models-missing",
        "ollama-unreachable",
    }
    if data["ollama"]["ok"]:
        missing = {m["name"] for m in data["models_missing"]}
        installed = set(data["models_installed"])
        assert ("qwen2.5:14b" in installed) != ("qwen2.5:14b" in missing)
        if missing:
            assert data["verdict"] == "models-missing" and r.exit_code == 1


def test_hardware_set_rewrites_only_the_profile_line(tmp_path):
    env = tmp_path / ".env"
    env.write_text("API_PORT=8000\nHARDWARE_PROFILE=ram_8gb\nSECRET=keep\n", encoding="utf-8")
    r = runner.invoke(app, ["hardware", "set", "ram_4gb", "--env-file", str(env)])
    assert r.exit_code == 0, r.output
    assert (
        env.read_text(encoding="utf-8") == "API_PORT=8000\nHARDWARE_PROFILE=ram_4gb\nSECRET=keep\n"
    )
    env2 = tmp_path / "new.env"
    env2.write_text("A=1", encoding="utf-8")
    r = runner.invoke(app, ["hardware", "set", "ram_8gb", "--env-file", str(env2)])
    assert (
        r.exit_code == 0 and env2.read_text(encoding="utf-8") == "A=1\nHARDWARE_PROFILE=ram_8gb\n"
    )
    r = runner.invoke(app, ["hardware", "set", "ram_999", "--env-file", str(env)])
    assert r.exit_code != 0


def test_models_list_shows_catalogue_and_chains():
    r = runner.invoke(app, ["models", "list"], env=WIDE)
    assert r.exit_code == 0, r.output
    assert "groq" in r.output and "T1" in r.output and "ollama" in r.output
