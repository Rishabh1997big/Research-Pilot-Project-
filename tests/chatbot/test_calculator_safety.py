"""The calculator must stay fast and safe whatever the model (or a user) sends it."""

from __future__ import annotations

import time

import pytest

from app.chatbot.tools.calculator import calculator


def calc(expression: str) -> str:
    return str(calculator.invoke({"expression": expression}))


@pytest.mark.parametrize(
    ("expression", "expected"),
    [("2 + 3 * 4", "14"), ("(10 - 4) / 4", "1.5"), ("25 * 4", "100"), ("2 ** 10", "1024"), ("2 ** 100", str(2**100)),
     ("10 ** 100", str(10**100)), ("-5 + 2", "-3"), ("7 // 2", "3"), ("10 % 3", "1"), ("2 ** -2", "0.25")],
)  # fmt: skip
def test_normal_arithmetic_still_works(expression: str, expected: str) -> None:
    assert calc(expression) == expected


@pytest.mark.parametrize("levels", [3, 4, 6, 12])
def test_nested_powers_are_refused_quickly(levels: int) -> None:
    expression = "9"
    for _ in range(levels):
        expression = f"({expression}**100)"
    start = time.time()
    assert calc(expression).startswith("Error")
    assert time.time() - start < 1  # before the fix, 4 levels ran for minutes


@pytest.mark.parametrize("expression", ["(-8) ** 0.5", "1e308 * 10", "1e999", "10.0 ** 400"])
def test_results_that_are_not_ordinary_numbers_are_errors(expression: str) -> None:
    assert calc(expression).startswith("Error")


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').getcwd()", "open('x')", "().__class__", "lambda: 1",
        "[1]", "'a' * 5", "True + 1", "abs(-3)", "1j", "",
    ],
)  # fmt: skip
def test_anything_but_arithmetic_is_an_error(expression: str) -> None:
    assert calc(expression).startswith("Error")


def test_division_by_zero_and_long_input_are_errors() -> None:
    assert calc("1/0") == "Error: division by zero"
    assert calc("1+" * 150 + "1").startswith("Error: expression is too long")
