# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import ast
from pathlib import Path


def test_production_motion_calls_only_cross_motion_boundary() -> None:
    source_root = Path(__file__).resolve().parents[3] / "src" / "embodied_agent"
    # 空扫守卫：cwd 相对写法会因非仓库根运行解析到空目录、rglob 空迭代使本锁静默恒绿（issue #1111）。
    assert source_root.is_dir(), f"扫描根不存在: {source_root}"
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
            # `reset` 是业务层通用方法名（backoff/session/vad 等非机械臂对象同款），仅当
            # 接收者名以 robot 结尾（覆盖仓库惯例 self._robot / robot）才算违规直调。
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
