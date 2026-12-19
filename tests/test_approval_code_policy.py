"""Eligibility for the M21 code preview and its one-shot approval."""

import pytest

from app.approvals.code_policy import can_review_code
from app.tools import CodeExecutorTool, ToolContext


@pytest.mark.parametrize(
    ("code", "result"),
    [
        ("1+2", "3"),
        ("sum([2, 3, 5])", "10"),
        ("sum(range(10))", "45"),
        ("max((1, -5, 3)) + min([1, 4])", "4"),
        ("len(range(2, 20, 3))", "6"),
        ("(12.5 - 2.5) / 2", "5.0"),
    ],
)
async def test_reviewable_expressions_match_the_tool(code: str, result: str) -> None:
    assert can_review_code(code)
    assert (
        await CodeExecutorTool().execute({"code": code}, ToolContext("id", 1)) == result
    )


@pytest.mark.parametrize(
    "code",
    [
        "",
        "sum([1,",
        "1; 2",
        "print(5)",
        "1 + 2 # hidden",
        "1\n+ 2",
        "a = 1",
        "(a := 1)",
        "while True: pass",
        "1 .real",
        "sum(x for x in range(10))",
        "sum([x for x in range(10)])",
        "sum([True])",
        "2 ** 1000000",
        "pow(2, 500000)",
        "1 << 10000000",
        "sum(range(10 * 500000))",
        "sum(range(10000000))",
        "sum(range(1, 9, 0))",
        "sum([1] * 50000000)",
        "sum([range(8)])",
        "sum(['a' * 500000])",
        "sum([1], start=2)",
        "1e999",
        "0xFFFFFFFFFFFFFFFFFFFFFF",
        "1+" * 50 + "1",
        "1" + " " * 1000,
        "１ + ２",
    ],
)
def test_unreviewable_code_is_rejected_without_execution(code: str) -> None:
    assert not can_review_code(code)
