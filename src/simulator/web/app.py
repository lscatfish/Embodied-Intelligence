"""仿真 Web 面板 FastAPI 应用工厂（issue #407 / #457）。

`create_panel_app(world, renderer, executor=None)` 注入仿真世界与渲染器（引用注入，
面板操作直接写世界状态，渲染器按当前法兰位姿出图——与仿真机械臂 TCP 服务
（issue #405）共享同一个 SimWorld 实例时，面板所见即 TCP 指令所改）。

通信方案（V1 从简）：**REST 轮询，不上 Socket.IO**。面板是低频人机界面——快照
10Hz、腕部相机图 ~2Hz、裁判操作均为离散事件；轮询在浏览器端是 setInterval +
fetch，服务端是普通路由，无连接生命周期/断线重连语义要维护。python-socketio
已是依赖；旋转步进动画（issue #553/#561）定案走「后端分步真实推进 + 现有 10Hz
轮询呈现」（10fps 定格感是已知取舍），Socket.IO 通道仍保留给未来更高帧率推送
需求（快照契约不变，REST 保留给调试 curl）。

裁判 REST 一览（全部操作写世界状态，操作后 GET /api/panel/view 立即可见）：

- GET  /api/panel/view              sim 内部通道：引擎真值直喂前端（SimWorld.panel_view
                                    + app 层附加会话态场景锁 scene_locked）
- POST /api/blocks/{color}/move      {x, y, yaw} 工作台局部系；被吸住的方块拒动（409）；
                                    场景锁定时拒动（409）
- POST /api/tray/move                {x, y, yaw} 工作台局部系；场景锁定时拒动（409）
- POST /api/cards/{slot}/move        {x, y, yaw} 工作台局部系；slot ∈ {1, 2}；
                                    场景锁定时拒动（409）
- POST /api/workbench/move           {x, y, yaw} 基坐标系；场景锁或 workbench.locked 时拒绝（409）
- POST /api/workbench/lock           {locked: bool}
- POST /api/scene/lock               {locked: bool} 场景锁（会话态内存，重启回默认不锁）
- GET  /api/scene/lock               场景锁状态 {"locked": bool}
- POST /api/panel/grip               开泵：直接调 SimWorld.grip()（与 TCP GRIP 同一实现）；
                                     泵开期间持续判定自动吸附；返回 {ok, holding, pump_on}
                                     （ok 恒 True——开关动作不会失败；holding 可为 null）
- POST /api/panel/release            关泵：直接调 SimWorld.release()（与 TCP 同一实现）；
                                     持有则解焊沉降落定；返回 {ok, holding, pump_on}
- POST /api/panel/right_block        {color} 扶正单块（保持 XY、彩色面朝上）
- POST /api/panel/right_all_blocks   全部扶正（持有任一方法块整体拒绝）
- POST /api/panel/rotate_yaw         {target, delta_deg} 对象 yaw 步进（绕世界 Z 轴，
                                     ±5/±45°）：block:<color> / tray / card:<slot>；
                                     分步过程动画（issue #553/#561，恒角速度真实推进）
- POST /api/arm/jog                  {axis, dir, step, gear} 点动（机械臂控制，场景锁不受限）
- POST /api/arm/goto                 {x, y, z, rx, ry, rz} 目标位姿直达（固定 FAST 挡）
- GET  /api/toolhead/mount           当前工具头安装参数（camera/suction 两节，滑块回显源）
- POST /api/toolhead/mount           {camera?: {...}, suction?: {...}} 实时调参（相机直写 +
                                     吸盘 rematerialize；MotionExecutor.busy 时 409 运动中拒调）
- POST /api/toolhead/mount/save      把当前运行态参数写回 simulator.yaml（ruamel round-trip）
- POST /api/toolhead/mount/reload    从 simulator.yaml 重读重置运行态（吸盘走 rematerialize）
- POST /api/cards/{slot}/image       请求体即图片字节（image/*），存为 TaskCard.image
- GET  /api/cards/{slot}/image       返回任务卡图片字节（无图 404，前端画占位卡）
- POST /api/randomize                {seed?: int} 调 world.randomize_layout
- POST /api/reset                    就地重置为默认布局（SimWorld.reset_to_default 走重物化），不替换世界对象
- GET  /api/layouts                  布局存档列表 {"names": [...], "last": 名|None}（issue #507）
- POST /api/layouts/save             {name} 保存当前布局快照（持有中 ok:false + 原因；运动中 409）
- POST /api/layouts/load             {name} 载入布局（场景锁/运动中 409；未知名 404；持有中/损坏 ok:false + 原因）
- POST /api/layouts/delete           {name} 删除布局（未知名 404）
- GET  /api/render/lighting          当前环境光档预设 {"preset": <id>}（渲染器实例属性）
- POST /api/render/lighting          {preset} 切换环境光档：对 CAPTURE 与面板预览两个
                                     渲染器 set_lighting（#795 双光源模型，只动环境层——
                                     腕部光由 DO_00 协议独占）；缺字段/非字符串 422、
                                     空串 400；**未知预设 id 不在本层校验**（预设表唯一数据源
                                     在 JS 侧 lights.js，未知 id 在下次出图时抛 SimulatorError）
- GET  /api/materials                表面材质清单 {"surfaces": {<surface>: {active, available}}}
                                     （#752 PR-3）：available 按档案 surface 字段归组（目录即
                                     唯一数据源，桌面只见桌面档/托盘只见托盘档）、active 来自
                                     渲染器实例属性
- POST /api/materials/activate       {surface, material} 切换表面材质：对 CAPTURE 与面板预览
                                     两个渲染器同步 set_materials（#752 PR-3）；缺字段/非字符串
                                     422、未知 surface 422、材质档案不属于该 surface（含跨组）422
- GET  /api/camera/distortion        当前镜头畸变五系数 {"k1","k2","p1","p2","k3"}
                                     （渲染器实例属性；无畸变能力渲染器各键 null）
- POST /api/camera/distortion        {k1,k2,p1,p2,k3} 实时调畸变：对 CAPTURE 与面板预览
                                     两个渲染器同步 set_distortion（#795 GLSL 后处理，
                                     下次出图生效）；缺字段/非数值 422；只改运行态不落盘
- POST /api/camera/distortion/save   把当前运行态畸变系数写回 simulator.yaml camera 节
                                     （ruamel round-trip）；渲染器无畸变能力 409
- POST /api/camera/distortion/reload 从 simulator.yaml 重读畸变系数重置运行态（文件
                                     缺失/键缺省 → 全零；文件损坏 → 409）

**双光源模型（#795；原 #747 / #752 PR-2 整档光影模式拆分）**：光照 = 环境光层 ×
腕部光层两个正交维度。环境档预设表唯一数据源在 `web/static/scene/lights.js`
（LIGHTING_PRESETS：default 标准顶光 / dim 压暗 / ambient_only 残余环境光），
Python 只存预设 id、不复制清单。`POST /api/render/lighting` 只改渲染器运行态的
环境光层（set_lighting，实际光照在下次出图时经 CapturePayload.lighting 由 JS
应用）；当前档经本端点与面板视图载荷（`lighting` 字段，按 #457 scene_locked 先例
由 app 层附加）双通道可读。腕部光开关唯一源 = DO_00 协议命令（LIGHT_ON/LIGHT_OFF
经 runner.on_light_change 写渲染器 wrist_light，面板/API 不提供腕部光写入口）；
当前开关经视图载荷 `wrist_light` 字段供面板 3D 观察窗同步。**面板切换不写回
simulator.yaml**（`lighting` 节只作启动初值，见 config/mount.py——无「面板修改
写回 yaml」的既有通用路径，不新造写回机制）。

**表面材质（#742 / #752 PR-3）**：材质档案唯一数据源在仓库根 `simulator_materials/*.json`
（glTF metallic-roughness，FastAPI 挂为静态路由 `/materials/`，JS 侧
`web/static/scene/materials.js` 按需 fetch 消费），Python 只存 {surface: 档案名}
映射、不复制参数。surface 白名单（`table` / `tray_board`）服务端单一来源在
`config/mount.py`（load_materials 同源）；`POST /api/materials/activate` 只改渲染器
运行态（set_materials，实际材质在下次出图时经 CapturePayload.materials 由 JS 应用，
面板页经视图载荷 `materials` 字段轮询后 applyMaterials 即时生效）。**面板切换不写回
simulator.yaml**（`materials` 节只作启动初值，同 `lighting` 口径）。

**拖拽钳制（issue #503）**：方块/托盘/任务卡的拖拽落点一律钳到隐形围栏内（对象整体
留在围栏内，工作台局部系轴对齐正方形钳制，见 SimWorld.clamp_point_to_fence）；工作台
自身拖拽不钳制（围栏随之移动）。**姿态人工干预错误语义**：right_*/rotate_yaw 被拒绝
（持有中/场景锁定/未知目标/非法档位）返回 ok:false + 原因字符串（HTTP 200，前端按
ok 分流），不抛 500。grip/release 是泵开关（issue #508，全幂等恒 ok），无 ok:false
分支。

**旋转步进过程动画（issue #553/#561）**：rotate_yaw 端点经 web 层 YawAnimator 把
一次步进拆成若干小步、按恒角速度（90°/s + 0.15s 下限）逐小步**真实推进**世界——
中间帧即真实状态（agent 中途拍照可见自洽半程位姿），骑板随动经
SimWorld.apply_yaw_delta → set_tray_pose 唯一实现每小步维持；前端零改动，10Hz 轮询
逐帧呈现；请求内推进完整动画后返回（返回即到位契约不变）。动画中再点打断续转
（旧请求 interrupted:true 提前返回，新动画从当前真实 yaw 续转）。场景级/对象级写入
端点（拖拽提交、随机、重置、载入布局、扶正、重物化调参）写世界前先令在途动画让位
（yaw_animator.stop_and_wait）；吸取/释放与动画共存（持有中方块每小步被随动排除）。

**裁判 POST 返回体统一切为面板视图载荷（SimWorld.panel_view() + app 层附加场景锁）**：
这些端点的唯一消费者就是本 Web 前端，属 sim 内部通道（ADR 0019 预留「内部信息走
sim 自有面板内部通道」）；对外 GET /api/snapshot 一字不改（协议红线），保留供测试
与 curl 调试。

图片上传用裸字节体而非 multipart 表单：python-multipart 不在依赖里（本 ticket
不加新依赖），裸字节对裁判场景够用，前端 fetch body=File 即可。
"""

