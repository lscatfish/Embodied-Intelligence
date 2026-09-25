# SPDX-License-Identifier: Apache-2.0
"""仿真器安装与碰撞阈值参数（`simulator.yaml` 加载，ADR 0018 / issue #444 票 06）。

工具头安装几何全真模拟真实安装（issue #456）：
- 相机：法兰局部系位置偏移 (dx, dy, dz) + 安装姿态角 (rx, ry, rz) 六参数
  （rx/ry 为光轴小倾角；rz 为绕法兰安装轴的物理安装转角，全角度合法，
  issue #533）+ 镜头畸变系数 (k1, k2, p1, p2, k3)（OpenCV 惯例次序，缺省
  全 0 = 无畸变，issue #504；**畸变键自 #1412 起不再落 yaml camera 节**——
  持久化面迁至激活渲染档案，见下方保存目标说明）；
- 吸盘：安装点下垂距离 mount_drop（法兰局部 +Z，即工作方向）+ 轴向小倾角
  (tilt_sx, tilt_sy) + 静止长度 rest_length。

运动碰撞钳制超限阈值（issue #444 票 06）：`collision` 节，穿透深度/法向接触力
上限（超限只落 sim 内部日志，不回任何协议错误码）。

光照定义（#923 / ADR 0025）：`lighting` 节是环境光/腕部光/阴影/路径追踪光参数的
**唯一真相源**（原 JS 常量表 LIGHTING_PRESETS / WRIST_LIGHT / SHADOW /
KEY_LIGHT_SIZE 等已退役，参数全部搬进 yaml + Python 内置默认）。`active` 键 =
启动时激活的环境光档预设 id（必须能在 `presets` 表内解析）。`RenderState`
（render/state.py）以本节加载结果为唯一运行态初值；面板切换只改运行态，不写回
yaml。腕部光**开关**仍无 yaml 入口（DO_00 协议独占，world.toolhead.light_on）；
本节只有腕部光的**参数**定义。子节键白名单：active/presets/wrist/shadow/pathtrace，
每个预设完整校验（颜色 "0xRRGGBB" 字符串、数值类型、3 元向量、bool 伪装整数拒绝）。

表面材质（issue #742 / #752 PR-3）：`materials` 节，键 = surface 白名单
（`table` 桌面 / `tray_board` 托盘板，**服务端单一来源在 `_MATERIAL_SURFACES`**，
面板 API 校验同源 import），值 = 材质档案名（仓库根 `simulator_materials/<名>.json`，
glTF metallic-roughness 参数模型的唯一数据源——档案的**完整校验**在
`render/materials.py` 的 MaterialCatalog，本模块只读激活档案名）。缺省取内置默认
（table=painted_steel、tray_board=tray_default）；未知 surface / 值非字符串/空串
抛 SimulatorError。与 `lighting` 同口径：**只作启动初值，面板切换材质不写回 yaml**。

托盘打印纹（#1350）：`tray_print` 节，唯一键 `ring_line_width` = 槽位同心方环
框线线宽（米，默认 0.0002，可调范围 0.1~0.6mm，校验单一实现
`validate_tray_line_width`）。面板实时调节 + 显式保存写回（同 #469 定案），
**写回目标自 #1412 起为激活渲染档案**（`data/sim_profiles/`，面板档案路由维护）；
本节旧键经 `migrate_legacy_knobs` 启动迁移进档案并从 yaml 删除（删除时限见该
函数 docstring）。版式其余规格（20 线/1mm 间距/首线 0.5mm）是任务书/实测规格，
不在本节约谈。

持久化在仓库根 `simulator.yaml`（仿真器专属）——刻意不进根 `.env`（其与真机共读，
仿真专属参数会污染真机配置面），不走 CLI 选项。**调参 = 面板实时调节 + 显式保存
写回（issue #469）**：面板滑块调运行态（相机字段直写 + 吸盘 rematerialize，不自动
落盘），「保存」按钮经 `save_toolhead_mount` 把当前参数写回 YAML（ruamel round-trip
保留注释/格式）；「重置为文件值」重读。**畸变五键（camera.k1..k3）与
`tray_print.ring_line_width` 两个旋钮的保存目标 2026-09（#1412）起改为激活渲染
档案**（面板 save/reload 端点走 `store/profile_store.py`）；simulator.yaml 里的
旧键在启动早期经 `migrate_legacy_knobs` 迁移进档案后删除。文件缺失时全部取内置
默认值；未知键/非法 YAML 抛 SimulatorError，不兜底。本模块是 `simulator.yaml`
的唯一加载入口：顶层节白名单（camera/suction/collision/lighting/materials/render/
tray_print）在此维护，`load_sim_config` 统一做文件读 + YAML 解析 + 顶层校验，各节
loader（load_toolhead_mount / load_collision_limits / load_lighting_preset /
load_tray_print_line_width）只解析自己关心的节；写回只写各 save_* 自己的合法键。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

import yaml
from ruamel.yaml import YAML, YAMLError

from simulator.render.camera import CAMERA_HORIZONTAL_FOV_DEG
from simulator.world.entities import CAMERA_DX_DEFAULT
from simulator.world.errors import SimulatorError
from simulator.world.spring import SUCTION_REST_LENGTH

if TYPE_CHECKING:
    from simulator.store.profile_store import ProfileStore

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
# 镜头畸变五键（OpenCV 惯例次序，键序单一来源：load_camera_distortion 消费 /
# profile_store 档案 schema（DISTORTION_KEYS）与 runner 装配 import 复用，
# issue #1412 评审遗留 S-4——防止两份键序定义漂移导致畸变静默错位）
CAMERA_LENS_KEYS = ("k1", "k2", "p1", "p2", "k3")
_CAMERA_KEYS = _CAMERA_MOUNT_KEYS + CAMERA_LENS_KEYS  # camera 节白名单全集
_SUCTION_KEYS = ("mount_drop", "tilt_sx", "tilt_sy", "rest_length")
_COLLISION_KEYS = ("max_penetration", "max_contact_force")
# lighting 节子键白名单（#923：预设表/腕部光/阴影/PT 光参数唯一真相源搬进 yaml）
_LIGHTING_KEYS = ("active", "presets", "wrist", "shadow", "pathtrace")
# render 节子键白名单（#923 新 schema：backend/webgl/optix 三键；旧 engine/pt_samples
# 顶层键不在白名单内，出现即拒绝——v1.0.0 不兼容删除，ADR 0025）
_RENDER_KEYS = ("backend", "webgl", "optix")
# tray_print 节子键白名单（#1350：托盘槽位同心方环打印纹线宽，面板可调 + 显式保存）
_TRAY_PRINT_KEYS = ("ring_line_width",)
# 顶层节白名单（simulator.yaml 唯一加载入口）：camera/suction 归工具头（ADR 0018），
# collision 归运动碰撞钳制超限阈值（issue #444 票 06），lighting 归光照定义
# （#923/ADR 0025），materials 归表面材质激活名（issue #742 / #752 PR-3），
# render 归渲染后端配置（#923/ADR 0025），tray_print 归托盘打印纹版式可调参数
# （#1350）；其余节未知即拒绝
_KNOWN_SECTIONS = ("camera", "suction", "collision", "lighting", "materials", "render", "tray_print")

# 出图引擎（拟真渲染，2026-08-24 目标「分不清楚真假」）：raster = 光栅直出（~50ms/帧，
# 面板预览与测试快路径）；pathtrace = 路径追踪（three-gpu-pathtracer：面积光连续软
# 阴影 + IBL 环境 + 蒙特卡洛累积 + 降噪，RTX 5060 Laptop 实测 ~155ms/采样 @
# 3072×2048，16 采样 ≈ 2.5s 纯采样、整帧 ≈ 3.3s 含重建/降噪/收尾）。引擎白名单是服务端单一来源（与 MATERIAL_SURFACES
# 同模式）；面板预览渲染器恒为 raster（交互轮询路径，runner 接线）
RENDER_ENGINES = ("raster", "pathtrace")
DEFAULT_RENDER_ENGINE = "pathtrace"
# 路径追踪默认采样数：16 采样 + 智能降噪在本场景（漫反射为主）已达观感收敛起点；
# 现场可按 GPU 档位在 simulator.yaml `render.webgl.pt_samples` 调（8 快噪 / 32 慢净）
DEFAULT_PT_SAMPLES = 16

# ---------- 光照定义（#923 / ADR 0025：yaml 唯一真相源，原 JS 常量表退役） ----------

# 颜色统一 "0xRRGGBB" 字符串（glTF 档案同款人类可读写法；JS 侧 parseInt 消费）
_COLOR_RE = re.compile(r"^0x[0-9a-fA-F]{6}$")
_COLOR_HINT = '"0xRRGGBB" 格式字符串（如 "0xffffff"）'

# 可切换材质的 surface 白名单（issue #742 / #752 PR-3，服务端单一来源：面板 API
# 校验 / load_materials 节键校验同源 import；JS 侧 scene/materials.js SURFACES 同集合）
MATERIAL_SURFACES = ("table", "tray_board")

# 材质激活名内置默认（档案参数唯一数据源在 simulator_materials/*.json，这里只有名）
DEFAULT_MATERIALS = {"table": "painted_steel", "tray_board": "tray_default"}

# 渲染后端白名单（ADR 0025：启动期选择的 CAPTURE 渲染后端）与缺省值——auto
# #961 最终 commit 切入（#960/#955/#961 全落地、四档统一性能闸全绿；真实任务一
# 三连读卡人工闸由 owner 授权后补，若失败回滚本缺省）
RENDER_BACKENDS = ("auto", "optix", "webgl")
DEFAULT_RENDER_BACKEND = "auto"
# OptiX 渲染档（命名档，四档白名单的 schema 镜像；数值唯一事实源在
# native/simulator_optix simulator_optix.profiles，跨包测试锁两表一致）。
# full_resolution（3072×2048、16 spp、无 NIS）= auto 首选默认档（#961，旧名
# reference 已删除不保留别名——v1.0.0 破坏性 schema 收口期）
OPTIX_PROFILES = ("performance", "balanced", "quality", "full_resolution")
DEFAULT_OPTIX_PROFILE = "full_resolution"

# 托盘槽位同心方环打印纹线宽（#1350，面板可调 + 显式保存写回 tray_print 节）：
# 默认 0.2mm（owner 裁决 2026-09-05；旧 0.4mm 来自真机打印件实测 0.31~0.52mm
# 半峰宽，但实拍清晰度有限、口径有误差）。可调范围 0.1~0.6mm——低于 0.1mm 在
# 出图分辨率下无法栅格化，高于 0.6mm 与 1mm 线间隔不成比例。版式其余规格
# （20 线/1mm 间距/首线 0.5mm）是任务书/实测规格，不可调（#1347）。
DEFAULT_TRAY_LINE_WIDTH_M = 0.0002
TRAY_LINE_WIDTH_MIN_M = 0.0001
TRAY_LINE_WIDTH_MAX_M = 0.0006

# 相机水平视场角（#1413 面板可调，物理变焦语义；默认 = 实机实测 47.896°，#1904）：
# 默认值单源 = render/camera.py 的 CAMERA_HORIZONTAL_FOV_DEG（同一实机口径，
# 不允许出现第二份字面量），可调范围 40~80°（owner 裁决建议量程——低于 40°
# 视场过窄、高于 80° 枕型畸变显著，超出即拒绝）
CAMERA_FOV_MIN_DEG = 40.0
CAMERA_FOV_MAX_DEG = 80.0
DEFAULT_CAMERA_FOV_DEG = CAMERA_HORIZONTAL_FOV_DEG


def validate_camera_fov(value: object, where: str = "camera.horizontal_fov_deg") -> float:
    """相机水平视场角校验共享实现（RenderState/档案 schema 同源）：非数值
    （bool 伪装整数显式拒绝）或超出 40~80° 可调范围抛 SimulatorError（文案单一
    来源，与 _validated_optix_profile / validate_tray_line_width 同模式）。

    本函数是 fov 值的**全仓库唯一校验点**：RenderState 构造/切换与档案
    save/load 都经它把关——不在 camera.py 的帧级覆盖里重复校验（纯数学）。
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SimulatorError(f"{where} 必须是数值（度），得到 {value!r}")
    fov = float(value)
    if not (CAMERA_FOV_MIN_DEG <= fov <= CAMERA_FOV_MAX_DEG):
        raise SimulatorError(
            f"{where} 超出可调范围 [{CAMERA_FOV_MIN_DEG}, {CAMERA_FOV_MAX_DEG}] 度（面板旋钮量程），得到 {fov}"
        )
    return fov


