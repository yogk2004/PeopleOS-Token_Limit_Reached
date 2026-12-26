"""A safe expression language for policy rules.

Rules are data, not code: a rule file may use arithmetic, comparisons, boolean logic, conditional
expressions, string/number/date literals, names from its inputs and a small set of whitelisted
functions. Nothing else parses. No attribute access, no calls to arbitrary names, no imports, no
comprehensions, no subscripts on anything but plain dicts and lists.
"""

from __future__ import annotations

import ast
import math
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any


class UnsafeExpression(ValueError):
    pass


def _to_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value[:10])
    raise UnsafeExpression(f"not a date: {value!r}")


def days_between(a: Any, b: Any) -> int:
    """Calendar days from a to b, exclusive of the end day's remainder (b - a)."""
    return (_to_date(b) - _to_date(a)).days


def months_between(a: Any, b: Any) -> int:
    da, db = _to_date(a), _to_date(b)
    months = (db.year - da.year) * 12 + (db.month - da.month)
    if db.day < da.day:
        months -= 1
    return months


def add_days(a: Any, n: int) -> date:
    return _to_date(a) + timedelta(days=int(n))


def round_inr(x: Any) -> int:
    """Round to the nearest rupee, half up. Only amounts are ever rounded, never eligibility."""
    return int(Decimal(str(x)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def round_to(x: Any, places: int) -> float:
    q = Decimal(1).scaleb(-int(places))
    return float(Decimal(str(x)).quantize(q, rounding=ROUND_HALF_UP))


def years_between(a: Any, b: Any) -> float:
    return days_between(a, b) / 365.25


BASE_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "min": min,
    "max": max,
    "abs": abs,
    "floor": math.floor,
    "ceil": math.ceil,
    "int": int,
    "float": float,
    "str": str,
    "len": len,
    "round_inr": round_inr,
    "round_to": round_to,
    "days_between": days_between,
    "months_between": months_between,
    "years_between": years_between,
    "add_days": add_days,
    "date": lambda s: _to_date(s),
}

_ALLOWED_NODES: tuple[type[ast.AST], ...] = (
    ast.Expression,
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
    ast.IfExp,
    ast.Call,
    ast.Name,
    ast.Load,
    ast.Constant,
    ast.Subscript,
    ast.Attribute,
    ast.Tuple,
    ast.List,
    ast.Dict,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.Pow,
    ast.USub,
    ast.UAdd,
    ast.Not,
    ast.And,
    ast.Or,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Is,
    ast.IsNot,
)


class SafeExpr:
    """Compile once, evaluate many times against a mapping of names."""

    def __init__(
        self, source: str, functions: Mapping[str, Callable[..., Any]] | None = None
    ) -> None:
        self.source = source
        self.functions: dict[str, Callable[..., Any]] = dict(BASE_FUNCTIONS)
        if functions:
            self.functions.update(functions)
        try:
            self.tree = ast.parse(source.strip(), mode="eval")
        except SyntaxError as exc:
            raise UnsafeExpression(f"cannot parse {source!r}: {exc.msg}") from exc
        self._validate(self.tree)

    def _validate(self, tree: ast.AST) -> None:
        for node in ast.walk(tree):
            if not isinstance(node, _ALLOWED_NODES):
                raise UnsafeExpression(f"{type(node).__name__} is not allowed in rule expressions")
            if isinstance(node, ast.Call):
                if not isinstance(node.func, ast.Name) or node.func.id not in self.functions:
                    raise UnsafeExpression("only whitelisted functions may be called")
                if node.keywords:
                    raise UnsafeExpression("keyword arguments are not allowed")
            if isinstance(node, ast.Name) and node.id.startswith("__"):
                raise UnsafeExpression("dunder names are not allowed")
            if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
                raise UnsafeExpression("private attributes are not allowed")
            if isinstance(node, ast.Constant) and isinstance(node.value, bytes):
                raise UnsafeExpression("bytes literals are not allowed")
            if isinstance(node, ast.Pow):
                pass  # bounded below at evaluation time

    def evaluate(self, names: Mapping[str, Any]) -> Any:
        return self._eval(self.tree.body, names)

    def _eval(self, node: ast.AST, names: Mapping[str, Any]) -> Any:  # noqa: C901 - a small interpreter
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in names:
                return names[node.id]
            if node.id in ("True", "False", "None"):
                return {"True": True, "False": False, "None": None}[node.id]
            raise UnsafeExpression(f"unknown name {node.id!r}")
        if isinstance(node, ast.BinOp):
            left, right = self._eval(node.left, names), self._eval(node.right, names)
            op = type(node.op)
            if op is ast.Add:
                return left + right
            if op is ast.Sub:
                return left - right
            if op is ast.Mult:
                return left * right
            if op is ast.Div:
                return left / right
            if op is ast.FloorDiv:
                return left // right
            if op is ast.Mod:
                return left % right
            if op is ast.Pow:
                if abs(float(right)) > 16:
                    raise UnsafeExpression("exponent too large")
                return left**right
        if isinstance(node, ast.UnaryOp):
            v = self._eval(node.operand, names)
            if isinstance(node.op, ast.USub):
                return -v
            if isinstance(node.op, ast.UAdd):
                return +v
            if isinstance(node.op, ast.Not):
                return not v
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                result: Any = True
                for v in node.values:
                    result = self._eval(v, names)
                    if not result:
                        return result
                return result
            result = False
            for v in node.values:
                result = self._eval(v, names)
                if result:
                    return result
            return result
        if isinstance(node, ast.Compare):
            left = self._eval(node.left, names)
            for cmp_op, comparator in zip(node.ops, node.comparators, strict=True):
                right = self._eval(comparator, names)
                ok = _compare(cmp_op, left, right)
                if not ok:
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return (
                self._eval(node.body, names)
                if self._eval(node.test, names)
                else self._eval(node.orelse, names)
            )
        if isinstance(node, ast.Call):
            assert isinstance(node.func, ast.Name)
            fn = self.functions[node.func.id]
            return fn(*[self._eval(a, names) for a in node.args])
        if isinstance(node, ast.Attribute):
            # `a.b` is mapping access, never Python attribute access: safe on plain data only.
            container = self._eval(node.value, names)
            if container is None:
                return None
            if isinstance(container, dict):
                return container.get(node.attr)
            raise UnsafeExpression(
                f"dotted access only on mappings, not {type(container).__name__}"
            )
        if isinstance(node, ast.Subscript):
            container = self._eval(node.value, names)
            key = self._eval(node.slice, names)
            if isinstance(container, dict | list | tuple | str):
                return container[key]
            raise UnsafeExpression("subscript only on dict, list, tuple or str")
        if isinstance(node, ast.Tuple | ast.List):
            return [self._eval(e, names) for e in node.elts]
        if isinstance(node, ast.Dict):
            return {
                self._eval(k, names): self._eval(v, names)
                for k, v in zip(node.keys, node.values, strict=True)
                if k is not None
            }
        raise UnsafeExpression(f"unsupported node {type(node).__name__}")


def _compare(op: ast.cmpop, left: Any, right: Any) -> bool:
    if isinstance(op, ast.Eq):
        return bool(left == right)
    if isinstance(op, ast.NotEq):
        return bool(left != right)
    if isinstance(op, ast.Lt):
        return bool(left < right)
    if isinstance(op, ast.LtE):
        return bool(left <= right)
    if isinstance(op, ast.Gt):
        return bool(left > right)
    if isinstance(op, ast.GtE):
        return bool(left >= right)
    if isinstance(op, ast.In):
        return left in right
    if isinstance(op, ast.NotIn):
        return left not in right
    if isinstance(op, ast.Is):
        return left is right
    if isinstance(op, ast.IsNot):
        return left is not right
    raise UnsafeExpression("unsupported comparison")


def evaluate(
    source: str, names: Mapping[str, Any], functions: Mapping[str, Callable[..., Any]] | None = None
) -> Any:
    return SafeExpr(source, functions).evaluate(names)
