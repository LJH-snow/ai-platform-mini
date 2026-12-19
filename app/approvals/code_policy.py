"""A small, bounded arithmetic subset for human-approved code calls only."""

import ast

_MAX_CHARS = 256
_MAX_NODES = 64
_MAX_NUMBER = 1_000_000
_MAX_RANGE = 1_000


def can_review_code(code: str) -> bool:
    """Check exactly what will be displayed, without evaluating any code."""
    if (
        not (0 < len(code) <= _MAX_CHARS and code.isascii() and code.isprintable())
        or "#" in code
    ):
        return False
    try:
        tree = ast.parse(code, mode="eval")
    except (SyntaxError, ValueError, RecursionError):
        return False
    return sum(1 for _ in ast.walk(tree)) <= _MAX_NODES and _scalar(tree.body)


def _scalar(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        value = node.value
        if type(value) is not int and type(value) is not float:
            return False
        return abs(value) <= _MAX_NUMBER
    if isinstance(node, ast.UnaryOp):
        return isinstance(node.op, (ast.UAdd, ast.USub)) and _scalar(node.operand)
    if isinstance(node, ast.BinOp):
        # Both operands must be numeric, so multiplication cannot expand a list.
        return (
            isinstance(
                node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod)
            )
            and _scalar(node.left)
            and _scalar(node.right)
        )
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"sum", "len", "min", "max"}
        and not node.keywords
        and len(node.args) == 1
        and _sequence(node.args[0])
    )


def _sequence(node: ast.expr) -> bool:
    # Collections are only permitted directly inside a reduction.
    if isinstance(node, (ast.List, ast.Tuple)):
        return bool(node.elts) and all(_scalar(item) for item in node.elts)
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "range"
        and not node.keywords
        and 1 <= len(node.args) <= 3
    ):
        return False
    return all(
        isinstance(arg, ast.Constant)
        and type(arg.value) is int
        and 0 <= arg.value <= _MAX_RANGE
        and (index != 2 or arg.value > 0)
        for index, arg in enumerate(node.args)
    )