# 通光量（曝光增益，#1414）：线性域曝光增益 multiplier（相机光圈语义），默认
# 1.0（与现状非曝光前置的链路逐位一致——回归红线），可调范围 0.25~4.0（owner
# 裁决 2026-09-05：低于 0.25 画面过暗失去层次、高于 4.0 高光区细节压不出）。
# 不做自动曝光模拟（design/12 §5 修订口径：提供手动旋钮，非线性 tone mapping 不变）
EXPOSURE_MIN = 0.25
EXPOSURE_MAX = 4.0
DEFAULT_EXPOSURE = 1.0


# 出图颗粒（传感器固定模式噪声，#1419）：finish pass 在线性域加均匀亮度噪声
# Δ∈[-grain,+grain]（逐像素坐标哈希、帧间不闪）。默认值对齐真机实测（白纸平场
# σ_luma≈1.0 DN @ luma≈205 DN，换算 oetf'(L)≈0.586 → grain≈0.012，实测记录
# docs/research/2026-09-06-真机传感器噪声实测.md；原 0.003 为拍脑袋值）。可调范围
# 0.0~0.05：0 = 关闭颗粒（像素级直通红线），高于 0.05（线性 ±5%）已远超真机噪声
# 量级、只剩破坏检出的负面作用。
GRAIN_MIN = 0.0
GRAIN_MAX = 0.05
DEFAULT_GRAIN = 0.012


