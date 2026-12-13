"""Source of FordTriplogCoordinator across coordinator.py and its mixins.

Since 2.9.0 the coordinator's methods live in coordinator.py and in
coordinator_*.py mixin modules. Tests that pick methods out of the source by
name use these helpers so they find a method wherever it lives.
"""
from __future__ import annotations

import ast
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "ford_triplog"


def coordinator_files() -> list[Path]:
    return [COMPONENT / "coordinator.py", *sorted(COMPONENT.glob("coordinator_*.py"))]


def coordinator_source() -> str:
    """All coordinator module sources, concatenated."""
    return "\n".join(path.read_text(encoding="utf-8") for path in coordinator_files())


def coordinator_methods() -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    """Every method of the coordinator class and its mixins, by name."""
    methods: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for path in coordinator_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if item.name in methods:
                            raise AssertionError(f"duplicate coordinator method {item.name}")
                        methods[item.name] = item
    return methods
