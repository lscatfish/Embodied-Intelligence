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
    speech_url: str = "http://192.168.1.153:8765"
    ai_base_url: str = "http://198.18.0.1:1234/v1"
    web_host: str = "0.0.0.0"
    web_port: int = 8080
    web_open: bool = True  # serve 启动后是否自动打开浏览器

    # ─── AI 大模型 ───
    ai_model: str = "unsloth/qwen3.5-2b"
    ai_api_key: str = "not-needed"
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
    # 抓放高度全部相对工作高度推导（OpenCV=标定层 anchor_z ≈物块顶面；VM=work_z）：
    # hover = 工作高度 + hover_clearance；下降终点 = 工作高度 + pick_press_offset。
    # 旧绝对值配置（safe_height/descend_distance）因台面变化过期曾致撞机（issue #125 撞机修复）。
    hover_clearance: float = 0.05  # 抓放 hover 相对工作高度的抬升余量（米，>0 保证轨迹高于物块顶）
    pick_press_offset: float = -0.005  # 下降终点相对工作高度的偏移（米，负值=轻压弹簧保证吸附密封）
    # 吸盘时序（issue #162）：Lua 端 DO 切换后仅 0.5s 盲等且无真空传感器反馈，
    # 残压/真空建立不足时立即 ascend 会把物块带上移、中途掉落。这里在 Python 侧追加 settle。
    release_settle_s: float = 1.5  # release 完成后到 ascend 的等待（秒，叠加 Lua 0.5s 共 2.0s）
    grip_settle_s: float = 0.5  # grip 完成后到 ascend 的等待（秒，叠加 Lua 0.5s 共 1.0s）
    # 软限幅（目标预检，不监控轨迹）：Z 下限 = 极限层，低于它的目标位姿一律拒绝
    z_lower_m: float = 0.0

    # ─── 速度挡位（issue #138，五挡 VERY_SLOW/SLOW/MEDIUM/FAST/VERY_FAST，倍率 0.25/0.5/1/1.5/2）───
    # 按业务动作分段配置；默认全 MEDIUM（倍率 1.0 = 原固定速度），部署后行为与改造前一致。
    # 真机注意事项：从 VERY_SLOW 空载开始逐挡验证后再上调；descend（下降吸/放）是最危险段。
    speed_gear_hover: str = "MEDIUM"  # 抓放接近段（movel 直线到 hover）
    speed_gear_descend: str = "MEDIUM"  # 下降吸/放段（共享，pick/place 同为最危险段）
    speed_gear_ascend: str = "MEDIUM"  # 抬升段
    speed_gear_travel: str = "MEDIUM"  # 空载长距离移动（观察位/回原点/坐标移动）；点动 move_rel/rotate_rel 不受影响
    speed_gear_calibration: str = "SLOW"  # 标定扫点/偏移校核的移动（慢速优先）

    # ─── 标定质量门（issue #190，GUI 九点标定 anchor 校验链）───
    anchor_min_drop_m: float = 0.05  # anchor 校验：anchor 位姿 z 须比观察位 z 至少低该值（米），防观察位直接 anchor
    sweep_min_confirmed_ratio: float = 0.67  # finish 质量门：confirmed 点占比低于该值时警告复核（不阻断）

    # ─── 视觉参数 ───
    vision_backend: str = "vm"  # "vm" | "opencv"：检测后端切换
    vision_timeout: float = 5.0
    image_dir: str = "./data/images"
    vision_capture_cmd: str = "CAPTURE"  # VM 拍照分支命令名（联调对齐）
    vm_protocol: str = "v2"  # VM 协议策略（vision/protocol.py），视觉侧改协议时切换

    # ─── 语音参数 ───
    speech_assets_dir: str = "./assets/speech"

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
                "hover_clearance": self.hover_clearance,
                "pick_press_offset": self.pick_press_offset,
                "release_settle_s": self.release_settle_s,
                "grip_settle_s": self.grip_settle_s,
                "z_lower_m": self.z_lower_m,
                "speed_gear_hover": self.speed_gear_hover,
                "speed_gear_descend": self.speed_gear_descend,
                "speed_gear_ascend": self.speed_gear_ascend,
                "speed_gear_travel": self.speed_gear_travel,
                "speed_gear_calibration": self.speed_gear_calibration,
            },
            "标定": {
                "anchor_min_drop_m": self.anchor_min_drop_m,
                "sweep_min_confirmed_ratio": self.sweep_min_confirmed_ratio,
            },
            "视觉": {
                "vision_backend": self.vision_backend,
                "vision_timeout": self.vision_timeout,
                "image_dir": self.image_dir,
                "vision_capture_cmd": self.vision_capture_cmd,
                "vm_protocol": self.vm_protocol,
            },
            "语音": {
                "speech_url": self.speech_url,
                "speech_assets_dir": self.speech_assets_dir,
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
