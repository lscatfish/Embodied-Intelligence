"""仿真器工具头安装参数（ADR 0018）：`simulator.yaml` 加载与内置默认值。

工具头安装几何全真模拟真实安装（issue #456）：
- 相机：法兰局部系位置偏移 (dx, dy, dz) + 光轴小倾角 (rx, ry) 五参数；
- 吸盘：安装点下垂距离 mount_drop（法兰局部 +Z，即工作方向）+ 轴向小倾角
  (tilt_sx, tilt_sy) + 静止长度 rest_length。

持久化在仓库根 `simulator.yaml`（仿真器专属，手工编辑、长期保存）——刻意不进
根 `.env`（其与真机共读，仿真专属参数会污染真机配置面），不走 CLI 选项（不便
现场反复调参）。文件缺失时全部取内置默认值；未知键/非法 YAML 抛 SimulatorError，
不兜底。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from simulator.errors import SimulatorError
from simulator.spring import SUCTION_REST_LENGTH

# 默认配置文件路径：锚定仓库根（本文件位于 <root>/src/simulator/mount.py），
# 不随启动工作目录漂移（ADR 0018：手工编辑、长期保存、重启生效）
MOUNT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "simulator.yaml"

# 相机安装偏移内置默认（米/弧度）：dx=0.10 是占位值，待真机实测替换（ADR 0018）
CAMERA_DX_DEFAULT = 0.10

_CAMERA_KEYS = ("dx", "dy", "dz", "rx", "ry")
_SUCTION_KEYS = ("mount_drop", "tilt_sx", "tilt_sy", "rest_length")


@dataclass(frozen=True)
class ToolheadMount:
    """工具头安装参数（法兰局部系；长度米、角度弧度）。"""

    camera_dx: float = CAMERA_DX_DEFAULT
    camera_dy: float = 0.0
    camera_dz: float = 0.0
    camera_rx: float = 0.0
    camera_ry: float = 0.0
    suction_mount_drop: float = 0.0
    suction_tilt_sx: float = 0.0
    suction_tilt_sy: float = 0.0
    suction_rest_length: float = SUCTION_REST_LENGTH


def _read_section(data: dict, section: str, keys: tuple[str, ...], path: Path) -> dict[str, float]:
    raw = data.get(section, {})
    if not isinstance(raw, dict):
        raise SimulatorError(f"{path}: `{section}` 节必须是键值映射")
    unknown = sorted(set(raw) - set(keys))
    if unknown:
        raise SimulatorError(f"{path}: `{section}` 节存在未知键 {unknown}（合法键：{list(keys)}）")
    values: dict[str, float] = {}
    for key, value in raw.items():
        # bool 是 int 子类但语义非法（YAML `dx: true` 不是数值），显式拒绝
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise SimulatorError(f"{path}: `{section}.{key}` 必须是数值，得到 {value!r}")
        values[key] = float(value)
    return values


def load_toolhead_mount(path: Path = MOUNT_CONFIG_PATH) -> ToolheadMount:
    """加载工具头安装参数；文件缺失返回内置默认，非法内容抛 SimulatorError。"""
    if not path.exists():
        return ToolheadMount()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SimulatorError(f"{path}: YAML 解析失败：{exc}") from exc
    if data is None:
        return ToolheadMount()
    if not isinstance(data, dict):
        raise SimulatorError(f"{path}: 顶层必须是键值映射（camera/suction 两节）")
    unknown_sections = sorted(set(data) - {"camera", "suction"})
    if unknown_sections:
        raise SimulatorError(f"{path}: 存在未知节 {unknown_sections}（合法节：camera/suction）")
    camera = _read_section(data, "camera", _CAMERA_KEYS, path)
    suction = _read_section(data, "suction", _SUCTION_KEYS, path)
    return ToolheadMount(
        camera_dx=camera.get("dx", CAMERA_DX_DEFAULT),
        camera_dy=camera.get("dy", 0.0),
        camera_dz=camera.get("dz", 0.0),
        camera_rx=camera.get("rx", 0.0),
        camera_ry=camera.get("ry", 0.0),
        suction_mount_drop=suction.get("mount_drop", 0.0),
        suction_tilt_sx=suction.get("tilt_sx", 0.0),
        suction_tilt_sy=suction.get("tilt_sy", 0.0),
        suction_rest_length=suction.get("rest_length", SUCTION_REST_LENGTH),
    )
