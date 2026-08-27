# SPDX-License-Identifier: Apache-2.0
"""仿真器安装与碰撞阈值参数（`simulator.yaml` 加载，ADR 0018 / issue #444 票 06）。

工具头安装几何全真模拟真实安装（issue #456）：
- 相机：法兰局部系位置偏移 (dx, dy, dz) + 安装姿态角 (rx, ry, rz) 六参数
  （rx/ry 为光轴小倾角；rz 为绕法兰安装轴的物理安装转角，全角度合法，
  issue #533）+ 镜头畸变系数 (k1, k2, p1, p2, k3)（OpenCV 惯例次序，缺省
  全 0 = 无畸变，issue #504）；
- 吸盘：安装点下垂距离 mount_drop（法兰局部 +Z，即工作方向）+ 轴向小倾角
  (tilt_sx, tilt_sy) + 静止长度 rest_length。

运动碰撞钳制超限阈值（issue #444 票 06）：`collision` 节，穿透深度/法向接触力
上限（超限只落 sim 内部日志，不回任何协议错误码）。

环境光档（#795 双光源模型；原 #747 / #752 PR-2 整档光影模式拆分）：`lighting` 节，
键 `preset` = 环境光档预设 id（WebGL 场景 `web/static/scene/lights.js` 的
LIGHTING_PRESETS 键：default 标准顶光 / dim 压暗 / ambient_only 残余环境光，
默认 `default`）。**预设表唯一数据源在 JS 侧 lights.js，Python 不复制清单**——
本模块只做「非空字符串」级别的校验（值非法/空串抛 SimulatorError，不静默回落）；
预设 id 的最终合法性由 JS 在出图时校验（未知 id 在下次出图时抛 SimulatorError）。
`lighting` 节**只作环境光层启动初值**：面板切换环境档改运行态（渲染器
set_lighting），**不写回 simulator.yaml**（无「面板修改写回 yaml」的既有通用路径，
不新造写回机制）。腕部光层无 yaml 入口——开关唯一源 = DO_00 协议（runner 以
world.toolhead.light_on 为启动初值，LIGHT_ON/LIGHT_OFF 命令运行期切换）。

表面材质（issue #742 / #752 PR-3）：`materials` 节，键 = surface 白名单
（`table` 桌面 / `tray_board` 托盘板，**服务端单一来源在 `_MATERIAL_SURFACES`**，
面板 API 校验同源 import），值 = 材质档案名（仓库根 `simulator_materials/<名>.json`，
glTF metallic-roughness 参数模型的唯一数据源——Python 不复制档案参数，JS 经静态
路由 `/materials/` 按需 fetch）。缺省取内置默认（table=painted_steel、
tray_board=tray_default）；未知 surface / 值非字符串/空串抛 SimulatorError。与
`lighting` 同口径：**只作启动初值，面板切换材质不写回 yaml**。

持久化在仓库根 `simulator.yaml`（仿真器专属）——刻意不进根 `.env`（其与真机共读，
仿真专属参数会污染真机配置面），不走 CLI 选项。**调参 = 面板实时调节 + 显式保存
写回（issue #469）**：面板滑块调运行态（相机字段直写 + 吸盘 rematerialize，不自动
落盘），「保存」按钮经 `save_toolhead_mount` 把当前参数写回 YAML（ruamel round-trip
保留注释/格式）；「重置为文件值」重读。文件缺失时全部取内置默认值；未知键/非法
YAML 抛 SimulatorError，不兜底。本模块是 `simulator.yaml` 的唯一加载入口：顶层节
白名单（camera/suction/collision/lighting）在此维护，`load_sim_config` 统一做文件
读 + YAML 解析 + 顶层校验，各节 loader（load_toolhead_mount / load_collision_limits
/ load_lighting_preset）只解析自己关心的节；写回只写 camera/suction 两节的合法键。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
from ruamel.yaml import YAML, YAMLError

from simulator.render.camera import validate_distortion
from simulator.world.entities import CAMERA_DX_DEFAULT
from simulator.world.errors import SimulatorError
from simulator.world.spring import SUCTION_REST_LENGTH

# 默认配置文件路径：锚定仓库根（本文件位于 <root>/src/simulator/config/mount.py），
# 不随启动工作目录漂移（ADR 0018：面板实时调节 + 显式保存写回）
MOUNT_CONFIG_PATH = Path(__file__).resolve().parents[3] / "simulator.yaml"

# 运动碰撞钳制超限阈值内置默认（issue #444 票 06）：
# - max_penetration：穿透深度上限（米）。取 MOVE_MAX_POS_STEP（5mm，插值单步推进
#   上限，见 world/world.py）——超过它说明单步内即深穿透（猛撞），正常钳制在一步内截停
#   穿透应 ≤ 一步推进量；
# - max_contact_force：法向接触力上限（牛）。正常抓取下压（弹簧压缩 0.02 → 2N）与
#   放置（块底触板）量级为个位数 N，侧向撞击/压满穿透的冲击力远超。
#   两者均为工程选值（无实物标定），真机实测可调（simulator.yaml 改键，重启生效）。
DEFAULT_MAX_PENETRATION = 0.005
DEFAULT_MAX_CONTACT_FORCE = 50.0

_CAMERA_MOUNT_KEYS = ("dx", "dy", "dz", "rx", "ry", "rz")  # 安装外参（ToolheadMount 消费）
_CAMERA_LENS_KEYS = ("k1", "k2", "p1", "p2", "k3")  # 镜头畸变（load_camera_distortion 消费）
_CAMERA_KEYS = _CAMERA_MOUNT_KEYS + _CAMERA_LENS_KEYS  # camera 节白名单全集
_SUCTION_KEYS = ("mount_drop", "tilt_sx", "tilt_sy", "rest_length")
_COLLISION_KEYS = ("max_penetration", "max_contact_force")
_LIGHTING_KEYS = ("preset",)  # 环境光档预设 id（#795；键集合单一数据源在 JS lights.js）
_RENDER_KEYS = ("engine", "pt_samples")  # 出图引擎与路径追踪采样数（拟真渲染）
# 顶层节白名单（simulator.yaml 唯一加载入口）：camera/suction 归工具头（ADR 0018），
# collision 归运动碰撞钳制超限阈值（issue #444 票 06），lighting 归环境光档预设
# （#795 双光源模型），materials 归表面材质激活名（issue #742 / #752 PR-3），
# render 归出图引擎与路径追踪采样数（拟真渲染）；
# 其余节未知即拒绝
_KNOWN_SECTIONS = ("camera", "suction", "collision", "lighting", "materials", "render")

# 环境光档默认预设 id（对齐 lights.js LIGHTING_PRESETS 的 default 标准顶光）
DEFAULT_LIGHTING_PRESET = "default"

# 可切换材质的 surface 白名单（issue #742 / #752 PR-3，服务端单一来源：面板 API
# 校验 / load_materials 节键校验同源 import；JS 侧 scene/materials.js SURFACES 同集合）
MATERIAL_SURFACES = ("table", "tray_board")

# 材质激活名内置默认（档案参数唯一数据源在 simulator_materials/*.json，这里只有名）
DEFAULT_MATERIALS = {"table": "painted_steel", "tray_board": "tray_default"}

# 出图引擎（拟真渲染，2026-08-24 目标「分不清楚真假」）：raster = 光栅直出（~50ms/帧，
# 面板预览与测试快路径）；pathtrace = 路径追踪（three-gpu-pathtracer：面积光连续软
# 阴影 + IBL 环境 + 蒙特卡洛累积 + 降噪，RTX 5060 Laptop 实测 ~155ms/采样 @
# 3072×2048，16 采样 ≈ 2.5s 纯采样、整帧 ≈ 3.3s 含重建/降噪/收尾）。引擎白名单是服务端单一来源（与 MATERIAL_SURFACES
# 同模式）；面板预览渲染器恒为 raster（交互轮询路径，runner 接线）
RENDER_ENGINES = ("raster", "pathtrace")
DEFAULT_RENDER_ENGINE = "pathtrace"
# 路径追踪默认采样数：16 采样 + 智能降噪在本场景（漫反射为主）已达观感收敛起点；
# 现场可按 GPU 档位在 simulator.yaml `render.pt_samples` 调（8 快噪 / 32 慢净）
DEFAULT_PT_SAMPLES = 16


@dataclass(frozen=True)
class CollisionLimits:
    """运动碰撞钳制超限阈值（simulator.yaml `collision` 节；米/牛）。

    超限 = 碰撞接触中穿透深度 > max_penetration 或法向接触力 > max_contact_force；
    只落 sim 内部日志（含双方实体/量值/仿真时间），不回任何协议错误码（ADR 0019
    决策 5：协议零改动，issue #444 票 06）。
    """

    max_penetration: float = DEFAULT_MAX_PENETRATION
    max_contact_force: float = DEFAULT_MAX_CONTACT_FORCE


@dataclass(frozen=True)
class ToolheadMount:
    """工具头安装参数（法兰局部系；长度米、角度弧度）。"""

    camera_dx: float = CAMERA_DX_DEFAULT
    camera_dy: float = 0.0
    camera_dz: float = 0.0
    camera_rx: float = 0.0
    camera_ry: float = 0.0
    camera_rz: float = 0.0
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


def load_sim_config(path: Path = MOUNT_CONFIG_PATH) -> dict:
    """读 `simulator.yaml` 顶层配置（共享配置加载基础）：YAML 解析 + 顶层节白名单校验。

    文件缺失/空返回 {}（各节回落内置默认）；非法 YAML / 顶层非映射 / 存在未知节
    抛 SimulatorError，不兜底。各节 loader（load_toolhead_mount / load_collision_limits）
    从返回值取自己关心的节并用 `_read_section` 校验该节未知键——文件读与顶层校验
    全仓库只有此处一份实现。
    """
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SimulatorError(f"{path}: YAML 解析失败：{exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise SimulatorError(f"{path}: 顶层必须是键值映射（{_KNOWN_SECTIONS} 各节）")
    unknown_sections = sorted(set(data) - set(_KNOWN_SECTIONS))
    if unknown_sections:
        raise SimulatorError(f"{path}: 存在未知节 {unknown_sections}（合法节：{'/'.join(_KNOWN_SECTIONS)}）")
    return data


def load_toolhead_mount(path: Path = MOUNT_CONFIG_PATH) -> ToolheadMount:
    """加载工具头安装参数；文件缺失返回内置默认，非法内容抛 SimulatorError。"""
    data = load_sim_config(path)
    camera = _read_section(data, "camera", _CAMERA_KEYS, path)
    suction = _read_section(data, "suction", _SUCTION_KEYS, path)
    return ToolheadMount(
        camera_dx=camera.get("dx", CAMERA_DX_DEFAULT),
        camera_dy=camera.get("dy", 0.0),
        camera_dz=camera.get("dz", 0.0),
        camera_rx=camera.get("rx", 0.0),
        camera_ry=camera.get("ry", 0.0),
        camera_rz=camera.get("rz", 0.0),
        suction_mount_drop=suction.get("mount_drop", 0.0),
        suction_tilt_sx=suction.get("tilt_sx", 0.0),
        suction_tilt_sy=suction.get("tilt_sy", 0.0),
        suction_rest_length=suction.get("rest_length", SUCTION_REST_LENGTH),
    )


def load_camera_distortion(path: Path = MOUNT_CONFIG_PATH) -> tuple[float, float, float, float, float]:
    """读 camera 节镜头畸变五键 → 五元组 (k1,k2,p1,p2,k3)。

    镜头畸变系数（OpenCV 惯例）；真机镜头标定后填入 simulator.yaml，默认无畸变。
    与安装参数同节、同白名单校验；文件缺失/键缺省返回全 0（NO_DISTORTION）。
    """
    data = load_sim_config(path)
    camera = _read_section(data, "camera", _CAMERA_KEYS, path)
    return (
        camera.get("k1", 0.0),
        camera.get("k2", 0.0),
        camera.get("p1", 0.0),
        camera.get("p2", 0.0),
        camera.get("k3", 0.0),
    )


def load_collision_limits(path: Path = MOUNT_CONFIG_PATH) -> CollisionLimits:
    """加载运动碰撞钳制超限阈值；文件缺失返回内置默认，非法内容抛 SimulatorError。

    校验：阈值必须非负（穿透深度/接触力为负无物理意义）。
    """
    data = load_sim_config(path)
    values = _read_section(data, "collision", _COLLISION_KEYS, path)
    limits = CollisionLimits(
        max_penetration=values.get("max_penetration", DEFAULT_MAX_PENETRATION),
        max_contact_force=values.get("max_contact_force", DEFAULT_MAX_CONTACT_FORCE),
    )
    if limits.max_penetration < 0 or limits.max_contact_force < 0:
        raise SimulatorError(f"{path}: `collision` 节阈值必须非负（穿透深度/接触力为负无物理意义）")
    return limits


def load_lighting_preset(path: Path = MOUNT_CONFIG_PATH) -> str:
    """加载环境光档预设 id（simulator.yaml `lighting` 节；#795 双光源模型）。

    语义与分工：
    - 文件缺失 / 无 `lighting` 节 / 节内无 `preset` 键 → 返回内置默认 `default`
      （标准顶光，对齐 lights.js LIGHTING_PRESETS 的 default 档）；
    - `preset` 值存在但**非字符串**（数字/bool/列表等）或**空串**（含纯空白）→
      SimulatorError，不静默回落；
    - **预设表唯一数据源在 JS 侧 `web/static/scene/lights.js`（LIGHTING_PRESETS），
      Python 不复制清单**——本函数只做「非空字符串」级别校验，非空字符串（即使
      当前不在 LIGHTING_PRESETS）一律放行；预设 id 的最终合法性由 JS 在出图时
      校验（未知 id 在下次出图时抛 SimulatorError）。只作环境光层启动初值——
      腕部光开关无 yaml 入口（DO_00 协议为源，见 runner）。
    """
    data = load_sim_config(path)
    section = data.get("lighting")
    if section is None:
        return DEFAULT_LIGHTING_PRESET
    if not isinstance(section, dict):
        raise SimulatorError(f"{path}: `lighting` 节必须是键值映射")
    unknown = sorted(set(section) - set(_LIGHTING_KEYS))
    if unknown:
        raise SimulatorError(f"{path}: `lighting` 节存在未知键 {unknown}（合法键：{list(_LIGHTING_KEYS)}）")
    preset = section.get("preset", DEFAULT_LIGHTING_PRESET)
    if not isinstance(preset, str) or not preset.strip():
        raise SimulatorError(
            f"{path}: `lighting.preset` 必须是非空字符串（预设表唯一数据源在 JS 侧 lights.js），得到 {preset!r}"
        )
    return preset


def load_materials(path: Path = MOUNT_CONFIG_PATH) -> dict[str, str]:
    """加载表面材质激活名（simulator.yaml `materials` 节；issue #742 / #752 PR-3）。

    返回 {surface: 材质档案名} 映射。语义与分工：
    - 文件缺失 / 无 `materials` 节 / 节内无任何键 → 返回内置默认
      `{"table": "painted_steel", "tray_board": "tray_default"}`；
    - 节非映射 / 未知键（不在 surface 白名单 `MATERIAL_SURFACES`，即未知
      surface）/ 值非字符串或空串 → SimulatorError，不静默回落；
    - **材质档案参数唯一数据源在仓库根 `simulator_materials/*.json`**（glTF
      metallic-roughness），Python 只存档案名、不复制参数——档案名只做「非空
      字符串」级别校验（镜像 load_lighting_preset 口径），档案是否存在/参数是否
      合法由 JS 侧 scene/materials.js 在应用时校验（坏档案抛错，不兜底）；
    - **只作启动初值**：面板切换材质改运行态（渲染器 set_materials），不写回
      simulator.yaml（与 `lighting` 节同口径，无「面板修改写回 yaml」路径）。
    """
    data = load_sim_config(path)
    section = data.get("materials")
    if section is None:
        return dict(DEFAULT_MATERIALS)
    if not isinstance(section, dict):
        raise SimulatorError(f"{path}: `materials` 节必须是键值映射（surface → 材质档案名）")
    unknown = sorted(set(section) - set(MATERIAL_SURFACES))
    if unknown:
        raise SimulatorError(f"{path}: `materials` 节存在未知表面 {unknown}（合法 surface：{list(MATERIAL_SURFACES)}）")
    if not section:
        return dict(DEFAULT_MATERIALS)
    materials = dict(DEFAULT_MATERIALS)
    for surface, name in section.items():
        if not isinstance(name, str) or not name.strip():
            raise SimulatorError(f"{path}: `materials.{surface}` 必须是非空字符串（材质档案名），得到 {name!r}")
        materials[surface] = name
    return materials


@dataclass(frozen=True)
class RenderConfig:
    """出图渲染配置（simulator.yaml `render` 节；拟真渲染 2026-08-24）。

    engine：出图引擎（`RENDER_ENGINES` 白名单：raster 光栅直出 / pathtrace 路径
    追踪）；pt_samples：路径追踪每帧蒙特卡洛采样数（只随 pathtrace 消费，
    raster 忽略）。
    """

    engine: str = DEFAULT_RENDER_ENGINE
    pt_samples: int = DEFAULT_PT_SAMPLES


def load_render_config(path: Path = MOUNT_CONFIG_PATH) -> RenderConfig:
    """加载出图渲染配置（simulator.yaml `render` 节）。

    语义与分工（镜像 load_lighting_preset / load_materials 口径）：
    - 文件缺失 / 无 `render` 节 → 内置默认（pathtrace 引擎 + DEFAULT_PT_SAMPLES）；
    - 节非映射 / 未知键 → SimulatorError，不静默回落；
    - `engine` 必须在 `RENDER_ENGINES` 白名单（服务端单一来源——JS 侧出图页按
      载荷 engine 字段分支，不另存清单）；`pt_samples` 必须为正整数（bool 拒绝）；
    - 只作 CAPTURE 渲染器启动配置：面板预览渲染器恒为 raster（runner 接线，
      交互轮询路径不吃路径追踪耗时）；运行期无切换通道（引擎是渲染器构造参数，
      改 yaml 重启生效）。
    """
    data = load_sim_config(path)
    section = data.get("render")
    if section is None:
        return RenderConfig()
    if not isinstance(section, dict):
        raise SimulatorError(f"{path}: `render` 节必须是键值映射（engine / pt_samples）")
    unknown = sorted(set(section) - set(_RENDER_KEYS))
    if unknown:
        raise SimulatorError(f"{path}: `render` 节存在未知键 {unknown}（合法键：{list(_RENDER_KEYS)}）")
    engine = section.get("engine", DEFAULT_RENDER_ENGINE)
    if not isinstance(engine, str) or engine not in RENDER_ENGINES:
        raise SimulatorError(
            f"{path}: `render.engine` 必须是出图引擎白名单值（{'/'.join(RENDER_ENGINES)}），得到 {engine!r}"
        )
    pt_samples = section.get("pt_samples", DEFAULT_PT_SAMPLES)
    if isinstance(pt_samples, bool) or not isinstance(pt_samples, int) or pt_samples < 1:
        raise SimulatorError(f"{path}: `render.pt_samples` 必须是正整数（路径追踪采样数），得到 {pt_samples!r}")
    return RenderConfig(engine=engine, pt_samples=pt_samples)


def _load_yaml_roundtrip(path: Path) -> tuple[YAML, dict]:
    """读 YAML 为 round-trip 文档（保存写回共享骨架，#795 评审收敛）：文件缺失 →
    空文档；非法 YAML / 顶层非映射抛 SimulatorError。"""
    yaml_rt = YAML()
    if path.exists():
        try:
            data = yaml_rt.load(path.read_text(encoding="utf-8"))
        except YAMLError as exc:
            raise SimulatorError(f"{path}: YAML 解析失败：{exc}") from exc
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise SimulatorError(f"{path}: 顶层必须是键值映射（{_KNOWN_SECTIONS} 各节）")
    else:
        data = {}
    return yaml_rt, data


def _dump_yaml_roundtrip(yaml_rt: YAML, data: dict, path: Path) -> None:
    """把 round-trip 文档落盘（保存写回共享骨架）：父目录缺失新建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        yaml_rt.dump(data, f)


