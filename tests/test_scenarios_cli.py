"""Every scenario in `peopleos scenarios` names tests that exist, so a demo scene is never
without its automated proof."""

from __future__ import annotations

import re
from pathlib import Path

from peopleos.cli.scenarios import SCENARIOS
from peopleos.settings import REPO_ROOT


def test_eleven_scenarios_each_with_existing_tests():
    assert [s.number for s in SCENARIOS] == list(range(1, 12))
    for s in SCENARIOS:
        assert s.tests and s.scene and s.expected, s.title
        for node in s.tests:
            path, name = node.split("::")
            text = (Path(REPO_ROOT) / path).read_text(encoding="utf-8")
            assert re.search(rf"^def {re.escape(name)}\(", text, re.M), f"{node} missing"