from __future__ import annotations

import asyncio
import json
import math
from dataclasses import dataclass, replace
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from robot_protocol.pose import RobotPose, rpy_to_quaternion
from simulator.config.mount import (
    MATERIAL_SURFACES,
    ToolheadMount,
    load_camera_distortion,
    load_toolhead_mount,
    save_camera_distortion,
    save_toolhead_mount,
)
from simulator.motion.motion_executor import MOTION_PROFILES, MotionExecutor
from simulator.render.renderer import SceneRenderer
from simulator.store.layout_store import LayoutStore, sniff_image_ext
from simulator.web.yaw_animator import YawAnimator
from simulator.world.entities import CARD_HALF_X, CARD_HALF_Y, BlockColor, BlockState, TaskCard
from simulator.world.errors import SimulatorError
from simulator.world.world import SimWorld, clamp_point_to_fence

# 面板默认监听地址/端口（uvicorn 启动归 CLI ticket #408，这里先立常量供其复用）
PANEL_DEFAULT_HOST = "0.0.0.0"
PANEL_DEFAULT_PORT = 8090

# 静态资源目录（无构建纯静态前端；vendor/three.js 现场按 README 放置，gitignore 不入库）
STATIC_DIR = Path(__file__).parent / "static"

# 材质档案目录（issue #742 / #752 PR-3）：仓库根 simulator_materials/（入库，与
# simulator.yaml 同级），锚定方式同 config/mount.py MOUNT_CONFIG_PATH；挂为静态路由
# /materials/ 供 JS（scene/materials.js）按需 fetch——目录即档案唯一数据源。
# 入库目录缺失 = 仓库损坏 → create_panel_app 直接抛 SimulatorError，不兜底。
MATERIALS_DIR = Path(__file__).resolve().parents[3] / "simulator_materials"

# 任务卡图片媒体类型映射：扩展名（sniff_image_ext 唯一魔数源）→ MIME；未识别 → octet-stream
_IMAGE_MEDIA_TYPES = {"png": "image/png", "jpeg": "image/jpeg"}

# 机械臂点动轴/挡位常量（issue #457，端点校验用；与 net/robot_server ROTATE_REL 同口径）
JOG_TRANS_AXES = frozenset({"x", "y", "z"})
JOG_ROT_AXES = frozenset({"rx", "ry", "rz"})
GEAR_NAMES = frozenset(name for name, *_ in MOTION_PROFILES)

# 工具头安装参数字段映射（issue #469）：POST 请求体键 → ToolheadMount 字段名
# （camera/suction 两节；值与 simulator.yaml / ADR 0018 同构）
_CAMERA_FIELD_ATTRS = (
    ("dx", "camera_dx"),
    ("dy", "camera_dy"),
    ("dz", "camera_dz"),
    ("rx", "camera_rx"),
    ("ry", "camera_ry"),
    ("rz", "camera_rz"),
)
_SUCTION_FIELD_ATTRS = (
    ("mount_drop", "suction_mount_drop"),
    ("tilt_sx", "suction_tilt_sx"),
    ("tilt_sy", "suction_tilt_sy"),
    ("rest_length", "suction_rest_length"),
)