def save_toolhead_mount(mount: ToolheadMount, path: Path = MOUNT_CONFIG_PATH) -> None:
    """把工具头安装参数写回 `simulator.yaml`（issue #469「保存到 simulator.yaml」）。

    - ruamel.yaml round-trip：保留既有注释/格式/未知节（含 collision 等非调参节）；
    - 只写 camera/suction 两节的十个合法键（顶层节白名单不变），**不校验文件内容**
      的未知键——那是 load 侧（load_toolhead_mount）的职责；保存前文件要么已被
      load 验证过、要么不存在（新建，只写 camera/suction 两节，collision 取默认）；
    - 畸变键（k1/k2/p1/p2/k3）不参与本函数写回：畸变调参有独立保存路径
      （save_camera_distortion，#795）；round-trip 天然保留 yaml 里已有的畸变键；
    - 文件不存在则新建（含父目录缺失），非法 YAML / 顶层非映射抛 SimulatorError。
    """
    yaml_rt, data = _load_yaml_roundtrip(path)
    camera = data.get("camera")
    if not isinstance(camera, dict):
        camera = {}
        data["camera"] = camera
    camera["dx"] = mount.camera_dx
    camera["dy"] = mount.camera_dy
    camera["dz"] = mount.camera_dz
    camera["rx"] = mount.camera_rx
    camera["ry"] = mount.camera_ry
    camera["rz"] = mount.camera_rz
    suction = data.get("suction")
    if not isinstance(suction, dict):
        suction = {}
        data["suction"] = suction
    suction["mount_drop"] = mount.suction_mount_drop
    suction["tilt_sx"] = mount.suction_tilt_sx
    suction["tilt_sy"] = mount.suction_tilt_sy
    suction["rest_length"] = mount.suction_rest_length
    _dump_yaml_roundtrip(yaml_rt, data, path)


def save_camera_distortion(coeffs: tuple[float, float, float, float, float], path: Path = MOUNT_CONFIG_PATH) -> None:
    """把镜头畸变五系数写回 `simulator.yaml` camera 节（#795 面板畸变调参「保存」）。

    - ruamel.yaml round-trip：保留既有注释/格式/其他节（与 save_toolhead_mount 共用
      `_load_yaml_roundtrip`/`_dump_yaml_roundtrip` 骨架）；
    - 只写 camera 节的 k1/k2/p1/p2/k3 五键（其余相机键不动——安装参数写回是
      save_toolhead_mount 的职责，两个保存路径各管各的键）；
    - 系数长度校验单一来源 = render/camera.validate_distortion（ValueError）；
    - 文件不存在则新建（含父目录缺失），非法 YAML / 顶层非映射抛 SimulatorError。
    """
    yaml_rt, data = _load_yaml_roundtrip(path)
    camera = data.get("camera")
    if not isinstance(camera, dict):
        camera = {}
        data["camera"] = camera
    for key, value in zip(_CAMERA_LENS_KEYS, validate_distortion(coeffs), strict=True):
        camera[key] = value
    _dump_yaml_roundtrip(yaml_rt, data, path)
