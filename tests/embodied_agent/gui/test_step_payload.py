# SPDX-License-Identifier: Apache-2.0
"""通用步骤载荷校验（issue #704 子项 2）：畸形载荷 400 而非 500 的类型层单源。

四会话（homography/plane/verticality/tool，issue #735 起 tool 的 tip
双触步 ``{"side"}`` 载荷同走本 helper；placement 会话已随 #594 退役）的
step prepare/confirm 端点共用
``validate_step_payload``——本文件锁 helper 行为（词表 / 类型 / 未知字段 / detail
形态）；端点级集成由 test_calibration_api（plane 会话）与 test_tool_routes
（tool 会话 ``{"side": "up"}`` 400）回归锁，同一语义只在类型层单点锁。
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from embodied_agent.gui.api.step_payload import StepPayload, validate_step_payload


def test_none_payload_yields_empty_model():
    """无载荷（缺省确认语义）→ 空模型，dump 为空 dict。"""
    body = validate_step_payload(None)
    assert body.model_dump(exclude_none=True) == {}


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"side": "pos"}, {"side": "pos"}),  # tool 会话 tip 双触就位/确认（issue #735）
        ({"side": "neg"}, {"side": "neg"}),
        ({"action": "touch"}, {"action": "touch"}),
        ({"action": "capture"}, {"action": "capture"}),
        ({"action": "grid_sweep", "index": 3}, {"action": "grid_sweep", "index": 3}),
        ({"index": 0}, {"index": 0}),
        ({}, {}),
    ],
)
def test_known_fields_pass_through(payload, expected):
    """步骤语义字段（全可选）按原样通过，exclude_none 后与前端实发形状一致。"""
    assert validate_step_payload(payload).model_dump(exclude_none=True) == expected


@pytest.mark.parametrize(
    "payload",
    [
        {"index": "3"},  # 类型错：字符串序号（票面点名场景——原先穿透服务 500）
        {"index": 3.5},  # 类型错：浮点序号
        {"side": "up"},  # 词表外：双触侧
        {"action": "nudge"},  # 词表外：子动作
        {"side": "pos", "typo": 1},  # 未知字段（拼写错误不静默忽略）
    ],
)
def test_malformed_payload_raises_400(payload):
    """畸形载荷显式 400（与会话业务错误同层），detail 含字段定位信息。"""
    with pytest.raises(HTTPException) as exc_info:
        validate_step_payload(payload)
    assert exc_info.value.status_code == 400
    assert "步骤载荷不合法" in str(exc_info.value.detail)


def test_model_rejects_extra_fields_at_type_layer():
    """模型层未知字段拒绝（extra=forbid）——防拼写错误静默落到服务层被忽略。"""
    with pytest.raises(ValidationError):
        StepPayload.model_validate({"unknown": True})
