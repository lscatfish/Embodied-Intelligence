# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import ast
from pathlib import Path


def test_production_motion_calls_only_cross_motion_boundary() -> None:
    source_root = Path("src/embodied_agent")
    forbidden = {
        "move_to",
        "move_line_to",
        "move_rel",
        "rotate_rel",
        "goto_waypoint",
        "go_home",
        "pick_at",
        "place_at",
        "reset",
    }
    violations: list[str] = []
    for path in source_root.rglob("*.py"):
        relative = path.relative_to(source_root)
        if relative.parts[0] in {"motion", "robot"}:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            method = node.func.attr
            if method not in forbidden:
                continue
            if method == "reset" and not any(name.endswith("robot") for name in _attribute_names(node.func.value)):
                continue
            violations.append(f"{relative.as_posix()}:{node.lineno}:{method}")

    assert not violations, "\n".join(violations)


def _attribute_names(node: ast.expr) -> set[str]:
    names: set[str] = set()
    while isinstance(node, ast.Attribute):
        names.add(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        names.add(node.id)
    return names