def validate_grain(value: object, where: str = "camera.grain") -> float:
    """出图颗粒幅度校验共享实现（RenderState/档案 schema 同源）：非数值
    （bool 伪装整数显式拒绝）或超出 0.0~0.05 可调范围抛 SimulatorError（文案单一
    来源，与 validate_exposure 同模式）。

    本函数是 grain 值的**全仓库唯一校验点**：RenderState 构造/切换与档案
    save/load 都经它把关——native FrameDesc 只做结构校验（有限非负），不参与
    面板量程政策（跨包不复制第二份范围）。
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SimulatorError(f"{where} 必须是数值（线性域幅度），得到 {value!r}")
    grain = float(value)
    if not (GRAIN_MIN <= grain <= GRAIN_MAX):
        raise SimulatorError(f"{where} 超出可调范围 [{GRAIN_MIN}, {GRAIN_MAX}]（面板量程），得到 {grain}")
    return grain


def validate_exposure(value: object, where: str = "camera.exposure") -> float:
    """通光量（曝光增益）校验共享实现（RenderState/档案 schema 同源）：非数值
    （bool 伪装整数显式拒绝）或超出 0.25~4.0 可调范围抛 SimulatorError（文案单一
    来源，与 validate_camera_fov / validate_tray_line_width 同模式）。

    本函数是 exposure 值的**全仓库唯一校验点**：RenderState 构造/切换与档案
    save/load 都经它把关——native FrameDesc 只做结构校验（有限正数），不参与
    面板量程政策（跨包不复制第二份范围）。
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SimulatorError(f"{where} 必须是数值（线性增益倍数），得到 {value!r}")
    exposure = float(value)
    if not (EXPOSURE_MIN <= exposure <= EXPOSURE_MAX):
        raise SimulatorError(f"{where} 超出可调范围 [{EXPOSURE_MIN}, {EXPOSURE_MAX}]（面板量程），得到 {exposure}")
    return exposure


def validate_tray_line_width(value: object, where: str = "tray_print.ring_line_width") -> float:
    """托盘框线线宽校验共享实现（load/save/面板 API 同源）：非数值或超出
    0.1~0.6mm 可调范围抛 SimulatorError（文案单一来源，与 _validated_optix_profile
    同模式）。"""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SimulatorError(f"{where} 必须是数值（米），得到 {value!r}")
    width = float(value)
    if not (TRAY_LINE_WIDTH_MIN_M <= width <= TRAY_LINE_WIDTH_MAX_M):
        raise SimulatorError(
            f"{where} 超出可调范围 [{TRAY_LINE_WIDTH_MIN_M}, {TRAY_LINE_WIDTH_MAX_M}] 米"
            f"（{TRAY_LINE_WIDTH_MIN_M * 1000}~{TRAY_LINE_WIDTH_MAX_M * 1000}mm），得到 {width}"
        )
    return width


