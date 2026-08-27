# SPDX-License-Identifier: Apache-2.0
"""GUI 日志子包：日志统一写入/读取/采集/可见性五件（issue #838）。

- logger.py `AgentLogger`：JSONL 落盘 + 推 GUI
- reader.py：日志历史读取与归一化（含心跳降级）
- ingest.py `LogIngestServer`：EAI_BOX bridge 推送接收
- tail.py `FileLogTail`：PC 语音日志文件 tail
- visibility.py `VisibilityPolicy`：Web 可见性裁决

消费方一律直连子模块文件路径（零转发层）。
"""
