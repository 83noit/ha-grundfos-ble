"""Load a component module's source without importing Home Assistant."""

import __future__

import ast
from pathlib import Path

COMPONENT = Path(__file__).parents[2] / "custom_components" / "grundfos_ble"


def strip_imports(body: list[ast.stmt]) -> list[ast.stmt]:
    """Drop top-level imports and TYPE_CHECKING blocks; tests inject test doubles."""
    return [
        node
        for node in body
        if not isinstance(node, ast.Import | ast.ImportFrom)
        and not (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "TYPE_CHECKING"
        )
    ]


def run_tree(tree: ast.Module, name: str, namespace: dict[str, object]) -> None:
    """Execute stripped component source with lazily evaluated annotations."""
    code = compile(
        tree,
        name,
        "exec",
        flags=__future__.annotations.compiler_flag,
        dont_inherit=True,
    )
    exec(code, namespace)
