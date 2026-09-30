# SPDX-License-Identifier: Apache-2.0
"""AI 客户端 SDK 重试策略回归测试（issue #206）。

根因：AsyncOpenAI 未设 max_retries，SDK 默认重试 2 次，把一次 30s 超时
放大为 3 倍计算量（本地 LM Studio 同一视觉请求被完整解算 3 遍，实测 91.3s）。
修复：构造时显式 max_retries=0，失败一次即抛，重试与否由业务层决定。
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest
from openai import APIStatusError

from embodied_agent.ai.client import AIClient

# ─── 构造参数接线 ───


class TestMaxRetriesWiring:
    """__init__ 与 apply_config 重建路径都必须显式 max_retries=0。"""

    def test_init_passes_max_retries_zero(self):
        with patch("embodied_agent.ai.client.AsyncOpenAI") as mock_cls:
            AIClient(base_url="http://localhost:1234/v1", model="test-model")
        assert mock_cls.call_args.kwargs["max_retries"] == 0

    def test_apply_config_rebuild_passes_max_retries_zero(self):
        """连接参数变化触发重建时，新 client 同样不带 SDK 重试。"""
        with patch("embodied_agent.ai.client.AsyncOpenAI") as mock_cls:
            client = AIClient(base_url="http://localhost:1234/v1", model="test-model")
            client.apply_config(
                base_url="http://localhost:5678/v1",
                model="test-model",
                max_tokens=5000,
                temperature=0.0,
                timeout_s=120.0,
                api_key="not-needed",
            )
        assert mock_cls.call_count == 2  # 连接参数变化 → 重建
        assert mock_cls.call_args.kwargs["max_retries"] == 0

    def test_apply_config_same_conn_params_no_rebuild(self):
        """非标量未变时不重建（既有行为，防误改）。"""
        with patch("embodied_agent.ai.client.AsyncOpenAI") as mock_cls:
            # timeout_s 显式对齐 apply_config，不耦合构造默认值
            client = AIClient(base_url="http://localhost:1234/v1", model="test-model", timeout_s=120.0)
            client.apply_config(
                base_url="http://localhost:1234/v1",
                model="test-model",
                max_tokens=8000,
                temperature=0.0,
                timeout_s=120.0,
                api_key="not-needed",
            )
        assert mock_cls.call_count == 1


# ─── 真实 SDK 行为 ───


class TestNoSdkRetry:
    """服务端持续返回 500（SDK 默认可重试状态码）时，底层请求只发 1 次。"""

    @pytest.mark.asyncio
    async def test_retryable_500_is_not_retried(self):
        hits = 0

        class _Always500(BaseHTTPRequestHandler):
            # HTTP/1.0（默认）下响应完即关连接；若请求体未读，Windows 上关 socket 会发 RST，
            # 可能冲掉在途的 500 响应，客户端读到 ReadError 而非 APIStatusError（CI 偶发失败）
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                nonlocal hits
                hits += 1
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                body = json.dumps({"error": {"message": "boom", "type": "server_error"}}).encode()
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):  # 静默，避免污染测试输出
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Always500)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = None
        try:
            client = AIClient(base_url=f"http://127.0.0.1:{server.server_port}/v1", model="test-model")
            with pytest.raises(APIStatusError):
                await client.recognize_intent("测试")
            # SDK 默认 max_retries=2 时这里会打到 3 次（issue #206 的三重计算）
            assert hits == 1
        finally:
            if client is not None:
                await client.close()
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()