@dataclass(frozen=True)
class AmbientLightSpec:
    """环境光参数（光照预设的环境层；color 为 "0xRRGGBB" 字符串）。"""

    color: str
    intensity: float


@dataclass(frozen=True)
class SunLightSpec:
    """主方向光参数（光照预设的主光层；position/target 为基系 3 元向量、米）。"""

    color: str
    intensity: float
    position: tuple[float, float, float]
    target: tuple[float, float, float]
    cast_shadow: bool


@dataclass(frozen=True)
class LightingPresetSpec:
    """一档环境光预设 = 环境光 + 主方向光（正交于腕部光层，ADR 0025）。"""

    ambient: AmbientLightSpec
    sun: SunLightSpec


@dataclass(frozen=True)
class WristShadowSpec:
    """腕部光阴影贴图参数（无 bound——聚光灯阴影相机随光锥走）。"""

    map_size: int
    near: float
    far: float
    bias: float
    normal_bias: float


@dataclass(frozen=True)
class WristLightSpec:
    """腕部光参数定义（DO_00 协议控制开关，参数本体在此；ADR 0025）。"""

    color: str
    intensity: float
    angle: float
    penumbra: float
    distance: float
    decay: float
    cast_shadow: bool
    shadow: WristShadowSpec


@dataclass(frozen=True)
class SunShadowSpec:
    """环境光主光阴影贴图参数（各档共用，仅开关随预设）。"""

    map_size: int
    bound: float
    near: float
    far: float
    bias: float
    normal_bias: float


@dataclass(frozen=True)
class PathtraceLightSpec:
    """路径追踪光配装换算参数（光栅 → PT 的物理映射系数）。"""

    key_light_size: float
    env_intensity_scale: float
    key_intensity_scale: float


@dataclass(frozen=True)
class LightingDefinition:
    """完整光照定义（`lighting` 节加载结果，RenderState 唯一运行态基底）。

    presets 为完整预设表（active id 由 RenderState 单独持有、运行期可切换）；
    值全部冻结，payload() 产出 JS 消费的 JSON 结构（snake_case 键与 yaml 一致）。
    """

    presets: Mapping[str, LightingPresetSpec]
    wrist: WristLightSpec
    shadow: SunShadowSpec
    pathtrace: PathtraceLightSpec

    def payload(self) -> dict:
        """完整定义 → JSON 载荷（视图载荷 lighting 字段：含全部预设表）。"""
        return {
            "presets": {pid: _preset_payload(p) for pid, p in self.presets.items()},
            "wrist": _wrist_payload(self.wrist),
            "shadow": _shadow_payload(self.shadow),
            "pathtrace": {
                "key_light_size": self.pathtrace.key_light_size,
                "env_intensity_scale": self.pathtrace.env_intensity_scale,
                "key_intensity_scale": self.pathtrace.key_intensity_scale,
            },
        }


def _preset_payload(preset: LightingPresetSpec) -> dict:
    return {
        "ambient": {"color": preset.ambient.color, "intensity": preset.ambient.intensity},
        "sun": {
            "color": preset.sun.color,
            "intensity": preset.sun.intensity,
            "position": list(preset.sun.position),
            "target": list(preset.sun.target),
            "cast_shadow": preset.sun.cast_shadow,
        },
    }


def _wrist_payload(wrist: WristLightSpec) -> dict:
    return {
        "color": wrist.color,
        "intensity": wrist.intensity,
        "angle": wrist.angle,
        "penumbra": wrist.penumbra,
        "distance": wrist.distance,
        "decay": wrist.decay,
        "cast_shadow": wrist.cast_shadow,
        "shadow": {
            "map_size": wrist.shadow.map_size,
            "near": wrist.shadow.near,
            "far": wrist.shadow.far,
            "bias": wrist.shadow.bias,
            "normal_bias": wrist.shadow.normal_bias,
        },
    }


def _shadow_payload(shadow: SunShadowSpec) -> dict:
    return {
        "map_size": shadow.map_size,
        "bound": shadow.bound,
        "near": shadow.near,
        "far": shadow.far,
        "bias": shadow.bias,
        "normal_bias": shadow.normal_bias,
    }


