# SPDX-License-Identifier: Apache-2.0
"""sim 自己的配置：端口/路径默认值从 .env 实时加载（issue #449）。

不依赖 embodied_agent.config.AppConfig——sim 是独立顶层包，启动/默认值不再经过
Agent 的 CLI 组合根。只读 Agent 侧 `.env` 的 `ROBOT_PORT` / `VISION_PORT` /
`IMAGE_DIR` 三个键；`ROBOT_HOST` / `VISION_HOST` 是 Agent 连接对端的地址，sim
是服务端监听方，不需要。

优先级：CLI 显式参数 > .env（含环境变量）> 内置默认（8888 / 8000 / ./data/images）。
"""

from __future__ import annotations

from pydantic_settings import BaseSettings

# 端口/image_dir 内置默认的单点定义：runner.run_sim 签名默认值与本类共用，避免同一默认值两处拆装。
ROBOT_PORT_DEFAULT = 8888
VISION_PORT_DEFAULT = 8000
IMAGE_DIR_DEFAULT = "./data/images"


class SimSettings(BaseSettings):
    """仿真三件套的端口/路径默认值（env_file=.env，启动时实时读取）。"""

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}

    robot_port: int = ROBOT_PORT_DEFAULT
    vision_port: int = VISION_PORT_DEFAULT
    image_dir: str = IMAGE_DIR_DEFAULT
