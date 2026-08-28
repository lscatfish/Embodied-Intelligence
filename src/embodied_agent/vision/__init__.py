# SPDX-License-Identifier: Apache-2.0
"""视觉模块：VisionMaster TCP 通信 + 检测结果数据类。

顶层为门面与契约层（service/backend/models）；VisionMaster 协议族归
`vm/` 子包（含协议策略层，原顶层 `protocol.py`，#931 归位），OpenCV 检测
流水线一族平铺在 `opencv/`（#720 目录归位）；消费方一律直连子包模块文件
路径（零转发层）。"""
