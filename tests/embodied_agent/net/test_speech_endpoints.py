# SPDX-License-Identifier: Apache-2.0
"""HTTP 语音服务端点值对象单测（issue #410）：一处权威定义的行为锁。

含 drift 修复锁：AppConfig.speech_url 默认必须是 PC 本机端点
（原默认 192.168.1.153 是历史残留，与 gui 旧硬编码不一致）。

值对象随依赖方向下沉到骨架层 net/（issue #815）：speech 与 config 均向下消费，
不留 re-export 转发层；测试与模块同生共死，随归属迁入 tests/embodied_agent/net/。
"""

from __future__ import annotations

from embodied_agent.config import AppConfig
from embodied_agent.net.speech_endpoints import (
    DEFAULT_SPEECH_ENDPOINTS,
    PC_SPEECH_HOST,
    SPEECH_HTTP_PORT,
    SpeechEndpoints,
)
from embodied_agent.speech.client.client import SpeechClient
from embodied_agent.speech.config import SpeechConfig


def test_default_endpoints_values():
    endpoints = DEFAULT_SPEECH_ENDPOINTS
    assert endpoints.port == 8765
    assert endpoints.pc_url == "http://127.0.0.1:8765"
    assert endpoints.box_url("10.0.0.5") == "http://10.0.0.5:8765"


def test_port_single_sourced_from_net_constant():
    """端口数字唯一字面来源是 net/speech_endpoints.py 常量，SpeechConfig 默认值引用它。"""
    assert SpeechConfig.model_fields["pc_http_port"].default == SPEECH_HTTP_PORT


def test_url_for_location_mapping():
    endpoints = SpeechEndpoints()
    assert endpoints.url_for_location("pc") == endpoints.pc_url
    assert endpoints.url_for_location("box", "10.0.0.5") == endpoints.box_url("10.0.0.5")


def test_app_config_speech_url_default_is_pc_local(tmp_path):
    """drift 修复锁（issue #410）：PC 端推理 = 本机服务，默认 127.0.0.1。"""
    config = AppConfig(
        _env_file=None,
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
    )
    assert config.speech_url == f"http://{PC_SPEECH_HOST}:{SPEECH_HTTP_PORT}"
    assert config.speech_url == DEFAULT_SPEECH_ENDPOINTS.pc_url


def test_speech_client_default_base_url_matches_endpoints():
    client = SpeechClient()
    assert client.base_url == DEFAULT_SPEECH_ENDPOINTS.pc_url
