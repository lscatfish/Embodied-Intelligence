# SPDX-License-Identifier: Apache-2.0
"""配置事务管家（issue #309）：.env 更新的唯一入口。

铁律链：收 patch → pydantic 整候选验证（未知字段/非法值整批拒绝）→ 类型安全 diff →
按字段分类表热应用 → **热应用全成才提交**（先换内存再落盘 .env）→ 结构化结果。

为什么是这个顺序：热应用先于提交——先落盘的反序在热应用中途失败时留下
「磁盘新、运行时半旧」，重启后配置悄悄变化（母票 #297 明令禁止）；先应用则任何失败
都让磁盘与配置对象保持旧值。提交内部先换内存再落盘——「磁盘新、运行时旧」
结构性不可能；仅落盘失败时「内存新、磁盘旧」（重启回退旧值），显式抛
ConfigPersistError，不静默。

字段分类表（FIELD_CLASSES）是显式穷举：每个字段归属 推 AI/语音/视觉/机器人、
读 live（消费方每次用时现读，换内存即生效）、需重启（构造期捕获，不伪装成热生效）
之一；tests/embodied_agent/agent/test_config_committer.py::test_every_field_classified 强制全覆盖，
新增字段不登记就红。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from embodied_agent.config import AppConfig

# ─── 字段分类表 ───
# 热应用目标：该字段变化时需把候选配置推给对应外设客户端
_APPLY_AI = ("ai_base_url", "ai_model", "ai_api_key", "ai_max_tokens", "ai_temperature", "ai_timeout_s")
_APPLY_SPEECH = ("speech_url",)
_APPLY_VISION = ("vision_host", "vision_port", "vision_timeout", "image_dir")
_APPLY_ROBOT = ("robot_host", "robot_port")
# 读 live：消费方每次用时现读 AppConfig（RobotService 软限位/挡位、坐标解算、
# 标定质量门、语音路由等），提交换内存即生效，无需推送
_READ_LIVE = (
    "camera_to_suction_dx",
    "camera_to_suction_dy",
    "work_z",
    "capture_positions",
    "hover_clearance",
    "grip_press_m",
    "place_press_m",
    "release_settle_s",
    "grip_settle_s",
    "z_lower_m",
    "speed_gear_hover",
    "speed_gear_descend",
    "speed_gear_ascend",
    "speed_gear_travel",
    "speed_gear_calibration",
    "anchor_min_drop_m",
    "sweep_min_confirmed_ratio",
    "camera_focal_px",  # issue #1811：求解归一化初值（非镜头标称），finish 活读、只影响下一次求解
    "camera_distortion_solve",  # issue #670：finish 时活读（标定是否解畸变），与 focal 同组
    "camera_tier_raises_m",
    "camera_tier_step_scale",
    "speech_inference_location",
    "speech_box_ip",
    "task_optical_centering_enabled",  # issue #673：任务测量双拍，找块/找槽/复检入口每次现读
)
# 需重启：构造期捕获，无活读取路径，诚实归类（不伪装成热生效）。
# 注意 log_level / task_timeout_s 目前在 src 中没有任何消费方（完全未接线）——
# 归 restart 是最不撒谎的分类；将来接线时应按实际消费方式重新归类。
_RESTART = (
    "web_host",
    "web_port",
    "web_open",
    "log_level",
    "log_dir",
    "log_ingest_host",
    "log_ingest_port",
    "vision_backend",
    "vision_capture_backend",
    "vision_capture_cmd",
    "ai_card_mode",  # 构造期注入 AIClient（部署级，GUI 不编辑）；改模式需重启
    "ai_thinking_disabled",
    # 双端点延迟对冲（部署级，构造期注入 HedgedAIClient，重启生效）
    "ai_hedge_enabled",
    "ai_secondary_base_url",
    "ai_secondary_model",
    "ai_secondary_api_key",
    "ai_hedge_delay_s",
    "vm_protocol",
    "mvs_python_path",
    "mvs_camera_serial",
    "mvs_camera_ip",
    "mvs_capture_timeout_ms",
    "speech_assets_dir",
    "waypoint_file",
    "observation_stations_file",
    "task_timeout_s",
    "block_edge_mm",  # cli 组装 OpenCVDetectBackend 时捕获（单目估高尺寸先验）
    "camera_distortion_apply",  # issue #670：仅 .env 重启生效（backend 构造期捕获），不进 GUI 白名单
)

FIELD_CLASSES: dict[str, str] = {
    **{key: "ai" for key in _APPLY_AI},
    **{key: "speech" for key in _APPLY_SPEECH},
    **{key: "vision" for key in _APPLY_VISION},
    **{key: "robot" for key in _APPLY_ROBOT},
    **{key: "live" for key in _READ_LIVE},
    **{key: "restart" for key in _RESTART},
}

# 热应用固定顺序：确定性优先，便于结果与日志复述
_APPLY_ORDER = ("ai", "speech", "vision", "robot")

# 外设热应用 callable：收完整候选 AppConfig，自行取所需字段；抛异常即热应用失败
ConfigApplier = Callable[[AppConfig], Awaitable[None]]


class ConfigPatchError(ValueError):
    """patch 验证失败（未知字段 / 非法值）：整批拒绝，什么都不发生。路由转 400。"""


class ConfigApplyError(RuntimeError):
    """热应用失败：未提交——磁盘与配置对象保持旧值。路由转 502。"""


class ConfigPersistError(OSError):
    """落盘失败：已热应用并换入内存，但 .env 未更新（重启后回退旧值）。路由转 500。"""


@dataclass(frozen=True)
class ConfigCommitResult:
    """一次提交的结构化结果；需重启字段显式列出，不伪装成已热生效。"""

    changed: tuple[str, ...]
    applied: tuple[str, ...]
    restart_required: tuple[str, ...]


class ConfigCommitter:
    """配置事务唯一拥有者；REST/debug adapter 只提交 patch 并映射结果。"""

    def __init__(
        self,
        config: AppConfig,
        *,
        env_path: str | Path = ".env",
        appliers: Mapping[str, ConfigApplier],
        logger=None,
    ) -> None:
        self._config = config
        self._env_path = Path(env_path)
        self._appliers = dict(appliers)
        self._logger = logger
        self._lock = asyncio.Lock()

    @property
    def config(self) -> AppConfig:
        return self._config

    async def commit(self, patch: Mapping[str, Any]) -> ConfigCommitResult:
        """验证 → diff → 热应用 → 全成才提交（先换内存再落盘）。同一把锁序列化并发提交。"""
        async with self._lock:
            candidate = self._validate(patch)
            changed = tuple(key for key in patch if getattr(candidate, key) != getattr(self._config, key))
            if not changed:
                return ConfigCommitResult(changed=(), applied=(), restart_required=())

            targets = [name for name in _APPLY_ORDER if any(FIELD_CLASSES[key] == name for key in changed)]
            applied: list[str] = []
            for name in targets:
                apply = self._appliers.get(name)
                if apply is None:
                    raise ConfigApplyError(f"热应用目标 {name} 未接线；配置未提交")
                try:
                    await apply(candidate)
                except Exception as exc:
                    raise ConfigApplyError(
                        f"热应用到 {name} 失败（已成功: {', '.join(applied) or '无'}）；"
                        f"配置未提交，磁盘与运行时配置保持旧值: {exc}"
                    ) from exc
                applied.append(name)

            # 全成才提交：先换内存再落盘——「磁盘新、运行时旧」结构性不可能
            for key in changed:
                setattr(self._config, key, getattr(candidate, key))
            try:
                await asyncio.to_thread(self._config.save, self._env_path)
            except OSError as exc:
                raise ConfigPersistError(
                    f"配置已热应用并换入内存，但 .env 落盘失败（重启后将回退旧值）: {exc}"
                ) from exc

            restart = tuple(key for key in changed if FIELD_CLASSES[key] == "restart")
            result = ConfigCommitResult(changed=changed, applied=tuple(applied), restart_required=restart)
            self._log(
                "config_commit",
                f"配置已提交（变更 {list(changed)}，热应用 {applied or '无'}，需重启 {list(restart) or '无'}）",
            )
            return result

    def _validate(self, patch: Mapping[str, Any]) -> AppConfig:
        unknown = sorted(set(patch) - set(AppConfig.model_fields))
        if unknown:
            raise ConfigPatchError(f"未知配置字段: {', '.join(unknown)}")
        try:
            return AppConfig.model_validate({**self._config.model_dump(), **dict(patch)})
        except ValidationError as exc:
            detail = "; ".join(f"{'.'.join(str(loc) for loc in e['loc'])}: {e['msg']}" for e in exc.errors())
            raise ConfigPatchError(f"非法配置值: {detail}") from exc

    def _log(self, action: str, message: str) -> None:
        if self._logger is not None:
            self._logger.log("config", action, message)


__all__ = [
    "FIELD_CLASSES",
    "ConfigApplyError",
    "ConfigCommitResult",
    "ConfigCommitter",
    "ConfigPatchError",
    "ConfigPersistError",
]
