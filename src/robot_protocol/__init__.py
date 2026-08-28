# SPDX-License-Identifier: Apache-2.0
"""中立协议底座包：Agent 主控（embodied_agent）与仿真世界（simulator）共同依赖的线路协议原语。

仅承载纯值类型 / 纯数学 / 常量（无 I/O、无服务对象，仅依赖 math/numpy），协议语义单点
实现、不漂移（ADR 0017）。RPY / 坐标约定对齐 docs/design/coordinate-system.md。
"""