class _MoveRequest(BaseModel):
    """平面移动请求：x/y 米 + yaw 弧度（工作台局部系或基系，随端点语义）。"""

    x: float
    y: float
    yaw: float = 0.0


class _LockRequest(BaseModel):
    locked: bool


class _RandomizeRequest(BaseModel):
    """一键随机：可带种子复现，不传为真随机。"""

    seed: int | None = Field(default=None)


class _RightBlockRequest(BaseModel):
    """扶正单块：body 带颜色标识（BlockColor.value）。"""

    color: str


class _RotateYawRequest(BaseModel):
    """对象 yaw 步进：target 标识点选对象 + delta_deg 角度增量（度，±5/±45 档位）。

    target 格式："block:<color>"（方块）/ "tray"（托盘整板）/ "card:<slot>"（任务卡）。
    """

    target: str
    delta_deg: float


class _LayoutActionRequest(BaseModel):
    """布局存档操作请求（issue #507）：name = 布局名（save/load/delete 共用）。"""

    name: str


class _LightingRequest(BaseModel):
    """环境光档切换请求（#795 双光源模型）：preset = lights.js LIGHTING_PRESETS 键。

    非字符串/缺字段由 pydantic 422 拒绝；空串（含纯空白）在本端点显式 400 拒绝。
    非空字符串一律放行——预设表唯一数据源在 JS 侧 lights.js，未知 id 在下次出图
    时由 JS 抛 SimulatorError（Python 不复制清单）。只切环境光层，腕部光不受影响。
    """

    preset: str


class _MaterialActivateRequest(BaseModel):
    """表面材质切换请求（#752 PR-3）：surface ∈ MATERIAL_SURFACES 白名单、
    material = simulator_materials/<名>.json 档案名。

    非字符串/缺字段由 pydantic 422 拒绝；未知 surface / 档案不在目录内由本端点
    显式 422 拒绝（surface 白名单服务端单一来源 mount.py；档案目录即唯一数据源）。
    """

    surface: str
    material: str


class _DistortionRequest(BaseModel):
    """镜头畸变调参请求（#795）：OpenCV 惯例五系数，全量必填。

    k1/k2/k3 径向 + p1/p2 切向（次序与 simulator.yaml camera 节 / project_camera
    一致）。缺字段/非数值由 pydantic 422 拒绝；系数本身无合法区间（任何实数都有
    数学意义，极端值只是画面难看），不做范围校验。
    """

    k1: float
    k2: float
    p1: float
    p2: float
    k3: float


class _JogRequest(BaseModel):
    """点动请求：axis + 方向 + 步长（平移 mm / 旋转 °）+ 速度挡位。"""

    axis: str
    dir: int
    step: float = 0.5
    gear: str = "MEDIUM"


class _GotoRequest(BaseModel):
    """目标位姿直达：x/y/z 米 + rx/ry/rz 度（Z-Y-X 序 RPY），固定 FAST 挡。"""

    x: float
    y: float
    z: float
    rx: float = 0.0
    ry: float = 0.0
    rz: float = 0.0


class _CameraParams(BaseModel):
    """相机安装参数（法兰局部系：位置偏移米 + 安装姿态角弧度，ADR 0018；rz 全角度
    合法，issue #533）。全量或部分。"""

    dx: float | None = None
    dy: float | None = None
    dz: float | None = None
    rx: float | None = None
    ry: float | None = None
    rz: float | None = None


class _SuctionParams(BaseModel):
    """吸盘安装参数（法兰局部系：安装点下垂/倾角/静止长度，米/弧度）。全量或部分。"""

    mount_drop: float | None = None
    tilt_sx: float | None = None
    tilt_sy: float | None = None
    rest_length: float | None = None


class _MountRequest(BaseModel):
    """工具头安装参数调节请求（issue #469）：camera/suction 两节，全量或部分字段。

    非法值（如吸盘倾角大到轴不再指向工作方向）由 SuctionSpring 构造校验，
    经 422 透出（见 rematerialize）。
    """

    camera: _CameraParams | None = None
    suction: _SuctionParams | None = None


@dataclass
class _SceneLock:
    """面板会话态场景锁（web 层内存，重启回默认不锁）。

    锁定后拖拽类端点（blocks/tray/cards/workbench move）返 409；机械臂端点**不受限**
    （锁场景不锁臂）。与 `world.workbench.locked` 两级叠加：场景锁 = 总闸，
    workbench.locked 语义不变（默认 True 只锁工作台）。锁是 web 层会话态，**不放
    world**——面板视图（SimWorld.panel_view）是 world 层方法，锁由 app 层附加到
    视图载荷（见 `_view`）。
    """

    locked: bool = False


def _sniff_image_media_type(data: bytes) -> str:
    """按魔数嗅探图片字节的媒体类型：魔数嗅探唯一实现在 store/layout_store.sniff_image_ext，
    本函数只做扩展名 → MIME 映射（禁止第二份魔数表）。"""
    return _IMAGE_MEDIA_TYPES.get(sniff_image_ext(data), "application/octet-stream")


def _find_card(world: SimWorld, slot: int) -> TaskCard:
    for card in world.task_cards:
        if card.slot_index == slot:
            return card
    raise HTTPException(status_code=404, detail=f"任务卡卡位不存在: {slot}")


def _current_mount(world: SimWorld) -> ToolheadMount:
    """当前运行态工具头安装参数（相机字段直写 + 吸盘弹簧参数 → ToolheadMount，issue #469）。

    面板调参的权威读取：保存写回 / reload 重置 / GET 回显 / 部分调参合并都用它，
    全仓库唯一一处「ToolHead + SuctionSpring → ToolheadMount」映射。
    """
    toolhead = world.toolhead
    spring = toolhead.spring
    return ToolheadMount(
        camera_dx=toolhead.camera_dx,
        camera_dy=toolhead.camera_dy,
        camera_dz=toolhead.camera_dz,
        camera_rx=toolhead.camera_rx,
        camera_ry=toolhead.camera_ry,
        camera_rz=toolhead.camera_rz,
        suction_mount_drop=spring.mount_drop,
        suction_tilt_sx=spring.tilt_sx,
        suction_tilt_sy=spring.tilt_sy,
        suction_rest_length=spring.rest_length,
    )


def _mount_dict(mount: ToolheadMount) -> dict:
    """ToolheadMount → REST 载荷（camera/suction 两节，与 POST /api/toolhead/mount 请求同构）。"""
    return {
        "camera": {
            "dx": mount.camera_dx,
            "dy": mount.camera_dy,
            "dz": mount.camera_dz,
            "rx": mount.camera_rx,
            "ry": mount.camera_ry,
            "rz": mount.camera_rz,
        },
        "suction": {
            "mount_drop": mount.suction_mount_drop,
            "tilt_sx": mount.suction_tilt_sx,
            "tilt_sy": mount.suction_tilt_sy,
            "rest_length": mount.suction_rest_length,
        },
    }


