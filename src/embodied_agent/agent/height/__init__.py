# SPDX-License-Identifier: Apache-2.0
"""高度领域子包（issue #1340）：本局高度档案、人工/视觉来源选择、失效与动作绑定。

本子包是高度状态的唯一拥有者，不把状态塞进 VisionService/AssemblyWorkspace/
AppConfig 或任务对象私有字典。文件职责固定：``models.py``（不可变值对象与
枚举）、``profile.py``（人工高度档案持久化）、``service.py``（模式/档案/失效/
步骤快照唯一状态拥有者）、``commands.py``（本地确定性语音/文字命令解析，
issue #1363）、``builder.py``（``BlockHeightCatalogBuilder`` 开局建档与按需补测
I/O 编排，issue #1361）。消费方按模块路径 import，本包不做大面积 re-export。
"""
