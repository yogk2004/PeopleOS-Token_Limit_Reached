"""Scaffolding: `peopleos new pack` yields a pack that loads and whose rule tests pass;
`peopleos connector generate` turns an OpenAPI file into a connector and skill stubs;
`peopleos pack check` passes for the shipped hiring pack and fails for a broken one."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from peopleos.cli.scaffold import (
    ScaffoldError,
    check_pack,
    generate_connector,
    load_openapi,
    operations,
    scaffold_pack,
)
from peopleos.kernel.registry.loader import Registry
from peopleos.settings import REPO_ROOT

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A throw-away repository root with the real template, the connectors pack and the policies."""
    (tmp_path / "packs").mkdir()
    (tmp_path / "tests").mkdir()
    shutil.copytree(REPO_ROOT / "packs" / "_template", tmp_path / "packs" / "_template")
    shutil.copytree(REPO_ROOT / "packs" / "connectors", tmp_path / "packs" / "connectors")
    return tmp_path


def test_new_pack_fills_every_placeholder_and_loads(repo: Path):
    created = scaffold_pack(repo, "travel_advance", "Travel advance")
    names = {p.relative_to(repo).as_posix() for p in created}
    assert "packs/travel_advance/pack.yaml" in names
    assert "packs/travel_advance/policies/travel_advance/eligibility.yaml" in names
    assert "tests/test_pack_travel_advance.py" in names
    for p in created:
        text = p.read_text(encoding="utf-8")
        assert "__PACK__" not in text and "__Title__" not in text, p
    reg = Registry.load([repo / "packs"])
    assert "travel_advance" in reg.packs
    wf = reg.workflows["travel_advance.request.v1"]
    assert wf.trigger and wf.trigger.event == "travel_advance.requested"
    assert {s.name for s in reg.skills.values() if s.pack == "travel_advance"} == {
        "travel_advance.facts",
        "travel_advance.fulfil",
        "travel_advance.decline",
    }
    assert reg.agents["travel_advance_summariser"].pack == "travel_advance"
    # the generated rule has passing golden tests
    from peopleos.company.loader import default_company
    from peopleos.kernel.bootstrap import build_rules

    rules, _ = build_rules(default_company(), reg)
    report = [r for r in rules.run_golden_tests("travel_advance.eligibility")]
    assert report and all(r["ok"] for r in report), report
    with pytest.raises(ScaffoldError):
        scaffold_pack(repo, "travel_advance")
    with pytest.raises(ScaffoldError):
        scaffold_pack(repo, "Kernel")


def test_connector_generate_from_openapi(repo: Path):
    spec = FIXTURES / "openapi" / "background_check.yaml"
    ops = operations(load_openapi(spec))
    assert [o.operation_id for o in ops] == ["createCheck", "getCheck", "cancelCheck"]
    assert ops[1].path_params == ["check_id"] and ops[1].method == "GET"
    result = generate_connector(repo, "bgv", spec, owner_role="hr_ops")
    assert result["pack"] == "bgv_connector" and result["env_var"] == "BGV_BASE_URL"
    reg = Registry.load([repo / "packs"])
    assert reg.connectors["bgv"].base_url_env == "BGV_BASE_URL"
    assert reg.connectors["bgv"].owner_role == "hr_ops"
    skills = {s.name: s for s in reg.skills.values() if s.pack == "bgv_connector"}
    assert set(skills) == {"bgv.create_check", "bgv.get_check", "bgv.cancel_check"}
    assert skills["bgv.get_check"].is_write is False and skills["bgv.create_check"].is_write is True
    module = reg.load_module("bgv_connector", "skills_bgv.py")
    assert callable(module.get_check) and callable(module.create_check)
    stub = (repo / "packs" / "bgv_connector" / "skills_bgv.py").read_text(encoding="utf-8")
    assert '"/checks/{check_id}".format(check_id=str(p["check_id"]))' in stub
    # adding to an existing pack appends, never duplicates
    again = generate_connector(repo, "bgv2", spec, pack="bgv_connector")
    doc = yaml.safe_load((repo / "packs" / "bgv_connector" / "connectors.yaml").read_text())
    assert [c["name"] for c in doc["connectors"]] == ["bgv", "bgv2"]
    assert len(again["operations"]) == 3
    with pytest.raises(ScaffoldError):
        generate_connector(repo, "bgv", spec, pack="bgv_connector")


def test_pack_check_passes_for_hiring_and_catches_a_broken_workflow(repo: Path):
    assert check_pack(REPO_ROOT, "hiring") == []
    assert check_pack(REPO_ROOT, "leave") == []
    scaffold_pack(repo, "broken")
    wf_path = repo / "packs" / "broken" / "workflows" / "request.yaml"
    text = wf_path.read_text(encoding="utf-8").replace("skill: broken.facts", "skill: broken.nope")
    wf_path.write_text(text, encoding="utf-8")
    problems = check_pack(repo, "broken")
    assert any("unknown skill broken.nope" in p for p in problems), problems
    assert check_pack(repo, "missing") == [f"no pack named missing under {repo / 'packs'}"]
