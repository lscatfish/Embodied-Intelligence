# SPDX-License-Identifier: Apache-2.0
"""世界子包（issue #527）：纯数据模型（entities/spring/errors）、聚合根 SimWorld（world）、默认布局工厂（layout）。

无 asyncio；概念环（world⟲layout 聚合根↔默认工厂、world→config.mount 配置类型）
全部圈在包内、经方法内延迟导入消解（见 world.world 与 world.layout 注释，issue #527）。
"""
