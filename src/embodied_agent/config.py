# SPDX-License-Identifier: Apache-2.0
"""统一配置层。所有 IP、端口与运行参数集中管理，从 .env 加载。"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings

from embodied_agent.env_edit import update_env
from embodied_agent.net.speech_endpoints import DEFAULT_SPEECH_ENDPOINTS

# 配置面板分组渲染顺序（issue #227：标定/日志字面交换，标定垫底）。
# 中文键即配置面板分组名，locale 翻译表 configPanel.groups.* 与设计文档须与之对齐。
# to_groups() 按此顺序返回；新增分组须同时登记到此元组。
CONFIG_GROUP_KEYS: tuple[str, ...] = (
    "网络",
    "AI 大模型",
    "坐标解算",
    "运动参数",
    "日志",
    "视觉",
    "语音",
    "任务",
    "标定",
)


class AppConfig(BaseSettings):
    """统一配置。所有字段可在 GUI 中调整并持久化到 .env。"""

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}

    # ─── 网络配置 ───
    robot_host: str = "192.168.1.152"
    robot_port: int = 8888
    vision_host: str = "192.168.1.151"
    vision_port: int = 8000
    # issue #410 drift 修复：PC 端推理 = 本机服务，默认统一为 127.0.0.1
    # （原默认 192.168.1.153 是历史残留，与 gui 旧硬编码 PC_SPEECH_URL 不一致）；
    # 端点唯一权威定义见 net/speech_endpoints.py::SpeechEndpoints
    speech_url: str = DEFAULT_SPEECH_ENDPOINTS.pc_url
    ai_base_url: str = "http://198.18.0.1:1234/v1"
    web_host: str = "0.0.0.0"
    web_port: int = 8080
    web_open: bool = True  # serve 启动后是否自动打开浏览器

    # ─── AI 大模型 ───
    ai_model: str = "unsloth/qwen3.5-2b"
    ai_api_key: str = "not-needed"
    ai_max_tokens: int = 8000
    ai_temperature: float = 0.0
    # 单次请求超时（秒）：deepseek-flash 四图实测正常 2~3s、网络抖动最差 16.7s
    # （2026-09-26 六局/09-27 复测），25s = 最差值 1.5 倍余量；项目无自动重试，
    # 超时即失败，过宽（旧 120s）挂起时白等两分钟
    ai_timeout_s: float = 25.0
    # 任务卡识别模式（部署级，GUI 不编辑）：upright = 本地小模型正/倒二分判断 +
    # 180° 转正后单图识别；quadrant = 四旋转同图一次直读（适配云端强模型，实测
    # deepseek-flash 20/20 全对，本地 2B 四图 OCR 丢行不适用）。思考关闭开关：
    # deepseek-flash 默认开思考须显式 disabled，LM Studio 实测忽略该参数
    ai_card_mode: Literal["upright", "quadrant"] = "upright"
    ai_thinking_disabled: bool = True
    # ─── 双端点延迟对冲（部署级，GUI 不编辑，重启生效；2026-09-27 千问实测背书）───
    # 主端点无应答过 hedge 时限（或快败）→ 补发备端点，先成功者胜，落选取消。
    # 备端点须为强模型（quadrant 四图）；qwen3.8-flash 四图 10/10、场景 4/4 实测
    ai_hedge_enabled: bool = False
    ai_secondary_base_url: str = ""  # 如 https://dashscope.aliyuncs.com/compatible-mode/v1
    ai_secondary_model: str = ""  # 如 qwen3.8-flash
    ai_secondary_api_key: str = ""  # 备端点单独 key（.env 配置，不入库）
    ai_hedge_delay_s: float = 7.0  # 主端点无应答多久后补发（秒）

    # ─── 坐标解算 ───
    camera_to_suction_dx: float = 0.0
    camera_to_suction_dy: float = 0.0
    work_z: float = 0.10
    capture_positions: int = 3

    # ─── 运动参数 ───
    # 抓放高度全部相对工作高度推导（OpenCV=逐检测估高 Z；VM=work_z）：
    # hover = 工作高度 + hover_clearance；下降终点 = 本块检测 Z（OpenCV）/ work_z（VM）。
    # 旧绝对值配置（safe_height/descend_distance）因台面变化过期曾致撞机（issue #125 撞机修复）。
    hover_clearance: float = 0.05  # 抓放 hover 相对工作高度的抬升余量（米，>0 保证轨迹高于物块顶）
    # 吸取下压量：下降终点压过检测 Z 的量，作吸盘弹簧安全余量（估高面积口径
    # 后偏早停根因已消除，#639；余量保留兜底现场不确定因素，GUI 设置页可调，
    # 行程约 1cm）。仅 OpenCV 链生效。
    grip_press_m: float = 0.004
    # 放置下压量：放置目标 z = 槽底 + 块高 − 本值。放置目标复用 anchor「压紧口径」，
    # 而实际持块时吸盘只带吸取压缩量（吸住后部分回弹），比 anchor 人工压紧量小，
    # 停在锚定高度时块底未贴槽底、释放后留隙下坠——本值把该差额压回（由吸盘
    # 弹性收缩吸收）。默认 0 = 不改变既有放置高度；GUI 设置页可调。仅 OpenCV 链生效。
    place_press_m: float = 0.0
    # 吸盘时序（issue #162）：Lua 端 DO 切换后仅 0.5s 盲等且无真空传感器反馈，
    # 残压/真空建立不足时立即 ascend 会把物块带上移、中途掉落。这里在 Python 侧追加 settle。
    release_settle_s: float = 1.5  # release 完成后到 ascend 的等待（秒，叠加 Lua 0.5s 共 2.0s）
    grip_settle_s: float = 0.5  # grip 完成后到 ascend 的等待（秒，叠加 Lua 0.5s 共 1.0s）
    # 软限幅（目标预检，不监控轨迹）：Z 下限 = 极限层，低于它的目标位姿一律拒绝
    z_lower_m: float = 0.0

    # ─── 旧五项运动配置（仅供 runtime_config 首次迁移，不再由通用设置页编辑）───
    speed_gear_hover: str = "MEDIUM"  # 抓放接近段（movel 直线到 hover）
    speed_gear_descend: str = "MEDIUM"  # 下降吸/放段（共享，pick/place 同为最危险段）
    speed_gear_ascend: str = "MEDIUM"  # 抬升段
    speed_gear_travel: str = "MEDIUM"  # 空载长距离移动（观察位/回原点/坐标移动）；点动 move_rel/rotate_rel 不受影响
    speed_gear_calibration: str = "SLOW"  # 标定扫点/偏移校核的移动（慢速优先）

    # ─── 标定质量门（issue #190，GUI 九点标定 anchor 校验链）───
    anchor_min_drop_m: float = 0.05  # anchor 校验：anchor 位姿 z 须比观察位 z 至少低该值（米），防观察位直接 anchor
    sweep_min_confirmed_ratio: float = 0.67  # finish 质量门：confirmed 点占比低于该值时警告复核（不阻断）

    # ─── 全局相机模型（issue #590；焦距自动估计 issue #1811）───
    # 求解归一化初值（px）：结构化 DLT 去畸变的归一化尺度（主点取画面中心），
    # 不代表镜头真实焦距——finish 时由多档扫点自动估计有效像素焦距（估计通过后
    # 模型发布估计值并随档诊断；估计不稳定/不可辨识不发布、不回填本值伪装成功）。
    # 零畸变候选下本值只决定去畸变迭代域，几何与估计焦距逐点不变。换相机/镜头时
    # 无需测量填写；仅 .env 可改（不在 GUI 设置表单展示，issue #1811 裁决），提交后
    # 只影响下一次求解，已发布模型与指纹不变。
    camera_focal_px: float = (
        3458.3603824982224  # 缺省与 simulator/render/camera.py 内参成对（issue #640/#1904 实机实测，仅作归一化初值）
    )
    # 标定求解是否解畸变（issue #670 期 1）：False = 跳过畸变优化（Nelder-Mead）、
    # 直接零畸变结构求解。finish 时活读 config（与 camera_focal_px 同款），加入
    # config_committer 热生效组（live）。
    camera_distortion_solve: bool = True
    # 运行时是否启用存档畸变参数（issue #670 期 1）：False = 一切像素→世界解算按
    # 零畸变（effective_camera_model 等效视图 + 等效指纹）。**仅 .env，重启生效**
    # （backend 构造期捕获）——不进 config_committer GUI 白名单，避免「指纹活读已
    # 翻转、backend 未重启未翻转」的不一致窗口。
    camera_distortion_apply: bool = True
    block_edge_mm: float = 30.0  # 方块顶面边长（mm，单目估高尺寸先验；卡尺量一次）
    camera_tier_raises_m: str = "0.0,0.05,0.10"  # 多高度标定各档抬升（米，逗号分隔，含标准高度 0）
    camera_tier_step_scale: float = 0.0  # 抬高档扫点步距放大倍率（0=按几何距离比自动放大；>0 固定倍率覆盖，US23）

    # ─── 视觉参数 ───
    vision_backend: Literal["vm", "opencv"] = "vm"  # 检测后端切换
    vision_capture_backend: Literal["vm", "mvs"] = "vm"  # 采图后端；默认保留既有 VM 行为
    vision_timeout: float = 5.0
    image_dir: str = "./data/images"
    vision_capture_cmd: str = "CAPTURE"  # VM 拍照分支命令名（联调对齐）
    vm_protocol: str = "v2"  # VM 协议策略（vision/vm/protocol.py），视觉侧改协议时切换
    mvs_python_path: str = ""  # MVS SDK Samples/Python/MvImport；空值从 MVCAM_COMMON_RUNENV 推导
    mvs_camera_serial: str = ""  # 优先设备选择器；空值允许用 IP 或唯一设备
    mvs_camera_ip: str = ""  # 次设备选择器；与序列号同时配置时必须匹配同一相机
    mvs_capture_timeout_ms: int = 3000

    # ─── 语音参数 ───
    speech_assets_dir: str = "./assets/speech"
    # 语音推理位置：pc（PC 端推理，现状，推理在 PC）/ box（盒子端推理，语音服务部署在 AI 盒子，CPU 推理）
    speech_inference_location: str = "pc"
    # 盒子端推理时盒子语音服务 IP（SpeechClient 指向 http://<box_ip>:9765）
    speech_box_ip: str = ""

    # ─── 任务参数 ───
    task_timeout_s: float = 300
    # 任务测量光心归中双拍（issue #673，期 5）：开 = 三处测量（找块/找槽/落槽复检）
    # 粗拍定位→归中→精拍，精度优先（学习会话/标定验收）；关 = 竞速单拍保节拍。
    # 热读（消费方每次测量现读，config_committer live 组）；前提缺失（VM 后端/
    # 模型未发布/平面未存档）时开也自动单拍并留痕。不进模型指纹——归中只改善
    # 观测质量、不改测量数学，补偿经验不因开关翻转作废
    # （不进模型指纹的裁决与边界见 issue #673 评论 2026-08-22：
    #   适用约束「学习会话期间开关保持稳定、禁止会话内翻转混样本」；
    #   重评估触发点「现场验收证明双拍/单拍残差差异超出补偿容差时必须纳入指纹」）
    task_optical_centering_enabled: bool = True

    # ─── 日志 ───
    log_level: str = "INFO"
    log_dir: str = "./data/logs"
    log_ingest_host: str = "0.0.0.0"  # EAI_BOX 日志推送接收监听地址
    log_ingest_port: int = 8081  # EAI_BOX bridge 推送日志的专用端口

    # ─── 点位文件 ───
    waypoint_file: str = "./runtime_config/waypoints.json"
    observation_stations_file: str = "./runtime_config/observation_stations.json"

    def save(self, path: str | Path = ".env") -> None:
        """将当前配置写回 .env（原子持久化，issue #309）。

        只更新本类字段对应的行，原样保留未知行与注释（如 AUBO_SPEECH_* 语音
        子系统配置），不再全量重写文件。编辑与原子落盘委托共享函数
        `env_edit.update_env`（issue #373），断电/崩溃不留半截文件。
        """
        # 值格式化（str(模型值)）是调用方职责，键统一大写以保持追加段的历史写法
        known = {key.upper(): str(value) for key, value in self.model_dump().items()}
        update_env(Path(path), known)

    def to_groups(self) -> dict[str, dict]:
        """按分组返回配置（供 GUI 渲染）。

        分组顺序须与 CONFIG_GROUP_KEYS 一致（issue #227：标定/日志字面交换，标定垫底），
        由 test_group_order_logging_before_calibration 锁定全序。
        """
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
                "work_z": self.work_z,
                "capture_positions": self.capture_positions,
            },
            "运动参数": {
                "hover_clearance": self.hover_clearance,
                "grip_press_m": self.grip_press_m,
                "place_press_m": self.place_press_m,
                "release_settle_s": self.release_settle_s,
                "grip_settle_s": self.grip_settle_s,
                "z_lower_m": self.z_lower_m,
            },
            "日志": {
                "log_level": self.log_level,
                "log_dir": self.log_dir,
                "log_ingest_host": self.log_ingest_host,
                "log_ingest_port": self.log_ingest_port,
            },
            "视觉": {
                "vision_backend": self.vision_backend,
                "vision_capture_backend": self.vision_capture_backend,
                "vision_timeout": self.vision_timeout,
                "image_dir": self.image_dir,
                "vision_capture_cmd": self.vision_capture_cmd,
                "vm_protocol": self.vm_protocol,
                "mvs_python_path": self.mvs_python_path,
                "mvs_camera_serial": self.mvs_camera_serial,
                "mvs_camera_ip": self.mvs_camera_ip,
                "mvs_capture_timeout_ms": self.mvs_capture_timeout_ms,
            },
            "语音": {
                "speech_url": self.speech_url,
                "speech_assets_dir": self.speech_assets_dir,
            },
            "任务": {
                "task_timeout_s": self.task_timeout_s,
                "task_optical_centering_enabled": self.task_optical_centering_enabled,  # issue #673：测量双拍开关（热读）
            },
            "标定": {
                "anchor_min_drop_m": self.anchor_min_drop_m,
                "sweep_min_confirmed_ratio": self.sweep_min_confirmed_ratio,
                # camera_focal_px 不进设置表单（issue #1811）：求解归一化初值由扫点
                # 自动估计有效焦距取代，用户无需测量填写；仅 .env 可改
                "camera_distortion_solve": self.camera_distortion_solve,  # issue #670：标定求解是否解畸变（finish 活读）
                "block_edge_mm": self.block_edge_mm,
                "camera_tier_raises_m": self.camera_tier_raises_m,
                "camera_tier_step_scale": self.camera_tier_step_scale,
            },
        }
