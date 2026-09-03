# SPDX-License-Identifier: Apache-2.0
"""ticket-01: 依赖 + 配置 + DetectBackend Protocol 骨架。"""

from __future__ import annotations

import inspect
from typing import runtime_checkable


class TestVisionBackendConfig:
    """VISION_BACKEND 配置项存在且默认值为 vm。"""

    def test_config_has_vision_backend_field(self, monkeypatch):
        from embodied_agent.config import AppConfig

        monkeypatch.delenv("VISION_BACKEND", raising=False)  # 隔离进程环境，保证默认值
        cfg = AppConfig(_env_file=None)
        assert cfg.vision_backend == "vm"

    def test_config_vision_backend_in_visual_group(self, monkeypatch):
        from embodied_agent.config import AppConfig

        monkeypatch.delenv("VISION_BACKEND", raising=False)
        cfg = AppConfig(_env_file=None)
        groups = cfg.to_groups()
        assert "vision_backend" in groups["视觉"]


class TestVisionCaptureBackendConfig:
    """VISION_CAPTURE_BACKEND 独立于检测后端，默认保留 VM 采图。"""

    def test_default_is_vm(self, monkeypatch):
        from embodied_agent.config import AppConfig

        monkeypatch.delenv("VISION_CAPTURE_BACKEND", raising=False)
        cfg = AppConfig(_env_file=None)
        assert cfg.vision_capture_backend == "vm"

    def test_mvs_fields_are_in_visual_group(self, monkeypatch):
        from embodied_agent.config import AppConfig

        monkeypatch.delenv("VISION_CAPTURE_BACKEND", raising=False)
        cfg = AppConfig(_env_file=None)
        fields = cfg.to_groups()["视觉"]
        assert fields["vision_capture_backend"] == "vm"
        assert "mvs_python_path" in fields
        assert "mvs_camera_serial" in fields
        assert "mvs_camera_ip" in fields
        assert "mvs_capture_timeout_ms" in fields


class TestDetectBackendProtocol:
    """DetectBackend Protocol 定义正确。"""

    def test_protocol_importable(self):
        from embodied_agent.vision.backend import DetectBackend

        assert DetectBackend is not None

    def test_protocol_is_runtime_checkable(self):
        from embodied_agent.vision.backend import DetectBackend

        assert runtime_checkable(DetectBackend) is DetectBackend

    def test_protocol_requires_detect_method(self):
        """FakeBackend 是可读规格/示例实现：isinstance 锁方法存在，签名镜像锁 #590 契约。

        runtime_checkable 的 isinstance 只查方法名存在、不校验签名，故补签名全等断言，
        使 plane 语义（#590 由 layer/purpose 改名）或无参 reload/remove 的回归立即变红。
        """
        from embodied_agent.vision.backend import DetectBackend
        from embodied_agent.vision.models import VisionObject
        from robot_protocol.pose import RobotPose

        class FakeBackend:
            async def detect(
                self, color: str, waypoint: str, capture_pose: RobotPose, *, plane: str | None = None
            ) -> list[VisionObject]:
                return []

            def reload(self) -> None:
                pass

            def remove(self) -> None:
                pass

        assert isinstance(FakeBackend(), DetectBackend)
        assert inspect.signature(DetectBackend.detect) == inspect.signature(FakeBackend.detect)
        assert inspect.signature(DetectBackend.reload) == inspect.signature(FakeBackend.reload)
        assert inspect.signature(DetectBackend.remove) == inspect.signature(FakeBackend.remove)

    def test_protocol_rejects_missing_detect(self):
        from embodied_agent.vision.backend import DetectBackend

        class NotABackend:
            pass

        assert not isinstance(NotABackend(), DetectBackend)
