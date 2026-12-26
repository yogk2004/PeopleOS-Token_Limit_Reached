"""`{{ expr }}` templates over the run context, evaluated with the safe expression language."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from peopleos.kernel.rules.expr import SafeExpr

_TEMPLATE = re.compile(r"\{\{\s*(.+?)\s*\}\}", re.S)


def render_expr(source: str, names: Mapping[str, Any]) -> Any:
    return SafeExpr(source).evaluate(names)


def render(value: Any, names: Mapping[str, Any]) -> Any:
    """Render templates inside strings, dicts and lists.

    A string that is exactly one template returns the expression's raw value (so a template can
    yield a number, a list or a dict). A string with text around templates is interpolated.
    """
    if isinstance(value, str):
        m = _TEMPLATE.fullmatch(value.strip())
        if m:
            return render_expr(m.group(1), names)
        return _TEMPLATE.sub(lambda mm: _as_text(render_expr(mm.group(1), names)), value)
    if isinstance(value, dict):
        return {k: render(v, names) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, names) for v in value]
    return value


def _as_text(v: Any) -> str:
    if v is None:
        return ""
    return str(v)


def truthy(expr: str | None, names: Mapping[str, Any]) -> bool:
    """A `when:` guard: a bare expression or one `{{ expr }}` template; both mean the same."""
    if not expr:
        return True
    m = _TEMPLATE.fullmatch(expr.strip())
    return bool(render_expr(m.group(1) if m else expr, names))
