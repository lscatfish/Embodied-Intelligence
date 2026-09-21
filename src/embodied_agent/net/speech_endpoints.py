# SPDX-License-Identifier: Apache-2.0
"""HTTP 语音服务端点值对象（issue #410）：9765 端口与 PC 地址的一处权威定义。

只统一「HTTP 语音服务端点」一个概念：`port` / `pc_url` / `box_url(ip)`。
9000 WS 事件端口、8081 日志 ingest 端口、部署包 .env 模板占位值是不同概念，
不在此收编（ADR 0008 双模式语义不变）。

单源化方向：服务绑定侧 `SpeechConfig.pc_http_port`（PC/盒子语音服务实际监听端口，
deploy 铺平拷贝随 .env 可调）的字段默认值引用本模块 `SPEECH_HTTP_PORT`——端口数字的
唯一字面来源在本模块（issue #815 值对象随依赖方向下沉到骨架层 net/，speech 与
config 均向下消费）；PC 主机地址（PC 端推理 = 本机服务）的唯一字面来源是本模块的
`PC_SPEECH_HOST`，客户端 URL 从这里派生。
"""

from __future__ import annotations

from dataclasses import dataclass

# 端口唯一来源：SpeechConfig.pc_http_port 的字段默认值引用此常量（服务绑定侧语义）
SPEECH_HTTP_PORT: int = 9765
# PC 端推理 = 本机服务（issue #410 drift 修复：原 AppConfig 默认 192.168.1.153 是历史残留）
PC_SPEECH_HOST = "127.0.0.1"


@dataclass(frozen=True)
class SpeechEndpoints:
    """HTTP 语音服务端点：`port` / `pc_url` / `box_url(ip)` / `url_for_location`。"""

    port: int = SPEECH_HTTP_PORT
    pc_host: str = PC_SPEECH_HOST

    @property
    def pc_url(self) -> str:
        """PC 端推理的语音服务 URL（本机）。"""
        return f"http://{self.pc_host}:{self.port}"

    def box_url(self, box_ip: str) -> str:
        """盒子端推理的语音服务 URL（同端口，主机为盒子 IP）。"""
        return f"http://{box_ip}:{self.port}"

    def url_for_location(self, location: str, box_ip: str = "") -> str:
        """location ↔ URL 映射单点：box 用盒子 IP（须已校验非空），pc 恒为本机 URL。"""
        return self.box_url(box_ip) if location == "box" else self.pc_url


DEFAULT_SPEECH_ENDPOINTS = SpeechEndpoints()
