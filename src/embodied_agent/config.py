"""统一配置层。所有 IP/端口/偏移量/阈值集中管理，从 .env 加载。"""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings


class AppConfig(BaseSettings):
    """统一配置。所有字段可在 GUI 中调整并持久化到 .env。"""

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}

    # ─── 网络配置 ───
    robot_host: str = "192.168.1.152"
    robot_port: int = 8888
    vision_host: str = "192.168.1.151"
    vision_port: int = 8000
    speech_url: str = "http://192.168.1.101:8765"
    ai_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    web_host: str = "0.0.0.0"
    web_port: int = 8080

    # ─── AI 大模型（阿里云百炼，OpenAI 兼容协议）───
    ai_model: str = "qwen-vl-max"
    ai_api_key: str = "sk-your-dashscope-api-key"
    ai_max_tokens: int = 8000
    ai_temperature: float = 0.0
    ai_timeout_s: float = 120.0

    # ─── 坐标解算 ───
    camera_to_suction_dx: float = 0.0
    camera_to_suction_dy: float = 0.0
    compensation_dx: float = 0.0  # 固定偏移补偿（米/度）——手动兜底；校核流程生成的 offset.json 优先
    compensation_dy: float = 0.0
    compensation_dz: float = 0.0
    compensation_dr: float = 0.0
    work_z: float = 0.10
    capture_positions: int = 3

    # ─── 运动参数 ───
    safe_height: float = 0.15
    descend_distance: float = 0.05
    robot_speed_default: float = 0.10
    robot_speed_precise: float = 0.05
    # 软限幅（目标预检，不监控轨迹）：Z 下限 = 极限层，低于它的目标位姿一律拒绝
    z_lower_m: float = 0.0
    xy_radius_m: float = 0.85  # AUBO-i5 臂展 ~0.924m，留余量

    # ─── 视觉参数 ───
    vision_backend: str = "vm"  # "vm" | "opencv"：检测后端切换
    vision_timeout: float = 5.0
    image_dir: str = "./data/images"
    vision_capture_cmd: str = "CAPTURE"  # VM 拍照分支命令名（联调对齐）
    vm_protocol: str = "v2"  # VM 协议策略（vision/protocol.py），视觉侧改协议时切换

    # ─── 语音参数 ───
    speech_assets_dir: str = "./assets/speech"
    # 语音模式："distributed"=AI 盒子做语音（TCP 连 PC），"local"=PC 做语音（旧架构）
    speech_mode: str = "distributed"

    # ─── 分布式通信（speech_mode=distributed 时生效）───
    distributed_listen_host: str = "0.0.0.0"  # PC 端 TCP 服务端监听地址
    distributed_listen_port: int = 8766  # PC 端 TCP 服务端监听端口
    ai_box_host: str = "192.168.1.101"  # AI 盒子地址（状态展示用，盒子主动连 PC）

    # ─── 任务参数 ───
    task_timeout_s: float = 300

    # ─── 日志 ───
    log_level: str = "INFO"
    log_dir: str = "./data/logs"
    log_ingest_host: str = "0.0.0.0"  # EAI_BOX 日志推送接收监听地址
    log_ingest_port: int = 8081  # EAI_BOX bridge 推送日志的专用端口

    # ─── 点位文件 ───
    waypoint_file: str = "./data/waypoints.json"

    def save(self, path: str | Path = ".env") -> None:
        """将当前配置写回 .env（持久化）。

        只更新本类字段对应的行，原样保留未知行与注释（如 AUBO_SPEECH_* 语音
        子系统配置），不再全量重写文件。
        """
        path = Path(path)
        known = {key.upper(): str(value) for key, value in self.model_dump().items()}
        lines: list[str] = []
        written: set[str] = set()
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                key = None
                if "=" in line and not stripped.startswith("#"):
                    candidate = line.split("=", 1)[0].strip().upper()
                    if candidate in known:
                        key = candidate
                if key is not None:
                    lines.append(f"{key}={known[key]}")
                    written.add(key)
                else:
                    lines.append(line)
        # 文件里还没有的字段追加到末尾
        lines.extend(f"{key}={value}" for key, value in known.items() if key not in written)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def update(self, data: dict) -> None:
        """GUI 调用：批量更新字段，立即生效。"""
        for key, value in data.items():
            if hasattr(self, key):
                field_type = type(getattr(self, key))
                setattr(self, key, field_type(value))

    @property
    def pick_floor_z(self) -> float:
        """抓放最低点（米）= safe_height − descend_distance。

        hover 在 safe_height 再相对下降，最低点由配置唯一决定；
        软限幅校验与 warnings 共用它作为唯一事实来源。
        """
        return self.safe_height - self.descend_distance

    def soft_limit_warnings(self) -> list[str]:
        """软限幅配置矛盾警告（保存不拦、运行时才拒，此处仅提示）。

        z_lower_m 抬过抓放最低点时，所有自动抓放都会在启动前被 RobotService 拒绝。
        """
        if self.z_lower_m > self.pick_floor_z:
            return [
                f"z_lower_m={self.z_lower_m}m 高于抓放最低点 {self.pick_floor_z:.2f}m"
                "（safe_height − descend_distance），所有自动抓放将被拒"
            ]
        return []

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
                "ai_temperature": self.ai_temperature,
                "ai_timeout_s": self.ai_timeout_s,
            },
            "坐标解算": {
                "camera_to_suction_dx": self.camera_to_suction_dx,
                "camera_to_suction_dy": self.camera_to_suction_dy,
                "compensation_dx": self.compensation_dx,
                "compensation_dy": self.compensation_dy,
                "compensation_dz": self.compensation_dz,
                "compensation_dr": self.compensation_dr,
                "work_z": self.work_z,
                "capture_positions": self.capture_positions,
            },
            "运动参数": {
                "safe_height": self.safe_height,
                "descend_distance": self.descend_distance,
                "robot_speed_default": self.robot_speed_default,
                "robot_speed_precise": self.robot_speed_precise,
                "z_lower_m": self.z_lower_m,
                "xy_radius_m": self.xy_radius_m,
            },
            "视觉": {
                "vision_backend": self.vision_backend,
                "vision_timeout": self.vision_timeout,
                "image_dir": self.image_dir,
                "vision_capture_cmd": self.vision_capture_cmd,
                "vm_protocol": self.vm_protocol,
            },
            "语音": {
                "speech_mode": self.speech_mode,
                "speech_url": self.speech_url,
                "speech_assets_dir": self.speech_assets_dir,
            },
            "分布式": {
                "speech_mode": self.speech_mode,
                "distributed_listen_host": self.distributed_listen_host,
                "distributed_listen_port": self.distributed_listen_port,
                "ai_box_host": self.ai_box_host,
            },
            "任务": {
                "task_timeout_s": self.task_timeout_s,
            },
            "日志": {
                "log_level": self.log_level,
                "log_dir": self.log_dir,
                "log_ingest_host": self.log_ingest_host,
                "log_ingest_port": self.log_ingest_port,
            },
        }
