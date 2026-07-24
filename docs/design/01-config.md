# 配置层详细设计

> ⚠️ **实现演进说明（2026-07-24）**：本文档描述的是同步架构时期的设计。当前实现为
> **asyncio 原生 + 服务对象/任务对象** 架构——职责划分仍有效，具体类签名以代码
> （`src/embodied_agent/`）与 `docs/superpowers/specs/2026-07-24-async-refactor-fix-plan.md` 为准。


## 概述

所有 IP/端口/偏移量/阈值/路径集中在一个 `AppConfig` 类中，从 `.env` 加载。
**所有字段都可以在 Web 前端实时调整并持久化。**

## 设计原则

- 各模块构造时注入 config，不硬编码任何地址/参数
- 修改 IP 只改配置，代码零改动
- GUI 修改 → 内存立即生效 + 写回 `.env`（下次启动保留）
- 字段分组，前端按组展示

## AppConfig 类

```python
from pydantic_settings import BaseSettings


class AppConfig(BaseSettings):
    """统一配置。所有字段可在 GUI 中调整。"""

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}

    # ─── 网络配置 ───
    robot_host: str = "192.168.1.152"
    robot_port: int = 8888
    vision_host: str = "192.168.1.151"
    vision_port: int = 8000
    speech_url: str = "http://192.168.1.153:8765"
    ai_base_url: str = "http://198.18.0.1:1234/v1"
    web_host: str = "0.0.0.0"
    web_port: int = 8080

    # ─── AI 大模型 ───
    ai_model: str = "unsloth/qwen3.5-2b"
    ai_api_key: str = "not-needed"
    ai_max_tokens: int = 5000
    ai_temperature: float = 0.0
    ai_timeout_s: float = 120.0

    # ─── 坐标解算 ───
    camera_to_suction_dx: float = 0.0      # 相机→吸盘 X 偏移（米）
    camera_to_suction_dy: float = 0.0      # 相机→吸盘 Y 偏移（米）
    compensation_dx: float = 0.0           # 补偿 X（米）
    compensation_dy: float = 0.0           # 补偿 Y（米）
    work_z: float = 0.10                   # 固定工作高度（米）
    capture_positions: int = 3             # 采样点数（1 或 3）

    # ─── 运动参数 ───
    safe_height: float = 0.15              # 安全高度（米）
    descend_distance: float = 0.05         # 下降距离（米）
    robot_speed_default: float = 0.10      # 默认速度（m/s）
    robot_speed_precise: float = 0.05      # 精确速度（m/s）

    # ─── 视觉参数 ───
    vision_timeout: float = 5.0            # VM 命令超时（秒）
    image_dir: str = "./data/images"       # 图片保存目录

    # ─── 语音参数 ───
    speech_assets_dir: str = "./assets/speech"  # 预合成语音目录

    # ─── 任务参数 ───
    task_timeout_s: float = 300            # 任务总超时（秒）

    # ─── 日志 ───
    log_level: str = "INFO"
    log_dir: str = "./data/logs"

    # ─── 方法 ───

    def save(self) -> None:
        """将当前配置写回 .env 文件（持久化）。"""
        lines = []
        for key, value in self.model_dump().items():
            env_key = key.upper()
            lines.append(f"{env_key}={value}")
        with open(".env", "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    def update(self, data: dict) -> None:
        """GUI 调用：批量更新字段，立即生效。"""
        for key, value in data.items():
            if hasattr(self, key):
                field_type = type(getattr(self, key))
                setattr(self, key, field_type(value))

    def to_groups(self) -> dict[str, dict]:
        """按分组返回配置（供 GUI 渲染）。"""
        return {
            "网络": {
                "robot_host": self.robot_host,
                "robot_port": self.robot_port,
                "vision_host": self.vision_host,
                "vision_port": self.vision_port,
                "speech_url": self.speech_url,
                "ai_base_url": self.ai_base_url,
                "web_port": self.web_port,
            },
            "AI 大模型": {
                "ai_model": self.ai_model,
                "ai_base_url": self.ai_base_url,
                "ai_max_tokens": self.ai_max_tokens,
            },
            "坐标解算": {
                "camera_to_suction_dx": self.camera_to_suction_dx,
                "camera_to_suction_dy": self.camera_to_suction_dy,
                "compensation_dx": self.compensation_dx,
                "compensation_dy": self.compensation_dy,
                "work_z": self.work_z,
                "capture_positions": self.capture_positions,
            },
            "运动参数": {
                "safe_height": self.safe_height,
                "descend_distance": self.descend_distance,
                "robot_speed_default": self.robot_speed_default,
                "robot_speed_precise": self.robot_speed_precise,
            },
            "视觉": {
                "vision_timeout": self.vision_timeout,
                "image_dir": self.image_dir,
            },
        }
```

## GUI 交互流程

```
前端配置面板（分组展示所有字段）
    │
    │ 用户修改参数，点击 [保存到本地]
    │
    ▼ POST /api/config
    │ body: {"compensation_dx": 0.002, "robot_host": "192.168.1.200", ...}
    │
FastAPI 后端
    │
    ├── config.update(data)   → 内存立即生效
    ├── config.save()         → 写入 .env 文件
    │
    ▼ 返回 {"ok": true}
```

## 各模块如何使用

```python
# 启动时
config = AppConfig()  # 自动从 .env 加载

# 注入各模块
vm_client = VmClient(host=config.vision_host, port=config.vision_port,
                     timeout=config.vision_timeout)
robot_client = RobotClient(host=config.robot_host, port=config.robot_port)
ai_client = AIClient(base_url=config.ai_base_url, model=config.ai_model,
                     max_tokens=config.ai_max_tokens)
transform = CoordinateTransform(config)

# 运行时 GUI 修改了 compensation_dx
# → config.compensation_dx 立即变为新值
# → 下次 transform.compute_pick_target() 自动用新值
```

## 文件结构

```
src/embodied_agent/
├── config.py             # AppConfig 类
└── ...
```

## .env 示例

```env
# 网络
ROBOT_HOST=192.168.1.152
ROBOT_PORT=8888
VISION_HOST=192.168.1.151
VISION_PORT=8000
SPEECH_URL=http://192.168.1.153:8765
AI_BASE_URL=http://198.18.0.1:1234/v1
WEB_PORT=8080

# AI
AI_MODEL=unsloth/qwen3.5-2b
AI_MAX_TOKENS=5000

# 坐标解算
CAMERA_TO_SUCTION_DX=0.0
CAMERA_TO_SUCTION_DY=0.0
COMPENSATION_DX=0.0
COMPENSATION_DY=0.0
WORK_Z=0.10
CAPTURE_POSITIONS=3

# 运动
SAFE_HEIGHT=0.15
DESCEND_DISTANCE=0.05
ROBOT_SPEED_DEFAULT=0.10
```
