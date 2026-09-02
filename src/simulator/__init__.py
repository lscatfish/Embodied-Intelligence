# SPDX-License-Identifier: Apache-2.0
"""仿真世界模型与坐标骨架（issue #403）+ 渲染器（#404）+ 仿真机械臂 TCP 服务（#405）+ 仿真视觉 TCP 服务（#406）+ 一键启动编排（#408）。

world/entities/spring/layout 为纯 Python、无 I/O、无 asyncio 的世界数据模型；
camera/renderer 用 numpy+cv2 出腕部相机图（针孔投影 + 平面着色 + 种子化噪声）；
robot_server 是 asyncio TCP 服务端（全真 AUBO 协议，真时长 + 真物理）；
vision_server 是 asyncio TCP 服务端（VmClient 兼容，CAPTURE 出真渲染图）；
runner 把共享同一 SimWorld 的三件套（机械臂/视觉 TCP + uvicorn Web 面板）一键拉起。
坐标约定严格遵守 docs/design/coordinate-system.md。
顶层按领域子包组织（issue #527）；各符号一律经定义模块全路径导入，无聚合门面（issue #530 已消除 re-export 兼容层）。
"""
