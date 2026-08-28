# SPDX-License-Identifier: Apache-2.0
"""VM 协议 V2.0 策略层测试（vision/vm/protocol.py）。

权威协议见 docs/VisionMaster_TCP视觉接口协议.md：
- 请求：裸颜色（RED\\r\\n）
- 响应：BRANCH;COUNT;COLOR;(X;Y;ANGLE)...; / BRANCH;0;COLOR;; / ERROR 弱匹配
- 拍照：CAPTURE → 弱解析（FAILED 报错，其余视为成功）
"""

from __future__ import annotations

import pytest

from embodied_agent.vision.vm.protocol import (
    VmProtocolError,
    VmProtocolV2,
    create_protocol,
)


@pytest.fixture()
def proto():
    return VmProtocolV2()


class TestDetectRequest:
    def test_build_detect(self, proto):
        assert proto.build_detect("RED") == "RED"
        assert proto.build_detect("purple".upper()) == "PURPLE"


class TestDetectParsing:
    def test_single_point(self, proto):
        result = proto.parse_detect("BRANCH;1;RED;(-47.437;-232.965;-9.174);\r\n", "RED")
        assert not result.not_found
        assert len(result.objects) == 1
        obj = result.objects[0]
        assert obj.x == pytest.approx(-47.437)
        assert obj.y == pytest.approx(-232.965)
        # VM 原始角度 -9.174（图像顺时针正），协议层取反为世界系逆时针正
        assert obj.angle == pytest.approx(9.174)

    def test_multi_point(self, proto):
        raw = "BRANCH;2;RED;(-47.437;-232.965;-9.174)(-15.530;-51.353;-0.348);\r\n"
        result = proto.parse_detect(raw, "RED")
        assert len(result.objects) == 2
        assert result.objects[1].x == pytest.approx(-15.530)

    def test_zero_result(self, proto):
        result = proto.parse_detect("BRANCH;0;YELLOW;;\r\n", "YELLOW")
        assert result.not_found
        assert result.objects == []

    def test_error_weak_match(self, proto):
        """ERROR 弱匹配：只要报文含 ERROR 即判错（视觉侧可能带额外字段）。"""
        with pytest.raises(VmProtocolError):
            proto.parse_detect("ERROR;0;FOO;\r\n", "FOO")
        with pytest.raises(VmProtocolError):
            proto.parse_detect("ERRORMODE;1;X;\r\n", "X")

    def test_color_echo_mismatch_still_parses(self, proto):
        """颜色回显不一致 → 告警但仍解析（协议第 7.6 节）。"""
        result = proto.parse_detect("BRANCH;1;BLUE;(1.000;2.000;3.000);\r\n", "RED")
        assert len(result.objects) == 1

    def test_malformed_responses(self, proto):
        with pytest.raises(VmProtocolError):
            proto.parse_detect("\r\n", "RED")  # 空
        with pytest.raises(VmProtocolError):
            proto.parse_detect("HELLO;1;RED;\r\n", "RED")  # 未知头
        with pytest.raises(VmProtocolError):
            proto.parse_detect("BRANCH;x;RED;;\r\n", "RED")  # COUNT 非整数
        with pytest.raises(VmProtocolError):
            proto.parse_detect("BRANCH;2;RED;(1.0;2.0;3.0);\r\n", "RED")  # 点数与 COUNT 不符
        with pytest.raises(VmProtocolError):
            proto.parse_detect("BRANCH;\r\n", "RED")  # 字段不足


class TestCaptureParsing:
    def test_build_capture(self, proto):
        assert proto.build_capture("CAPTURE") == "CAPTURE"

    def test_success_ok(self, proto):
        proto.parse_capture("SUCCESS;0;CAPTURE;\r\n")  # 不抛异常即成功

    def test_arbitrary_reply_ok(self, proto):
        """弱解析：文件名等细节未约定，非 FAILED 回执一律视为成功。"""
        proto.parse_capture("OK;0;00_202607251430221234.jpeg;\r\n")

    def test_failed_raises(self, proto):
        with pytest.raises(VmProtocolError):
            proto.parse_capture("FAILED;0;CAPTURE;\r\n")


class TestProtocolFactory:
    def test_create_v2(self):
        assert create_protocol("v2").name == "v2"

    def test_unknown_raises(self):
        with pytest.raises(ValueError, match="未知 VM 协议"):
            create_protocol("v99")