# 内置默认光照定义 = 原 JS 常量表（lights.js / pathtrace/lights.js）原值搬迁，
# 调参基准 = 反伽马还原的真机参照照片（#743 验收口径：人眼并排对比）。
# #1418 光照氛围对齐实拍后与 simulator.yaml lighting 节现行值逐键一致（回退表
# 与 yaml 单源同值，防分叉；改值两处同改并同步测试锚）
DEFAULT_LIGHTING = LightingDefinition(
    presets=MappingProxyType(
        {
            "default": LightingPresetSpec(
                ambient=AmbientLightSpec(color="0xffffff", intensity=0.95),
                sun=SunLightSpec(
                    color="0xffffff",
                    intensity=1.55,
                    position=(-0.55, 0.55, 1.8),
                    target=(-0.2, 0.0, 0.0),
                    cast_shadow=True,
                ),
            ),
            "dim": LightingPresetSpec(
                ambient=AmbientLightSpec(color="0xfff4e6", intensity=0.28),
                sun=SunLightSpec(
                    color="0xffeedd",
                    intensity=0.45,
                    position=(-0.55, 0.55, 1.8),
                    target=(-0.2, 0.0, 0.0),
                    cast_shadow=True,
                ),
            ),
            "ambient_only": LightingPresetSpec(
                ambient=AmbientLightSpec(color="0xe8ecf4", intensity=0.15),
                sun=SunLightSpec(
                    color="0xffffff",
                    intensity=0.0,
                    position=(-0.55, 0.55, 1.8),
                    target=(-0.2, 0.0, 0.0),
                    cast_shadow=False,
                ),
            ),
        }
    ),
    wrist=WristLightSpec(
        color="0xfff2e0",
        intensity=0.8,
        angle=1.0,
        penumbra=1.0,
        distance=0.0,
        # decay=1.0（#1348）：近场扩展源衰减，反平方（2.0）在 0.25m 近距观察位
        # 照度虚高 ~4 倍致色块洗白串色；simulator.yaml wrist 节注释同口径
        decay=1.0,
        cast_shadow=True,
        shadow=WristShadowSpec(map_size=1024, near=0.05, far=2.0, bias=-0.0003, normal_bias=0.005),
    ),
    shadow=SunShadowSpec(map_size=2048, bound=0.9, near=0.2, far=3.5, bias=-0.0003, normal_bias=0.005),
    pathtrace=PathtraceLightSpec(key_light_size=0.65, env_intensity_scale=0.80, key_intensity_scale=6.5),
)
# 环境光档默认激活 id（标准顶光；须在 DEFAULT_LIGHTING.presets 表内）
DEFAULT_LIGHTING_ACTIVE = "default"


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


def load_tray_print_line_width(path: Path = MOUNT_CONFIG_PATH) -> float:
    """读 tray_print 节框线线宽（米）；文件缺失/节缺省/键缺省返回内置默认 0.2mm。

    值经 validate_tray_line_width 校验（0.1~0.6mm 可调范围），非法值抛
    SimulatorError（不兜底）。版式其余规格（20 线/1mm 间距/首线 0.5mm）是
    任务书/实测规格，不在可调范围（#1347）。
    """
    data = load_sim_config(path)
    if data.get("tray_print") is None:  # 空节（tray_print:）= 全键缺省，与 lighting 空节口径一致
        return DEFAULT_TRAY_LINE_WIDTH_M
    tray_print = _read_section(data, "tray_print", _TRAY_PRINT_KEYS, path)
    return validate_tray_line_width(tray_print.get("ring_line_width", DEFAULT_TRAY_LINE_WIDTH_M))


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


@dataclass(frozen=True)
class LightingConfig:
    """`lighting` 节加载结果：完整光照定义 + 启动激活的环境光档 id。

    definition 喂 RenderState 作唯一运行态基底；active 必须能在
    definition.presets 内解析（构造后由 RenderState 校验持有）。
    """

    definition: LightingDefinition
    active: str


# ---------- 光照节校验辅助（数值/颜色/向量/bool 逐键把关，bool 伪装整数拒绝） ----------


def _require_mapping(value: object, where: str) -> dict:
    if not isinstance(value, dict):
        raise SimulatorError(f"{where} 必须是键值映射，得到 {type(value).__name__}")
    return value


def _require_keys(raw: dict, keys: tuple[str, ...], where: str) -> None:
    unknown = sorted(set(raw) - set(keys))
    if unknown:
        raise SimulatorError(f"{where} 存在未知键 {unknown}（合法键：{list(keys)}）")


def _require_number(value: object, where: str) -> float:
    # bool 是 int 子类但语义非法（YAML `intensity: true` 不是数值），显式拒绝
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SimulatorError(f"{where} 必须是数值，得到 {value!r}")
    return float(value)