def create_panel_app(
    world: SimWorld,
    renderer: SceneRenderer,
    executor: MotionExecutor | None = None,
    layout_store: LayoutStore | None = None,
    capture_renderer: SceneRenderer | None = None,
) -> FastAPI:
    """创建仿真 Web 面板 FastAPI 应用。

    world / renderer 均为引用注入：面板操作直接写 world；frame 端点调
    renderer.render_jpeg(world) 按当前法兰位姿出图。

    executor（issue #457）为运动执行器引用注入：机械臂控制端点（点动/直达）调
    `executor.move_to`，与 TCP 通道（net/robot_server）共用同一运动语义/串行锁；
    缺省 None 时机械臂端点返 503（既有测试 `create_panel_app(world, renderer)`
    零改动；runner 显式注入同一实例，见 runner.py）。

    layout_store（issue #507）为布局存档存取服务对象引用注入（缺省自建指向仓库
    `data/sim_layouts/`）；runner 显式传入与启动恢复同一个实例。save/load 端点
    的「运动中拒保存/载入」经注入的 executor.busy 判定（缺省 None 时跳过）。

    capture_renderer（#795 双光源模型）为 CAPTURE 全分辨率渲染器引用注入（runner 把
    与 vision_server 同一个渲染器传入）：环境光档切换需对**两个**渲染器（CAPTURE
    + 面板预览 renderer）同步 set_lighting——缺省 None 时 /api/render/lighting
    只切 renderer（单渲染器测试零改动）。
    """
    app = FastAPI(title="仿真 Web 面板", docs_url=None, redoc_url=None, openapi_url=None)
    # 材质档案目录入库（issue #742 / #752 PR-3）：缺失 = 仓库损坏，直接抛错不兜底
    # （GET /api/materials 的 available 与 POST 的档案名校验都以它为唯一数据源）
    if not MATERIALS_DIR.is_dir():
        raise SimulatorError(f"材质档案目录缺失（仓库损坏）: {MATERIALS_DIR}")
    # 静态挂载 simulator_materials/ → /materials/（档案唯一数据源；JS 按需 fetch）。
    # 须在 "/" 根挂载之前注册——根 StaticFiles 会吞掉一切未匹配路径。
    app.mount("/materials", StaticFiles(directory=MATERIALS_DIR), name="materials-static")
    scene_lock = _SceneLock()
    store = layout_store if layout_store is not None else LayoutStore()
    # 旋转步进动画执行器（issue #553/#561）：面板自有观感服务，与 world 共享同一实例
    yaw_animator = YawAnimator(world)

    def _surface_materials() -> dict[str, list[str]]:
        """按档案 surface 字段归组的可用档案名（{surface: [档案名，排序稳定]}）。

        目录即唯一数据源——不硬编码清单（新增档 = 放一个 JSON 并写对 surface 字段，
        API 自动归组）。读取失败 / 档案缺 surface 字段或值不在白名单 → SimulatorError
        （坏档案必须暴露，不静默跳过）。档案参数本身的完整校验在 JS 侧
        scene/materials.js（Python 只读归组字段，不复制参数——lighting 分工同款）。
        """
        grouped: dict[str, list[str]] = {surface: [] for surface in MATERIAL_SURFACES}
        for path in sorted(MATERIALS_DIR.glob("*.json")):
            try:
                profile = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise SimulatorError(f"材质档案读取失败: {path}（{exc}）") from exc
            surface = profile.get("surface") if isinstance(profile, dict) else None
            if surface not in MATERIAL_SURFACES:
                raise SimulatorError(
                    f"材质档案 {path} 的 surface 字段非法: {surface!r}（合法：{list(MATERIAL_SURFACES)}）"
                )
            grouped[surface].append(path.stem)
        return grouped

    def _view() -> dict:
        """面板视图载荷 + 会话态场景锁 + 环境光档 + 腕部光开关 + 表面材质映射（app
        层附加，world 保持纯 world 层）。

        全部裁判/机械臂 POST 与 GET /api/panel/view 统一返回本函数结果——前端单轮询源
        （10Hz）即可读到场景锁态与光照状态，无需第二个轮询端点；锁是 web 层会话态，
        塞进 world 层方法会污染世界模型，故在 app 层附加 `scene_locked` 字段；双光源
        （#795）同理在 app 层附加 `lighting`（环境光档）与 `wrist_light`（腕部光开关，
        DO_00 协议为源）、表面材质（#752 PR-3）附加 `materials` 字段（值 = 渲染器
        实例属性，按 #457 scene_locked 先例，不放 world）。
        """
        view = world.panel_view()
        view["scene_locked"] = scene_lock.locked
        view["lighting"] = renderer.lighting
        view["wrist_light"] = renderer.wrist_light
        view["materials"] = renderer.materials
        return view

    @app.exception_handler(SimulatorError)
    async def _simulator_error_handler(_request: Request, exc: SimulatorError) -> JSONResponse:
        """世界层业务异常（如散摆空间不足）→ 409，错误原样透出，不兜底。"""
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    # ---------- 状态与画面 ----------

    @app.get("/api/snapshot")
    async def get_snapshot() -> dict:
        """世界快照（SimWorld.snapshot() 原样透出，对外协议，字段一字不改）。"""
        return world.snapshot()

    @app.get("/api/panel/view")
    async def get_panel_view() -> dict:
        """面板内部视图（SimWorld.panel_view() + app 层附加场景锁）：引擎真值直喂前端。

        sim 自有面板内部通道（ADR 0019 预留），与对外 GET /api/snapshot 并行——
        方块/托盘板基系 3D 位姿（含 z 与四元数姿态）、几何尺寸表供前端纯渲染；
        对外 snapshot 字段一字不改。`scene_locked` 由 app 层附加（会话态场景锁，
        issue #457），不放 world。裁判 POST 返回体统一切为视图载荷。
        """
        return _view()

    @app.get("/api/frame.jpeg")
    async def get_frame() -> Response:
        """腕部相机实时画面（渲染器按当前法兰位姿出 JPEG）。

        渲染放线程池（issue #642）：软渲染一帧耗时随分辨率走数百毫秒，
        同步调用会把视图轮询/点动/TCP 全堵在同一事件循环上。
        """
        jpeg = await asyncio.to_thread(renderer.render_jpeg, world)
        return Response(content=jpeg, media_type="image/jpeg")

    # ---------- 裁判模式 ----------

    @app.post("/api/blocks/{color}/move")
    async def move_block(color: str, body: _MoveRequest) -> dict:
        if scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，拖拽操作被禁用")
        try:
            block_color = BlockColor(color)
        except ValueError:
            raise HTTPException(status_code=404, detail=f"未知方块颜色: {color}") from None
        block = next(b for b in world.blocks if b.color is block_color)
        if block.state is BlockState.GRIPPED:
            raise HTTPException(status_code=409, detail=f"方块 {color} 被吸盘持有中，拒动")
        # 裁判拖拽：工作台局部系位姿写入引擎（实体 = 引擎刚体视图，ADR 0019）；
        # 落点钳制在隐形围栏内（对象整体留在围栏内，issue #503；方块半边长 = edge/2）；
        # 在途旋转动画先让位（issue #561，同对象写入打断续转）
        half = block.edge / 2.0
        x, y = clamp_point_to_fence(body.x, body.y, half, half)
        await yaw_animator.stop_and_wait()
        world.set_block_pose(block, x, y, body.yaw)
        return _view()

    @app.post("/api/tray/move")
    async def move_tray(body: _MoveRequest) -> dict:
        if scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，拖拽操作被禁用")
        # 托盘板落点钳制（半宽读 Plate 实体，单一数据源；尺寸常量不复制数字）
        x, y = clamp_point_to_fence(body.x, body.y, world.tray.plate.half_x, world.tray.plate.half_y)
        # 托盘位姿写入：板上接触方块钢体随动（摩擦力简化等效，issue #549，
        # 骑板方块判定/变换/状态重判都在 set_tray_pose 内部）；在途旋转动画先让位
        # （issue #561：拖拽提交与动画同写托盘位姿，打断续转防交错）
        await yaw_animator.stop_and_wait()
        world.set_tray_pose(x, y, body.yaw)
        return _view()

    @app.post("/api/cards/{slot}/move")
    async def move_card(slot: int, body: _MoveRequest) -> dict:
        if scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，拖拽操作被禁用")
        card = _find_card(world, slot)
        # 任务卡落点钳制（卡几何单一数据源在 entities 常量）；在途旋转动画先让位（issue #561）
        x, y = clamp_point_to_fence(body.x, body.y, CARD_HALF_X, CARD_HALF_Y)
        await yaw_animator.stop_and_wait()
        card.x, card.y, card.yaw = x, y, body.yaw
        return _view()

    @app.post("/api/workbench/move")
    async def move_workbench(body: _MoveRequest) -> dict:
        # 两级叠加：场景锁 = 总闸（先查）；workbench.locked 语义不变（默认 True 只锁工作台）
        if scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，拖拽操作被禁用")
        if world.workbench.locked:
            raise HTTPException(status_code=409, detail="工作台已锁定，先 POST /api/workbench/lock 解锁")
        # 工作台变换变化 → 全实体（方块/托盘板）基系位姿须重镜像到引擎；
        # 重镜像改写全部引擎位姿，在途旋转动画先让位（issue #561）
        await yaw_animator.stop_and_wait()
        world.workbench.x, world.workbench.y, world.workbench.yaw = body.x, body.y, body.yaw
        world.sync_entities_to_engine()
        return _view()

    @app.post("/api/workbench/lock")
    async def lock_workbench(body: _LockRequest) -> dict:
        world.workbench.locked = body.locked
        return _view()

    @app.post("/api/cards/{slot}/image")
    async def upload_card_image(slot: int, request: Request) -> dict:
        """上传任务卡图片：请求体即图片字节，存为 TaskCard.image（渲染器直接解码贴图）。"""
        card = _find_card(world, slot)
        data = await request.body()
        if not data:
            raise HTTPException(status_code=400, detail="请求体为空：需要图片字节")
        card.image = data
        return _view()

    @app.get("/api/cards/{slot}/image")
    async def get_card_image(slot: int) -> Response:
        """任务卡图片字节（供 three.js 贴图）；未上传过图片时 404（前端画占位卡）。"""
        card = _find_card(world, slot)
        if not isinstance(card.image, bytes) or not card.image:
            raise HTTPException(status_code=404, detail=f"任务卡 {slot} 尚无上传图片")
        return Response(content=card.image, media_type=_sniff_image_media_type(card.image))

    @app.post("/api/randomize")
    async def randomize(body: _RandomizeRequest) -> dict:
        # 整体重摆：在途旋转动画先让位（issue #561）
        await yaw_animator.stop_and_wait()
        world.randomize_layout(seed=body.seed)
        return _view()

    @app.post("/api/reset")
    async def reset() -> dict:
        await yaw_animator.stop_and_wait()
        world.reset_to_default()
        return _view()

    # ---------- 布局存档（issue #507：多份命名布局存档） ----------
    #
    # 错误语义：保存/载入被拒（持有中/损坏/非法名）返回 ok:false + 原因（HTTP 200，
    # 结构化载荷让前端统一处理反馈）；未知名 404（客户端错误）；运动中/场景锁 409。
    # 保存与删除不改世界状态，不受场景锁约束；载入是场景级重摆，与拖拽同受锁约束。

    @app.get("/api/layouts")
    async def get_layouts() -> dict:
        """布局存档列表：names（含 layout.yaml 的存档名，排序）+ last（last 指针）。"""
        return {"names": store.list_layouts(), "last": store.read_last()}

    @app.post("/api/layouts/save")
    async def save_layout(body: _LayoutActionRequest) -> dict:
        """保存当前布局快照（同名覆盖，不弹确认）。持有中/非法名 → ok:false + 原因；
        运动中（executor.busy）→ 409。保存不改世界状态，不受场景锁约束。"""
        if executor is not None and executor.busy:
            raise HTTPException(status_code=409, detail="运动中拒保存：请等待当前运动结束后再保存布局")
        try:
            store.save(world, body.name)
        except SimulatorError as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True, "name": body.name}

    @app.post("/api/layouts/load")
    async def load_layout(body: _LayoutActionRequest) -> dict:
        """载入布局（场景级重摆）：场景锁/运动中 → 409；未知名 → 404；持有中/存档损坏
        → ok:false + 原因。成功返回后刷新 last 指针（store.apply 内部）。"""
        if scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，载入布局被禁用")
        if executor is not None and executor.busy:
            raise HTTPException(status_code=409, detail="运动中拒载入：请等待当前运动结束后再载入布局")
        if body.name not in store.list_layouts():
            raise HTTPException(status_code=404, detail=f"布局存档不存在: {body.name}")
        # 载入是场景级重摆（改写全部位姿），在途旋转动画先让位（issue #561）
        await yaw_animator.stop_and_wait()
        try:
            store.apply(world, body.name)
        except SimulatorError as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True, "name": body.name}

    @app.post("/api/layouts/delete")
    async def delete_layout(body: _LayoutActionRequest) -> dict:
        """删除布局存档；未知名 → 404。删除不改世界状态，不受场景锁约束。"""
        if body.name not in store.list_layouts():
            raise HTTPException(status_code=404, detail=f"布局存档不存在: {body.name}")
        store.delete(body.name)
        return {"ok": True}

    # ---------- 场景锁定键（issue #457，会话态内存，重启回默认不锁） ----------

    @app.get("/api/scene/lock")
    async def get_scene_lock() -> dict:
        """场景锁状态（面板会话态，独立端点供 curl/测试读取）。"""
        return {"locked": scene_lock.locked}

    @app.post("/api/scene/lock")
    async def set_scene_lock(body: _LockRequest) -> dict:
        scene_lock.locked = body.locked
        return _view()

    # ---------- 环境光档（#795 双光源模型；原 #747 / #752 PR-2 整档光影模式拆分） ----------
    #
    # 语义：环境档预设表唯一数据源在 JS 侧 lights.js（LIGHTING_PRESETS：default
    # 标准顶光 / dim 压暗 / ambient_only 残余环境光），Python 只存预设 id、不复制
    # 清单；POST 只改渲染器运行态的环境光层（set_lighting，实际光照在下次出图时经
    # CapturePayload.lighting 由 JS 应用）——**腕部光层正交不受影响**（腕部光唯一
    # 源 = DO_00 协议，见 runner.on_light_change）。切换对两个渲染器（CAPTURE 全
    # 分辨率 + 面板预览）同步——面板页（用户浏览器场景）由前端轮询视图载荷
    # lighting 字段后 applyLighting 即时同步；CAPTURE 出图页在下次 render 时生效。
    # **不写回 simulator.yaml**（`lighting` 节只作启动初值，见 config/mount.py
    # docstring）。

    @app.get("/api/render/lighting")
    async def get_lighting() -> dict:
        """当前环境光档预设（面板渲染器实例属性；GET 独立端点供 curl/测试读取）。

        前端面板场景的即时同步经视图载荷 `lighting` 字段（_view 附加）轮询获得，
        本端点是同一值的独立读取通道。无光影能力的渲染器（如 FakeJpegRenderer）
        返回 {"preset": null}。
        """
        return {"preset": renderer.lighting}

    @app.post("/api/render/lighting")
    async def set_lighting(body: _LightingRequest) -> dict:
        """切换环境光档：对 CAPTURE 与面板预览两个渲染器同步 set_lighting。

        只动环境光层（腕部光开关由 DO_00 协议独占，本端点绝不触碰）。空串（含纯
        空白）→ 400；缺字段/非字符串由 pydantic 422。非空字符串一律放行——预设表
        唯一数据源在 JS 侧 lights.js，**未知预设 id 不在本层校验**，在下次出图时
        由 JS 抛 SimulatorError（Python 不复制清单、不做静默回落）。
        """
        preset = body.preset.strip()
        if not preset:
            raise HTTPException(status_code=400, detail="preset 不能为空串")
        renderer.set_lighting(preset)
        if capture_renderer is not None:
            capture_renderer.set_lighting(preset)
        return {"preset": preset}

    # ---------- 表面材质（#742 / #752 PR-3） ----------
    #
    # 语义：材质档案唯一数据源在仓库根 simulator_materials/*.json（glTF
    # metallic-roughness，挂为 /materials/ 静态路由由 JS 消费），Python 只存
    # {surface: 档案名} 映射；POST 只改渲染器运行态（set_materials，实际材质在
    # 下次出图时经 CapturePayload.materials 由 JS 应用）。切换对两个渲染器（CAPTURE
    # 全分辨率 + 面板预览）同步；面板页由前端轮询视图载荷 materials 字段后
    # applyMaterials 即时同步。**不写回 simulator.yaml**（`materials` 节只作启动
    # 初值，见 config/mount.py）。surface 白名单服务端单一来源 mount.MATERIAL_SURFACES。

    @app.get("/api/materials")
    async def get_materials() -> dict:
        """表面材质清单：每个 surface 的当前激活档案名 + 可用档案名列表。

        available 按档案 surface 字段归组（目录即唯一数据源——桌面只见桌面档、
        托盘只见托盘档，跨组档案不混入）；active 来自渲染器实例属性（无材质能力
        的替身渲染器为 null）。
        """
        grouped = _surface_materials()
        active = renderer.materials or {}
        return {
            "surfaces": {
                surface: {"active": active.get(surface), "available": grouped[surface]} for surface in MATERIAL_SURFACES
            }
        }

    @app.post("/api/materials/activate")
    async def activate_material(body: _MaterialActivateRequest) -> dict:
        """切换表面材质：对 CAPTURE 与面板预览两个渲染器同步 set_materials。

        校验（不兜底）：surface 不在白名单 → 422；material 不是该 surface 归组的
        档案名（含跨组档案，如托盘档激活到桌面）→ 422；缺字段/非字符串由 pydantic
        422。档案参数本身的合法性由 JS 侧 scene/materials.js 应用时校验（坏档案在
        下次出图时抛错）。
        """
        if body.surface not in MATERIAL_SURFACES:
            raise HTTPException(
                status_code=422, detail=f"未知材质表面: {body.surface}（合法：{list(MATERIAL_SURFACES)}）"
            )
        available = _surface_materials()[body.surface]
        if body.material not in available:
            raise HTTPException(
                status_code=422,
                detail=f"材质档案不存在或不属于表面 {body.surface}: {body.material}（可扫描 simulator_materials/ 目录）",
            )
        updated = dict(renderer.materials or {})
        updated[body.surface] = body.material
        renderer.set_materials(updated)
        if capture_renderer is not None:
            capture_renderer.set_materials(dict(updated))
        return {"materials": updated}

    # ---------- 镜头畸变（#795：面板五参数调参 + 显式保存写回） ----------
    #
    # 语义：当前系数权威值 = 渲染器 camera.distortion（GLSL 后处理与 project_camera
    # 同一数学模型）；POST 只改运行态（对 CAPTURE 与面板预览两个渲染器同步
    # set_distortion，下次出图经 CapturePayload.distortion 全量直传生效）；「保存」
    # 经 save_camera_distortion 写回 simulator.yaml camera 节（ruamel round-trip
    # 保留注释/格式）。默认全零 = 无畸变（「好识别默认场景」红线）。真机畸变口径
    # 见 docs/design/12-simulator-realistic-rendering.md §7（等效零畸变为默认，
    # 非零用于验证去畸变链路）。

    def _distortion_dict() -> dict:
        """当前运行态畸变五系数 → REST 载荷（键名与 yaml/GLSL 一致）。"""
        coeffs = renderer.distortion
        if coeffs is None:
            return {"k1": None, "k2": None, "p1": None, "p2": None, "k3": None}
        k1, k2, p1, p2, k3 = coeffs
        return {"k1": k1, "k2": k2, "p1": p1, "p2": p2, "k3": k3}

    @app.get("/api/camera/distortion")
    async def get_distortion() -> dict:
        """当前镜头畸变五系数（渲染器实例属性；面板数值输入回显源）。

        无畸变能力的渲染器（如 FakeJpegRenderer）各键返回 null。
        """
        return _distortion_dict()

    @app.post("/api/camera/distortion")
    async def set_distortion(body: _DistortionRequest) -> dict:
        """实时调畸变（五系数全量）：对 CAPTURE 与面板预览两个渲染器同步
        set_distortion，下次出图生效（GLSL 后处理）。只改运行态，不落盘——
        持久化走 /api/camera/distortion/save（同 #469「调参不自动落盘」定案）。
        缺字段/非数值由 pydantic 422。
        """
        coeffs = (body.k1, body.k2, body.p1, body.p2, body.k3)
        renderer.set_distortion(coeffs)
        if capture_renderer is not None:
            capture_renderer.set_distortion(coeffs)
        return _distortion_dict()

    @app.post("/api/camera/distortion/save")
    async def save_distortion() -> dict:
        """保存畸变系数到 simulator.yaml：把当前运行态五系数写回 camera 节
        （ruamel round-trip 保留注释/格式/其他节）。只持久化、不改变运行态。
        无畸变能力的渲染器（distortion 为 None）→ 409（无值可保存，不静默写零）。
        """
        coeffs = renderer.distortion
        if coeffs is None:
            raise HTTPException(status_code=409, detail="当前渲染器无畸变能力，无系数可保存")
        save_camera_distortion(coeffs)
        return _distortion_dict()

    @app.post("/api/camera/distortion/reload")
    async def reload_distortion() -> dict:
        """重置为文件值：从 simulator.yaml 重读畸变五系数重置运行态（对 CAPTURE 与
        面板预览两个渲染器同步）。文件缺失/键缺省 → 全零（NO_DISTORTION 内置默认，
        load_camera_distortion 口径）；文件损坏 → SimulatorError（全局 handler 转 409）。
        """
        coeffs = load_camera_distortion()
        renderer.set_distortion(coeffs)
        if capture_renderer is not None:
            capture_renderer.set_distortion(coeffs)
        return _distortion_dict()

    # ---------- 吸盘按钮 + 姿态人工干预（issue #503/#508） ----------
    #
    # 错误语义：被拒绝（持有中/场景锁定/未知目标/非法档位）返回 ok:false + 原因字符串
    # （HTTP 200，前端按 ok 字段分流），不抛 500——与既有拖拽端点 409 风格区分：这些
    # 端点的唯一消费者是本 Web 前端，结构化 ok 载荷让前端统一处理反馈。
    # grip/release 是泵开关（issue #508）：GRIP=开泵、RELEASE=关泵，全幂等恒 ok，
    # 返回 {ok, holding, pump_on}，不做 ok:false 分支。

    @app.post("/api/panel/grip")
    async def panel_grip() -> dict:
        """开泵（GRIP）：直接调 SimWorld.grip()（与 TCP GRIP 同一底层实现，禁止复制抓放语义）。

        GRIP = 开泵，泵开期间持续判定自动吸附（引擎接触 + 投影圆包含）。返回
        {ok, holding, pump_on}——ok 恒 True（开关动作不会失败）；holding 为当前持有色
        （可为 null，吸没吸到由视觉复测/快照暴露）。**锁场景不锁臂**：吸盘按钮是机械臂
        操作，不受场景锁约束（与 arm/jog 同语义）。
        """
        block = world.grip()
        return {
            "ok": True,
            "holding": block.color.value if block else None,
            "pump_on": True,
        }

    @app.post("/api/panel/release")
    async def panel_release() -> dict:
        """关泵（RELEASE）：直接调 SimWorld.release()（与 TCP RELEASE 同一底层实现）。

        持有则解焊沉降落定、未持有只关泵。返回 {ok, holding, pump_on}——ok 恒 True，
        holding 恒 None（放下的语义）、pump_on 恒 False（泵已关）。
        """
        world.release()
        return {"ok": True, "holding": None, "pump_on": False}

    @app.post("/api/panel/right_block")
    async def right_block(body: _RightBlockRequest) -> dict:
        """扶正单块：保持方块 XY，姿态写回直立（彩色面朝上）。场景锁与持有中拒绝。"""
        if scene_lock.locked:
            return {"ok": False, "reason": "场景已锁定，扶正操作被禁用"}
        # 扶正写方块位姿，在途旋转动画先让位（issue #561）
        await yaw_animator.stop_and_wait()
        try:
            world.right_block(BlockColor(body.color))
        except (ValueError, SimulatorError) as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True}

    @app.post("/api/panel/right_all_blocks")
    async def right_all_blocks() -> dict:
        """全部扶正：所有方块原地直立。场景锁与持有中拒绝。"""
        if scene_lock.locked:
            return {"ok": False, "reason": "场景已锁定，扶正操作被禁用"}
        await yaw_animator.stop_and_wait()
        try:
            world.right_all_blocks()
        except SimulatorError as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True}

    @app.post("/api/panel/rotate_yaw")
    async def rotate_yaw(body: _RotateYawRequest) -> dict:
        """对象 yaw 步进（绕世界 Z 轴，±5°/±45°）：方块/托盘整板/任务卡——分步过程动画
        （issue #553/#561）：YawAnimator 按恒角速度逐小步真实推进（中间帧即真实状态，
        10Hz 轮询逐帧呈现），返回即到位；动画中再点打断续转，被打断的请求回
        interrupted:true。场景锁拒绝；档位/目标错误 ok:false。"""
        if scene_lock.locked:
            return {"ok": False, "reason": "场景已锁定，yaw 步进操作被禁用"}
        try:
            completed = await yaw_animator.rotate(body.target, body.delta_deg)
        except (ValueError, SimulatorError) as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True, "interrupted": not completed}

    # ---------- 机械臂控制（issue #457，复用 MotionExecutor；TCP 协议零改动） ----------

    @app.post("/api/arm/jog")
    async def arm_jog(body: _JogRequest) -> dict:
        """点动：相对当前法兰走一步。

        axis ∈ {x, y, z, rx, ry, rz}；dir ∈ {+1, -1}；step 平移为毫米、旋转为度
        （默认 0.5）；gear 五挡（默认 MEDIUM）。平移 = 当前位姿 + dir·step（米）；
        旋转 = ROTATE_REL 同口径——RPY 增量 Z-Y-X 序叠加当前姿态（rpy_to_quaternion）。
        运动中再发命令经执行器串行锁排队（与 TCP 同语义）。**锁场景不锁臂**：场景锁
        不影响本端点。未注入 executor 时 503。
        """
        if executor is None:
            raise HTTPException(status_code=503, detail="未注入 MotionExecutor，机械臂控制不可用")
        if body.axis not in JOG_TRANS_AXES and body.axis not in JOG_ROT_AXES:
            raise HTTPException(status_code=400, detail=f"未知点动轴: {body.axis}")
        if body.dir not in (-1, 1):
            raise HTTPException(status_code=400, detail=f"点动方向 dir 必须为 +1 或 -1: {body.dir}")
        if body.gear not in GEAR_NAMES:
            raise HTTPException(status_code=400, detail=f"未知运动挡位: {body.gear}")
        if body.step <= 0:
            raise HTTPException(status_code=400, detail=f"点动步长必须为正: {body.step}")
        current = world.toolhead.flange
        if body.axis in JOG_TRANS_AXES:
            offset = {"x": current.x, "y": current.y, "z": current.z}
            offset[body.axis] += body.dir * body.step / 1000.0  # mm → 米
            target = RobotPose(
                x=offset["x"],
                y=offset["y"],
                z=offset["z"],
                qw=current.qw,
                qx=current.qx,
                qy=current.qy,
                qz=current.qz,
            )
        else:
            # ROTATE_REL 同口径：RPY 增量 Z-Y-X 序叠加当前姿态（docs/design/coordinate-system.md §1）
            rpy = [current.rx, current.ry, current.rz]
            rpy[{"rx": 0, "ry": 1, "rz": 2}[body.axis]] += math.radians(body.dir * body.step)
            qw, qx, qy, qz = rpy_to_quaternion(rpy[0], rpy[1], rpy[2])
            target = RobotPose(x=current.x, y=current.y, z=current.z, qw=qw, qx=qx, qy=qy, qz=qz)
        outcome = await executor.move_to(target, body.gear)
        if outcome.status == "out_of_radius":
            raise HTTPException(status_code=409, detail="目标位姿超出工作半径，运动未启动")
        return _view()

    @app.post("/api/arm/goto")
    async def arm_goto(body: _GotoRequest) -> dict:
        """目标位姿直达：XYZ 米 + RX/RY/RZ 度（Z-Y-X 序 RPY，rpy_to_quaternion），**固定 FAST 挡**。

        与真机 GUI ArmMovePanel 的 manualPose 输入口径一致（前端 UI 用 mm/° 展示，
        米制换算在前端 panel_logic.gotoRequest）。场景锁不影响本端点。
        """
        if executor is None:
            raise HTTPException(status_code=503, detail="未注入 MotionExecutor，机械臂控制不可用")
        qw, qx, qy, qz = rpy_to_quaternion(math.radians(body.rx), math.radians(body.ry), math.radians(body.rz))
        target = RobotPose(x=body.x, y=body.y, z=body.z, qw=qw, qx=qx, qy=qy, qz=qz)
        outcome = await executor.move_to(target, "FAST")
        if outcome.status == "out_of_radius":
            raise HTTPException(status_code=409, detail="目标位姿超出工作半径，运动未启动")
        return _view()

    # ---------- 工具头安装参数调节（issue #469：面板滑块实时调参 + 显式保存写回） ----------

    @app.get("/api/toolhead/mount")
    async def get_mount() -> dict:
        """当前工具头安装参数（camera/suction 两节，与 POST 请求体同构）：面板滑块回显源。

        与面板视图载荷（toolhead.camera/suction 段）并行：视图段的 suction 只有安装
        几何派生（mount/axis/rest_length），原始倾角 tilt_sx/tilt_sy 不在此列，滑块
        初始化与调参后回读经本端点取原始十参数（唯一源 = 当前运行态）。
        """
        return _mount_dict(_current_mount(world))

    @app.post("/api/toolhead/mount")
    async def adjust_mount(body: _MountRequest) -> dict:
        """实时调参（十参数全量或部分）：吸盘参数 → `world.rematerialize(mount)` 重建
        引擎场景；相机参数 → 字段直写（活参数，不重建引擎）。

        **运动中拒调**：`MotionExecutor.busy`（运动锁占用中 = 插值循环正在写引擎）时
        返 409——重建会抽掉其脚下状态（#485 前提）。未注入 executor 时无运动通道，
        不做 busy 检查。非法吸盘倾角由 SuctionSpring 构造校验（rematerialize 内，
        失败不改变世界状态）经 422 透出。
        """
        if executor is not None and executor.busy:
            raise HTTPException(status_code=409, detail="运动中拒调：请等待当前运动结束后再调节工具头安装参数")
        if body.camera is None and body.suction is None:
            raise HTTPException(status_code=400, detail="请求体为空：至少提供 camera 或 suction 一节")
        # 合并请求更新到当前运行态参数（frozen dataclass 用 dataclasses.replace 重建）
        merged = _current_mount(world)
        if body.camera is not None:
            for key, attr in _CAMERA_FIELD_ATTRS:
                value = getattr(body.camera, key)
                if value is not None:
                    merged = replace(merged, **{attr: value})
        if body.suction is not None:
            for key, attr in _SUCTION_FIELD_ATTRS:
                value = getattr(body.suction, key)
                if value is not None:
                    merged = replace(merged, **{attr: value})
        if body.suction is not None:
            # 吸盘参数 → rematerialize 重建引擎场景（合并后的相机参数随 mount 一并应用）；
            # 重建会抽掉在途旋转动画脚下的引擎状态，先令其让位（issue #561，#485 同前提）
            await yaw_animator.stop_and_wait()
            try:
                world.rematerialize(merged)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        else:
            # 仅相机参数 → 字段直写（活参数，不重建引擎）
            world.toolhead.camera_dx = merged.camera_dx
            world.toolhead.camera_dy = merged.camera_dy
            world.toolhead.camera_dz = merged.camera_dz
            world.toolhead.camera_rx = merged.camera_rx
            world.toolhead.camera_ry = merged.camera_ry
            world.toolhead.camera_rz = merged.camera_rz
        return _view()

    @app.post("/api/toolhead/mount/save")
    async def save_mount() -> dict:
        """保存到 simulator.yaml：把当前运行态参数写回 YAML（ruamel round-trip 保留
        注释/格式/未知节）。只持久化、不改变运行态——调参只改运行态不自动落盘，
        显式保存才写回（issue #469 定案）。
        """
        save_toolhead_mount(_current_mount(world))
        return _view()

    @app.post("/api/toolhead/mount/reload")
    async def reload_mount() -> dict:
        """重置为文件值：从 simulator.yaml 重读（load_toolhead_mount 现成）重置运行态，
        吸盘参数同样走 rematerialize（重建引擎场景）。运动中同样拒调（409）；
        文件中途损坏 → SimulatorError（全局 handler 转 409）；吸盘倾角非法 → 422。
        """
        if executor is not None and executor.busy:
            raise HTTPException(status_code=409, detail="运动中拒调：请等待当前运动结束后再重置工具头安装参数")
        mount = load_toolhead_mount()
        # 吸盘参数重置走 rematerialize 重建引擎场景，在途旋转动画先让位（issue #561）
        await yaw_animator.stop_and_wait()
        try:
            world.rematerialize(mount)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _view()

    # ---------- 静态前端（无构建，index.html 直挂根路径） ----------

    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="panel-static")

    return app
