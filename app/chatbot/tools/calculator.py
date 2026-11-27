"""The `calculator` tool: safe arithmetic. It walks the parsed expression instead of using eval().

The expression is untrusted input. It is parsed into a syntax tree (`ast`) and only numbers, + - * / // % ** and
parentheses are evaluated; everything else is refused. Limits keep every request fast and small:
  - MAX_EXPRESSION_CHARS   the input may not be long.
  - MAX_EXPONENT           no single power may use an exponent above 100.
  - MAX_RESULT_BITS        no whole number may grow beyond about 1,200 digits (closes nested powers such as
                           `(((9**100)**100)**100)**100`).
  - `_checked`             complex (`(-8) ** 0.5`) and infinite (`1e308 * 10`) results are errors.

The tool never raises: any problem comes back as text starting with "Error".
"""

from __future__ import annotations

import ast
import math
import operator
from collections.abc import Callable

from langchain_core.tools import tool

MAX_EXPRESSION_CHARS = 200
MAX_EXPONENT = 100
MAX_RESULT_BITS = 4096

_BINARY: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY: dict[type[ast.unaryop], Callable[[float], float]] = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _checked(value: float) -> float:
    """Reject results that are not a finite real number, or are absurdly large (checked at every step)."""
    if isinstance(value, complex):
        raise ValueError("the result is not a real number")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("the result is too large")
    if isinstance(value, int) and value.bit_length() > MAX_RESULT_BITS:
        raise ValueError("the result is too large")
    return value


def _evaluate(node: ast.expr) -> float:
    """Evaluate one node of the parsed expression. Anything that is not plain arithmetic raises ValueError."""
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float) and not isinstance(node.value, bool):
        return _checked(node.value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _checked(_UNARY[type(node.op)](_evaluate(node.operand)))
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        left, right = _evaluate(node.left), _evaluate(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > MAX_EXPONENT:
            raise ValueError(f"exponent is too large (max {MAX_EXPONENT})")
        if isinstance(node.op, ast.Pow) and isinstance(left, int) and isinstance(right, int) and right > 0:
            if left.bit_length() * right > MAX_RESULT_BITS:
                raise ValueError("the result is too large")
        return _checked(_BINARY[type(node.op)](left, right))
    raise ValueError("only numbers and + - * / // % ** ( ) are allowed")


def _format(value: float) -> str:
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        return str(int(value))
    return str(value)


@tool
def calculator(expression: str) -> str:
    """Calculate an arithmetic expression such as "2 + 3 * 4" or "(10 - 4) / 3".
    Supports + - * / // % ** and parentheses. Use it for any maths instead of guessing.
    Returns the result as text, or a message starting with "Error" if the input is not valid arithmetic."""
    if len(expression) > MAX_EXPRESSION_CHARS:
        return f"Error: expression is too long (max {MAX_EXPRESSION_CHARS} characters)"
    try:
        tree = ast.parse(expression.strip(), mode="eval")
        return _format(_evaluate(tree.body))
    except ZeroDivisionError:
        return "Error: division by zero"
    except (SyntaxError, ValueError, OverflowError, RecursionError, MemoryError) as exc:
        return f"Error: {exc}" if isinstance(exc, ValueError) else "Error: not a valid arithmetic expression"
