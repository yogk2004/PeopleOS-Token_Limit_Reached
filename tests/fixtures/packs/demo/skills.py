"""A pack-provided skill: plain Python, receives the context and its params."""

from __future__ import annotations

from typing import Any


def hello(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    return {"greeting": f"hello {params.get('name', 'world')}", "run": ctx.run_id}
