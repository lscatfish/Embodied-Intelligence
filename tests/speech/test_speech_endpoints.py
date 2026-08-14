"""HTTP 语音服务端点值对象单测（issue #410）：一处权威定义的行为锁。

含 drift 修复锁：AppConfig.speech_url 默认必须是 PC 本机端点
（原默认 192.168.1.153 是历史残留，与 gui 旧硬编码不一致）。
"""

from __future__ import annotations

from embodied_agent.config import AppConfig
from embodied_agent.speech.client import SpeechClient
from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.endpoints import (
    DEFAULT_SPEECH_ENDPOINTS,
    PC_SPEECH_HOST,
    SPEECH_HTTP_PORT,
    SpeechEndpoints,
)


def test_default_endpoints_values():
    endpoints = DEFAULT_SPEECH_ENDPOINTS
    assert endpoints.port == 8765
    assert endpoints.pc_url == "http://127.0.0.1:8765"
    assert endpoints.box_url("10.0.0.5") == "http://10.0.0.5:8765"


def test_port_single_sourced_from_speech_config_default():
    """端口数字的唯一字面来源是 SpeechConfig.pc_http_port 默认值。"""
    assert SPEECH_HTTP_PORT == SpeechConfig.model_fields["pc_http_port"].default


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
    assert client._base_url == DEFAULT_SPEECH_ENDPOINTS.pc_url
