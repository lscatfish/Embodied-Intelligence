# SPDX-License-Identifier: Apache-2.0
"""ticket-01: 依赖 + 配置 + DetectBackend Protocol 骨架。"""

from __future__ import annotations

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


class TestDetectBackendProtocol:
    """DetectBackend Protocol 定义正确。"""

    def test_protocol_importable(self):
        from embodied_agent.vision.backend import DetectBackend

        assert DetectBackend is not None

    def test_protocol_is_runtime_checkable(self):
        from embodied_agent.vision.backend import DetectBackend

        assert runtime_checkable(DetectBackend) is DetectBackend

    def test_protocol_requires_detect_method(self):
        from embodied_agent.vision.backend import DetectBackend
        from robot_protocol.pose import RobotPose

        class FakeBackend:
            async def detect(
                self, color: str, waypoint: str, capture_pose: RobotPose, *, layer: str | None = None
            ) -> list:
                return []

            def reload(self, waypoint: str) -> None:
                pass

            def remove(self, waypoint: str) -> None:
                pass

        assert isinstance(FakeBackend(), DetectBackend)

    def test_protocol_rejects_missing_detect(self):
        from embodied_agent.vision.backend import DetectBackend

        class NotABackend:
            pass

        assert not isinstance(NotABackend(), DetectBackend)