def _require_int(value: object, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SimulatorError(f"{where} 必须是整数，得到 {value!r}")
    return value


def _require_bool(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise SimulatorError(f"{where} 必须是布尔值，得到 {value!r}")
    return value


def _require_color(value: object, where: str) -> str:
    if not isinstance(value, str) or not _COLOR_RE.match(value):
        raise SimulatorError(f"{where} 必须是 {_COLOR_HINT}，得到 {value!r}")
    return value


def _require_vec3(value: object, where: str) -> tuple[float, float, float]:
    if not isinstance(value, list | tuple) or len(value) != 3:
        raise SimulatorError(f"{where} 必须是 3 元数值向量（基系坐标，米），得到 {value!r}")
    return tuple(_require_number(v, f"{where} 第 {i} 分量") for i, v in enumerate(value))  # type: ignore[return-value]


def _parse_preset(pid: str, raw: object, path: Path) -> LightingPresetSpec:
    where = f"`lighting.presets.{pid}`"
    section = _require_mapping(raw, f"{path}: {where}")
    _require_keys(section, ("ambient", "sun"), f"{path}: {where}")
    ambient = _require_mapping(section["ambient"], f"{path}: {where}.ambient")
    _require_keys(ambient, ("color", "intensity"), f"{path}: {where}.ambient")
    sun = _require_mapping(section["sun"], f"{path}: {where}.sun")
    _require_keys(sun, ("color", "intensity", "position", "target", "cast_shadow"), f"{path}: {where}.sun")
    return LightingPresetSpec(
        ambient=AmbientLightSpec(
            color=_require_color(ambient["color"], f"{path}: {where}.ambient.color"),
            intensity=_require_number(ambient["intensity"], f"{path}: {where}.ambient.intensity"),
        ),
        sun=SunLightSpec(
            color=_require_color(sun["color"], f"{path}: {where}.sun.color"),
            intensity=_require_number(sun["intensity"], f"{path}: {where}.sun.intensity"),
            position=_require_vec3(sun["position"], f"{path}: {where}.sun.position"),
            target=_require_vec3(sun["target"], f"{path}: {where}.sun.target"),
            cast_shadow=_require_bool(sun["cast_shadow"], f"{path}: {where}.sun.cast_shadow"),
        ),
    )


def _parse_wrist(raw: object, path: Path) -> WristLightSpec:
    where = "`lighting.wrist`"
    section = _require_mapping(raw, f"{path}: {where}")
    _require_keys(
        section,
        ("color", "intensity", "angle", "penumbra", "distance", "decay", "cast_shadow", "shadow"),
        f"{path}: {where}",
    )
    shadow = _require_mapping(section["shadow"], f"{path}: {where}.shadow")
    _require_keys(shadow, ("map_size", "near", "far", "bias", "normal_bias"), f"{path}: {where}.shadow")
    return WristLightSpec(
        color=_require_color(section["color"], f"{path}: {where}.color"),
        intensity=_require_number(section["intensity"], f"{path}: {where}.intensity"),
        angle=_require_number(section["angle"], f"{path}: {where}.angle"),
        penumbra=_require_number(section["penumbra"], f"{path}: {where}.penumbra"),
        distance=_require_number(section["distance"], f"{path}: {where}.distance"),
        decay=_require_number(section["decay"], f"{path}: {where}.decay"),
        cast_shadow=_require_bool(section["cast_shadow"], f"{path}: {where}.cast_shadow"),
        shadow=WristShadowSpec(
            map_size=_require_int(shadow["map_size"], f"{path}: {where}.shadow.map_size"),
            near=_require_number(shadow["near"], f"{path}: {where}.shadow.near"),
            far=_require_number(shadow["far"], f"{path}: {where}.shadow.far"),
            bias=_require_number(shadow["bias"], f"{path}: {where}.shadow.bias"),
            normal_bias=_require_number(shadow["normal_bias"], f"{path}: {where}.shadow.normal_bias"),
        ),
    )


def _parse_shadow(raw: object, path: Path) -> SunShadowSpec:
    where = "`lighting.shadow`"
    section = _require_mapping(raw, f"{path}: {where}")
    _require_keys(section, ("map_size", "bound", "near", "far", "bias", "normal_bias"), f"{path}: {where}")
    return SunShadowSpec(
        map_size=_require_int(section["map_size"], f"{path}: {where}.map_size"),
        bound=_require_number(section["bound"], f"{path}: {where}.bound"),
        near=_require_number(section["near"], f"{path}: {where}.near"),
        far=_require_number(section["far"], f"{path}: {where}.far"),
        bias=_require_number(section["bias"], f"{path}: {where}.bias"),
        normal_bias=_require_number(section["normal_bias"], f"{path}: {where}.normal_bias"),
    )


def _parse_pathtrace(raw: object, path: Path) -> PathtraceLightSpec:
    where = "`lighting.pathtrace`"
    section = _require_mapping(raw, f"{path}: {where}")
    _require_keys(section, ("key_light_size", "env_intensity_scale", "key_intensity_scale"), f"{path}: {where}")
    return PathtraceLightSpec(
        key_light_size=_require_number(section["key_light_size"], f"{path}: {where}.key_light_size"),
        env_intensity_scale=_require_number(section["env_intensity_scale"], f"{path}: {where}.env_intensity_scale"),
        key_intensity_scale=_require_number(section["key_intensity_scale"], f"{path}: {where}.key_intensity_scale"),
    )


def load_lighting_config(path: Path = MOUNT_CONFIG_PATH) -> LightingConfig:
    """加载完整光照定义与启动激活档（simulator.yaml `lighting` 节；#923/ADR 0025）。

    语义与分工：
    - 文件缺失 / 无 `lighting` 节 / 节内键缺省 → 内置默认定义
      （DEFAULT_LIGHTING = 原 JS 常量表原值搬迁）+ active `default`；
    - `presets` 为空映射或缺失 → 内置默认预设表；非空 → **全量替换**（每档预设
      逐键完整校验：ambient/sun、颜色 "0xRRGGBB"、3 元向量、bool；不与内置表
      合并——换表就整表换，避免「半新半旧」的混合态）；
    - `active` 必须是非空字符串且能在最终预设表内解析（预设引用校验，未知 id
      启动即抛错——Python 侧持有完整预设表后不再「放行等 JS 出图报错」）；
    - wrist / shadow / pathtrace 子节缺省取内置默认，出现即全量校验（未知键/
      类型错/bool 伪装整数一律 SimulatorError，不兜底）；
    - 只作启动初值：面板切换环境档改 RenderState 运行态，不写回 yaml。腕部光
      **开关**无 yaml 入口（DO_00 协议为源，见 runner）；本节只有腕部光参数。
    """
    data = load_sim_config(path)
    section = data.get("lighting")
    if section is None:
        return LightingConfig(definition=DEFAULT_LIGHTING, active=DEFAULT_LIGHTING_ACTIVE)
    if not isinstance(section, dict):
        raise SimulatorError(f"{path}: `lighting` 节必须是键值映射")
    _require_keys(section, _LIGHTING_KEYS, f"{path}: `lighting`")
    presets_raw = section.get("presets", {})
    if presets_raw is None or presets_raw == {}:
        presets = DEFAULT_LIGHTING.presets
    else:
        presets_raw = _require_mapping(presets_raw, f"{path}: `lighting.presets`")
        if not presets_raw:
            raise SimulatorError(f"{path}: `lighting.presets` 非空时每档预设须完整定义（空表请删除该键取内置默认）")
        presets = MappingProxyType({pid: _parse_preset(pid, raw, path) for pid, raw in presets_raw.items()})
    active = section.get("active", DEFAULT_LIGHTING_ACTIVE)
    if not isinstance(active, str) or not active.strip():
        raise SimulatorError(f"{path}: `lighting.active` 必须是非空字符串（环境光档预设 id），得到 {active!r}")
    if active not in presets:
        raise SimulatorError(f"{path}: `lighting.active` 引用的预设不存在: {active!r}（可选：{sorted(presets)}）")
    return LightingConfig(
        definition=LightingDefinition(
            presets=presets,
            wrist=_parse_wrist(section["wrist"], path) if "wrist" in section else DEFAULT_LIGHTING.wrist,
            shadow=_parse_shadow(section["shadow"], path) if "shadow" in section else DEFAULT_LIGHTING.shadow,
            pathtrace=_parse_pathtrace(section["pathtrace"], path)
            if "pathtrace" in section
            else DEFAULT_LIGHTING.pathtrace,
        ),
        active=active,
    )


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
class WebGLRenderConfig:
    """WebGL 后端内部配置（`render.webgl` 节）：引擎模式 + 路径追踪采样数。

    engine 是 WebGL 引擎模式（raster 光栅直出 / pathtrace 路径追踪），与
    `render.backend`（渲染后端身份）是两个正交维度（ADR 0025）；pt_samples
    只随 pathtrace 消费。
    """

    engine: str = DEFAULT_RENDER_ENGINE
    pt_samples: int = DEFAULT_PT_SAMPLES


@dataclass(frozen=True)
class RenderConfig:
    """渲染后端配置（simulator.yaml `render` 节；#923 / ADR 0025 新 schema）。

    - backend：CAPTURE 渲染后端（auto/optix/webgl 白名单；PR-A 期仅 webgl
      可用——runner 遇非 webgl 显式报错，optix 接入在 PR-C、auto 缺省在 PR-D）；
    - webgl：WebGL 后端内部配置（引擎模式 + 采样数）；
    - optix_profile：OptiX 渲染档命名档（四档白名单；PR-A 只校验不消费）。
    """

    backend: str = DEFAULT_RENDER_BACKEND
    webgl: WebGLRenderConfig = field(default_factory=WebGLRenderConfig)
    optix_profile: str = DEFAULT_OPTIX_PROFILE


def load_render_config(path: Path = MOUNT_CONFIG_PATH) -> RenderConfig:
    """加载渲染后端配置（simulator.yaml `render` 节，#923 / ADR 0025 新 schema）。

    语义与分工：
    - 文件缺失 / 无 `render` 节 → 内置默认（backend=webgl、pathtrace + 16 采样、
      full_resolution 档）；
    - 严格读取新嵌套 schema：旧顶层键 `engine` / `pt_samples`、新旧混合键、
      未知 backend/engine/profile、bool 伪装整数一律 SimulatorError（v1.0.0
      不兼容删除，不写迁移 shim，ADR 0025）；
    - 面板预览恒 raster（runner 接线）；运行期无切换通道（改 yaml 重启生效）。
    """
    data = load_sim_config(path)
    section = data.get("render")
    if section is None:
        return RenderConfig()
    if not isinstance(section, dict):
        raise SimulatorError(f"{path}: `render` 节必须是键值映射（backend / webgl / optix）")
    _require_keys(section, _RENDER_KEYS, f"{path}: `render`")
    backend = section.get("backend", DEFAULT_RENDER_BACKEND)
    if not isinstance(backend, str) or backend not in RENDER_BACKENDS:
        raise SimulatorError(
            f"{path}: `render.backend` 必须是渲染后端白名单值（{'/'.join(RENDER_BACKENDS)}），得到 {backend!r}"
        )
    webgl_raw = section.get("webgl", {})
    webgl_raw = _require_mapping(webgl_raw, f"{path}: `render.webgl`")
    _require_keys(webgl_raw, ("engine", "pt_samples"), f"{path}: `render.webgl`")
    engine = webgl_raw.get("engine", DEFAULT_RENDER_ENGINE)
    if not isinstance(engine, str) or engine not in RENDER_ENGINES:
        raise SimulatorError(
            f"{path}: `render.webgl.engine` 必须是出图引擎白名单值（{'/'.join(RENDER_ENGINES)}），得到 {engine!r}"
        )
    pt_samples = webgl_raw.get("pt_samples", DEFAULT_PT_SAMPLES)
    if isinstance(pt_samples, bool) or not isinstance(pt_samples, int) or pt_samples < 1:
        raise SimulatorError(f"{path}: `render.webgl.pt_samples` 必须是正整数（路径追踪采样数），得到 {pt_samples!r}")
    optix_raw = section.get("optix", {})
    optix_raw = _require_mapping(optix_raw, f"{path}: `render.optix`")
    _require_keys(optix_raw, ("profile",), f"{path}: `render.optix`")
    optix_profile = _validated_optix_profile(
        optix_raw.get("profile", DEFAULT_OPTIX_PROFILE), f"{path}: `render.optix.profile`"
    )
    return RenderConfig(
        backend=backend,
        webgl=WebGLRenderConfig(engine=engine, pt_samples=pt_samples),
        optix_profile=optix_profile,
    )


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
    - 畸变键（k1/k2/p1/p2/k3）不参与本函数写回：畸变调参的持久化面自 #1412 起为
      激活渲染档案（store/profile_store.merge_into_active），不再有 yaml 写回路径；
      round-trip 天然保留 yaml 里历史遗留的畸变键（待 migrate_legacy_knobs 清理）；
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


def _validated_optix_profile(profile: object, where: str) -> str:
    """OptiX 档名白名单校验共享实现（load_render_config / save_render_optix_profile
    同一语义：非字符串或未知名 SimulatorError，文案单一来源）。"""
    if not isinstance(profile, str) or profile not in OPTIX_PROFILES:
        raise SimulatorError(f"{where} 必须是 OptiX 渲染档白名单值（{'/'.join(OPTIX_PROFILES)}），得到 {profile!r}")
    return profile


def save_render_optix_profile(profile: str, path: Path = MOUNT_CONFIG_PATH) -> None:
    """把 OptiX 渲染档写回 `simulator.yaml` render.optix.profile（#961 面板「保存」）。

    - 先用同一 profile 白名单（OPTIX_PROFILES）校验，未知档 SimulatorError——
      与 load_render_config 同源白名单（共享 _validated_optix_profile），不出现
      「能写进文件却读不回来」的值；
    - ruamel.yaml round-trip：保留未知节/注释/render 下其他键（backend/webgl 等
      原样不动），只写 `render.optix.profile` 一个键；
    - 文件不存在则新建（含父目录缺失），非法 YAML / 顶层非映射抛 SimulatorError。
    """
    _validated_optix_profile(profile, "render.optix.profile")
    yaml_rt, data = _load_yaml_roundtrip(path)
    render = data.get("render")
    if not isinstance(render, dict):
        render = {}
        data["render"] = render
    optix = render.get("optix")
    if not isinstance(optix, dict):
        optix = {}
        render["optix"] = optix
    optix["profile"] = profile
    _dump_yaml_roundtrip(yaml_rt, data, path)


# ---------- 旧旋钮键搬迁（issue #1412：simulator.yaml → 激活渲染档案） ----------


def migrate_legacy_knobs(path: Path = MOUNT_CONFIG_PATH, store: ProfileStore | None = None) -> list[str]:
    """把 simulator.yaml 里遗留的畸变/托盘线宽旧键搬到激活渲染档案（issue #1412）。

    现状：`camera.k1..k3`（#504/#795）与 `tray_print.ring_line_width`（#1350）
    两个面板旋钮在 profile 系统（#1410）落地前持久化在 simulator.yaml；profile
    合入后这两个旋钮的持久化面改为渲染档案（`data/sim_profiles/<名>.yaml` 激活档，
    #1411 面板档案路由维护）。本函数把旧键值一次性写入激活档案（指针缺失自动补
    default，语义与启动装配 load_active 同口径）并从 yaml 删除旧键（ruamel
    round-trip：保留注释/格式/其余键节），返回被迁移的键清单（非空时成为日志）。

    冲突优先：**旧键值覆盖激活档案对应节**——旧键是用户在 yaml 时代显式调过的值，
    比档案里可能存在的默认/历史值更贴近用户配置意图（与「重置为文件值」语义
    对齐：迁移即把旧文件值落位为档案值）。

    幂等：yaml 无旧键 → 返回 []（不读档案、不写任何文件）；迁移成功后旧键已删，
    二次启动必然无迁移。非法 yaml/非法旧键值抛 SimulatorError（不兜底，与
    load_* 各节口径一致）。

    【删除时限】本函数与专测（tests/simulator/test_mount_config.py 迁移用例）为
    profile 系统合入后的临时搬迁（旧键退役过渡期）：**profile 系统合入后第二个
    版本删除本函数与其测试，以及随之失去全部生产调用方的 load_camera_distortion /
    load_tray_print_line_width / load_materials（含各自测试；save_camera_distortion /
    save_tray_print_line_width 已于 #1412 先删）**，届时派子代理全仓扫描残留
    （少兼容约定）。
    """
    from simulator.store.profile_store import ProfileStore  # 函数级 import：config 不静态依赖 store

    store = store if store is not None else ProfileStore()
    data = load_sim_config(path)
    camera = data.get("camera")
    distortion_keys = [key for key in CAMERA_LENS_KEYS if key in camera] if isinstance(camera, dict) else []
    tray_print = data.get("tray_print")
    line_width_found = isinstance(tray_print, dict) and "ring_line_width" in tray_print
    if not distortion_keys and not line_width_found:
        return []
    migrated = [f"camera.{key}" for key in distortion_keys]
    if line_width_found:
        migrated.append("tray_print.ring_line_width")
    # 旧键值经既有 loader 校验读出（非法值当场抛错，不「搬坏值进档案」）
    distortion = load_camera_distortion(path) if distortion_keys else None
    line_width = load_tray_print_line_width(path) if line_width_found else None
    # 写入激活档案（指针缺失补 default）：旧键值覆盖对应节，其余节保留——落位
    # 单源实现 = ProfileStore.merge_into_active（与面板 save 端点同一读-改-写）
    store.merge_into_active(distortion=distortion, ring_line_width=line_width)
    # ruamel round-trip 从 yaml 删除旧键（余键/注释/其他节原样保留）
    yaml_rt, rt_data = _load_yaml_roundtrip(path)
    if distortion_keys:
        camera_rt = rt_data.get("camera")
        if isinstance(camera_rt, dict):
            for key in distortion_keys:
                camera_rt.pop(key, None)
    if line_width_found:
        tray_rt = rt_data.get("tray_print")
        if isinstance(tray_rt, dict):
            tray_rt.pop("ring_line_width", None)
            if not tray_rt:
                rt_data.pop("tray_print", None)
    _dump_yaml_roundtrip(yaml_rt, rt_data, path)
    return migrated
