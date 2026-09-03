# SPDX-License-Identifier: Apache-2.0
"""VM 协议 V2.0 策略层测试（vision/vm/protocol.py，采图链路）。

颜色检测协议（裸颜色命令 + BRANCH 点串解析）已随 issue #1333 退役删除；
本文件只锁 CAPTURE 弱解析与协议工厂。权威协议说明见
docs/VisionMaster_TCP视觉接口协议.md（颜色检测章节仅历史归档）。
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
