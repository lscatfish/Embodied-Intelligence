# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板 FastAPI 应用工厂（issue #407 / #457；组合根 issue #868）。

`create_panel_app(world, renderer, executor=None)` 注入仿真世界与渲染器（引用注入，
面板操作直接写世界状态，渲染器按当前法兰位姿出图——与仿真机械臂 TCP 服务
（issue #405）共享同一个 SimWorld 实例时，面板所见即 TCP 指令所改）。

**组合根（issue #868）**：本模块是组装入口，不再持有路由 handler——构造
`PanelContext`（共享状态：world/renderer/executor/layout_store/capture_renderer/
scene_lock/yaw_animator + `view()` 视图载荷）后，把 7 个 `web/routes/` 域路由
（scene/layouts/render/panel/arm/mount/profiles）逐个 `register_xxx_routes(router, ctx)`
注册进 FastAPI；SimulatorError 全局 handler（→409）、`/materials/` 与 `/` 静态
挂载留在本层。路由路径/HTTP 方法/请求模型/状态码/返回载荷与拆分前一字不差。

通信方案（V1 从简）：**REST 轮询，不上 Socket.IO**。面板是低频人机界面——快照
10Hz、腕部相机图 ~2Hz、裁判操作均为离散事件；轮询在浏览器端是 setInterval +
fetch，服务端是普通路由，无连接生命周期/断线重连语义要维护。python-socketio
已是依赖；旋转步进动画（issue #553/#561）定案走「后端分步真实推进 + 现有 10Hz
轮询呈现」（10fps 定格感是已知取舍），Socket.IO 通道仍保留给未来更高帧率推送
需求（快照契约不变，REST 保留给调试 curl）。

裁判 REST 一览（全部操作写世界状态，操作后 GET /api/panel/view 立即可见；
handler 实现归属见 `web/routes/` 各域模块）：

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
- POST /api/cards/{slot}/image       请求体即图片字节（image/*），经 CardTextureService
                                     校验后存为 TaskCard.image；坏图 422（旧图保持），
                                     空体 400（#960：上传端只接受可解码图片）
- GET  /api/cards/{slot}/image       返回任务卡原始上传字节（逐字节无损；无图 404）。
                                     仅保留给上传回显与面板 3D 观察窗——CAPTURE 渲染
                                     不再请求本端点（任务卡内容经渲染快照下发，#960）
- POST /api/randomize                {seed?: int} 调 world.randomize_layout（场景级重摆：场景锁定时 409）
- POST /api/reset                    就地重置为默认布局（SimWorld.reset_to_default 走重物化），不替换世界对象（场景级重摆：场景锁定时 409）
- GET  /api/layouts                  布局存档列表 {"names": [...], "last": 名|None}（issue #507）
- POST /api/layouts/save             {name} 保存当前布局快照（持有中 ok:false + 原因；运动中 409）
- POST /api/layouts/load             {name} 载入布局（场景锁/运动中 409；未知名 404；持有中/损坏 ok:false + 原因）
- POST /api/layouts/delete           {name} 删除布局（未知名 404）
- GET  /api/profiles                 设备档案列表 {"names": [...], "active": 名|None}（issue #1411）
- POST /api/profiles/save            {name} 保存当前渲染运行态为档案（畸变/线宽/视场角/
                                     材质四节，#1413 视场角与畸变/线宽同节语义；
                                     同名覆盖四节保留其余节；损坏/非法名 ok:false + 原因；
                                     成功后写激活指针）
- POST /api/profiles/load            {name} 载入档案到渲染运行态（未知名 404；
                                     损坏 ok:false + 原因；成功后写激活指针）
- POST /api/profiles/delete          {name} 删除档案（未知名 404；删除激活档案时清指针）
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
- POST /api/camera/distortion/save   把当前运行态畸变系数写入激活渲染档案（其余节
                                     保留；issue #1412：写回目标自 simulator.yaml
                                     迁移至档案，调参不自动落盘语义不变）
- POST /api/camera/distortion/reload 从激活渲染档案重读畸变系数重置运行态（指针
                                     缺失自动补 default；档案损坏 → 409）
- GET  /api/camera/fov              当前相机水平视场角 {"horizontal_fov_deg": 度}
                                     （#1413：物理变焦语义，RenderState 运行态）
- POST /api/camera/fov              {horizontal_fov_deg} 实时调视场角：下一帧快照
                                     CameraFrame.fx/fy 按新 FOV 重算直传（WebGL
                                     CapturePayload 与 OptiX CameraDesc 双端零改动）；
                                     缺字段/非数值 422、越界（40~80° 外）422；
                                     只改运行态不落盘
- POST /api/camera/fov/save         把当前运行态视场角写入激活渲染档案 camera 节
                                     （其余节保留；指针缺失自动补 default）
- POST /api/camera/fov/reload       从激活渲染档案重读视场角重置运行态（指针缺失
                                     自动补 default；旧档案缺键按默认 60° 兼容）
- GET  /api/camera/exposure         当前通光量 {"exposure": 倍数}（#1414：线性域
                                     曝光增益，RenderState 运行态）
- POST /api/camera/exposure         {exposure} 实时调通光量：下一帧快照 exposure
                                     字段直传 WebGL tone map uniform 与 OptiX
                                     后处理内核（Neutral 曲线前乘，两链同语义）；
                                     缺字段/非数值 422、越界（0.25~4.0 外）422；
                                     只改运行态不落盘
- POST /api/camera/exposure/save    把当前运行态通光量写入激活渲染档案 camera 节
                                     （其余节保留；指针缺失自动补 default）
- POST /api/camera/exposure/reload  从激活渲染档案重读通光量重置运行态（指针缺失
                                     自动补 default；旧档案缺键/空映射按默认 1.0
                                     兼容）
- GET  /api/camera/grain            当前出图颗粒幅度 {"grain": 线性域 ±}（#1419：
                                     均匀亮度噪声，RenderState 运行态）
- POST /api/camera/grain            {grain} 实时调颗粒：下一帧快照 grain 字段直传
                                     WebGL finish pass uniform 与 OptiX 后处理内核
                                     （tone map 后线性域加噪，两链同语义）；
                                     缺字段/非数值 422、越界（0.0~0.05 外）422；
                                     只改运行态不落盘
- POST /api/camera/grain/save       把当前运行态颗粒幅度写入激活渲染档案 camera 节
                                     （其余节保留；指针缺失自动补 default）
- POST /api/camera/grain/reload     从激活渲染档案重读颗粒幅度重置运行态（指针缺失
                                     自动补 default；旧档案缺键按默认 0.012 兼容）
- GET  /api/render/optix-profile      OptiX 档位状态 {available, active, saved,
                                     profiles, switching}（#961；saved 每次从
                                     simulator.yaml 重读）
- POST /api/render/optix-profile      {profile} 应用档位：只改运行态，候选 renderer
                                     prepare 就绪后帧边界换入（失败保留旧档）；
                                     未知档 422、非 OptiX 后端/切换中 409
- POST /api/render/optix-profile/save 保存当前 active 档到 simulator.yaml
                                     render.optix.profile（ruamel round-trip）
- POST /api/render/optix-profile/reload 读文件档位并走同一热切路径重置（切换失败
                                     active 保持）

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
（旧请求 interrupted:true 提前返回，新动画从当前真实 yaw 续转）。场景级写入端点
（随机、重置、载入布局、重物化调参）统一经 `PanelContext.scene_write_window`
独占（issue #1098）：先占运动通道（在途/新运动排队，不在重建脚下插值）再令在途
动画让位；对象级写入端点（拖拽提交、扶正）只令在途动画让位
（yaw_animator.stop_and_wait，与运动并存的既有语义）；吸取/释放与动画共存
（持有中方块每小步被随动排除）。

**裁判 POST 返回体统一切为面板视图载荷（SimWorld.panel_view() + app 层附加场景锁）**：
这些端点的唯一消费者就是本 Web 前端，属 sim 内部通道（ADR 0019 预留「内部信息走
sim 自有面板内部通道」）；对外 GET /api/snapshot 一字不改（协议红线），保留供测试
与 curl 调试。

图片上传用裸字节体而非 multipart 表单：python-multipart 不在依赖里（本 ticket
不加新依赖），裸字节对裁判场景够用，前端 fetch body=File 即可。
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from simulator.config.mount import (  # noqa: F401 — 组合根自身不调用，但须保留为模块属性：
    load_lighting_config,  # render_state 缺省自建消费（本模块）
    load_toolhead_mount,  # routes/mount 经本模块属性访问（测试 monkeypatch 目标）
    save_toolhead_mount,  # routes/mount 经本模块属性访问（测试 monkeypatch 目标）
)
from simulator.motion.motion_executor import MotionExecutor
from simulator.render.capture import CaptureService
from simulator.render.card_texture import CardTextureService
from simulator.render.materials import MATERIALS_DIR, load_material_catalog
from simulator.render.optix.profile_service import OptixProfileService
from simulator.render.state import RenderState
from simulator.store.layout_store import LayoutStore
from simulator.store.profile_store import DISTORTION_KEYS, ProfileStore
from simulator.web.routes.arm import register_arm_routes
from simulator.web.routes.layouts import register_layouts_routes
from simulator.web.routes.mount import register_mount_routes
from simulator.web.routes.panel import register_panel_routes
from simulator.web.routes.profiles import register_profiles_routes
from simulator.web.routes.render import register_render_routes
from simulator.web.routes.scene import register_scene_routes
from simulator.web.yaw_animator import YawAnimator
from simulator.world.errors import SimulatorError
from simulator.world.world import SimWorld

# 面板默认监听地址/端口（uvicorn 启动归 CLI ticket #408，这里先立常量供其复用）
PANEL_DEFAULT_HOST = "0.0.0.0"
PANEL_DEFAULT_PORT = 8090

# 静态资源目录（无构建纯静态前端；vendor/three.js 现场按 README 放置，gitignore 不入库）
STATIC_DIR = Path(__file__).parent / "static"

# 材质档案目录：单一来源在 render/materials.py（MATERIALS_DIR，#923 收敛——本模块
# import 消费，挂为静态路由 /materials/ 供归档查阅；运行时渲染不 fetch）


@dataclass
class _SceneLock:
    """面板会话态场景锁（web 层内存，重启回默认不锁）。

    锁定后拖拽类端点（blocks/tray/cards/workbench move）与场景级重摆端点
    （载入布局/一键随机/场景重置）返 409；机械臂端点**不受限**（锁场景不锁臂）。
    与 `world.workbench.locked` 两级叠加：场景锁 = 总闸，
    workbench.locked 语义不变（默认 True 只锁工作台）。锁是 web 层会话态，**不放
    world**——面板视图（SimWorld.panel_view）是 world 层方法，锁由 app 层附加到
    视图载荷（见 `PanelContext.view`）。
    """

    locked: bool = False


class FailNextCaptureController(Protocol):
    """一次一采图失败注入控制器（面板裁判模式，issue #1403）。

    实现 = ``net.vision_server.SimVisionTcpServer``：``arm_fail_next_capture()``
    置位后下一次视觉 TCP CAPTURE 回 ``FAILED;0;CAPTURE;`` 并自动解除。面板层
    只持协议不持实现，由组合根（runner）注入工厂晚绑定。
    """

    @property
    def fail_next_capture_armed(self) -> bool: ...

    def arm_fail_next_capture(self) -> bool: ...


@dataclass
class PanelContext:
    """面板域路由共享上下文（issue #868）：组合根构造后注入各 `register_xxx_routes`。

    字段 = `create_panel_app` 注入件 + web 层会话态（场景锁/旋转动画）。渲染面
    （#923/ADR 0025）：preview_capture 为面板预览出图服务（frame.jpeg 经 CaptureService
    快照出图）；render_state 为共享渲染状态唯一运行态（环境光档/材质/畸变的读写
    都走它——旧「双 renderer 同步」已删，渲染器零状态）；profile_store 为渲染档案
    存储服务对象（issue #1410，#1411 路由消费）。
    """

    world: SimWorld
    preview_capture: CaptureService
    executor: MotionExecutor | None
    layout_store: LayoutStore
    profile_store: ProfileStore  # 渲染档案存储层（issue #1410；#1411 路由消费）
    render_state: RenderState
    card_textures: CardTextureService
    optix_profiles: OptixProfileService  # OptiX 档位运行时切换（#961；非 optix 后端恒 unavailable）
    scene_lock: _SceneLock  # 会话态场景锁（web 层）
    yaw_animator: YawAnimator  # 旋转步进动画（web 层）
    # 一次一采图失败注入控制器工厂（issue #1403）：panel app 构造早于 vision
    # server 创建（ADR 0025 启动顺序），组合根注入工厂晚绑定；None = 未接线
    # （测试装配/无视觉 TCP），端点回 ok:false 不兜底
    fail_next_capture: Callable[[], FailNextCaptureController | None] | None = None

    def view(self) -> dict:
        """面板视图载荷 + 会话态场景锁 + 光照/腕部光/材质（app 层附加）。

        全部裁判/机械臂 POST 与 GET /api/panel/view 统一返回本函数结果——前端单轮询源
        （10Hz）即可读到场景锁态与渲染状态，无需第二个轮询端点。附加字段（不放
        world，保持纯 world 层）：
        - `scene_locked`：web 层会话态；
        - `lighting`：完整光照定义 + active 档（RenderStateView.lighting_payload，
          前端下拉选项与 applyLighting 消费完整定义，#923）；
        - `wrist_light`：腕部光开关（读世界快照 toolhead.light_on——DO_00 协议为
          唯一写源，渲染状态不复制开关）；
        - `materials`：{surface: 完整材质档案}（applyMaterials 直接消费，JS 不再
          运行时 fetch）。
        """
        view = self.world.panel_view()
        state = self.render_state.view()
        view["scene_locked"] = self.scene_lock.locked
        view["lighting"] = state.lighting_payload()
        view["wrist_light"] = view["toolhead"]["light_on"]
        view["materials"] = state.materials_payload()
        return view

    @contextlib.asynccontextmanager
    async def scene_write_window(self) -> AsyncIterator[None]:
        """场景级写入（引擎重建/重摆：重物化调参、重置为文件值、载入布局、随机、
        重置）统一独占前置（issue #1098）。

        先占运动通道（`MotionExecutor.exclusive_window`——「busy 快照 → 让位 →
        重建」的 await 缝隙从执行器源上闭合，窗口内新运动排队不启动、在途运动
        走完后窗口才进入），再打断在途 yaw 动画并等其退出（#561 让位）；之后
        写入者独占引擎场景。锁序 motion → anim 单向（无反向嵌套路径，无死锁）。
        executor 未注入（测试装配，无运动通道）时退化为仅令动画让位。调用方
        保留各自的 busy 409 快速失败（调参/载入，#469）——409 是 UX 优化，
        正确性由本窗口的持锁事实保证。
        """
        if self.executor is None:
            await self.yaw_animator.stop_and_wait()
            yield
            return
        async with self.executor.exclusive_window():
            await self.yaw_animator.stop_and_wait()
            yield


def create_panel_app(
    world: SimWorld,
    preview_capture: CaptureService,
    executor: MotionExecutor | None = None,
    layout_store: LayoutStore | None = None,
    profile_store: ProfileStore | None = None,
    render_state: RenderState | None = None,
    card_textures: CardTextureService | None = None,
    optix_profiles: OptixProfileService | None = None,
    fail_next_capture: Callable[[], FailNextCaptureController | None] | None = None,
) -> FastAPI:
    """创建仿真 Web 面板 FastAPI 应用（组合根，issue #868）。

    world / preview_capture 均为引用注入：面板操作直接写 world；frame 端点经
    preview_capture.render_jpeg()（快照原子组装，#923）按当前法兰位姿出图。

    executor（issue #457）为运动执行器引用注入：机械臂控制端点（点动/直达）调
    `executor.move_to`，与 TCP 通道（net/robot_server）共用同一运动语义/串行锁；
    缺省 None 时机械臂端点返 503（既有测试 `create_panel_app(world, renderer)`
    零改动；runner 显式注入同一实例，见 runner.py）。

    layout_store（issue #507）为布局存档存取服务对象引用注入（缺省自建指向仓库
    `data/sim_layouts/`）；runner 显式传入与启动恢复同一个实例。

    profile_store（issue #1410/#1411/#1412）为渲染档案存取服务对象引用注入（缺省
    自建指向仓库 `data/sim_profiles/`）；存到 PanelContext 供 #1411 面板档案路由与
    #1412 畸变/线宽 save/reload 端点消费。

    render_state（#923/ADR 0025）为共享渲染状态（环境光档/材质/畸变/视场角唯一
    运行态，runner 与 CAPTURE 服务传同一实例——两个出图链路消费同一状态）；缺省
    None 时自建（simulator.yaml 光照定义 + simulator_materials 目录 + 激活渲染档案
    的畸变/线宽/材质/视场角初值，与 runner 缺省装配同源口径，issue #1412/#1413）。

    card_textures（#960）为任务卡像素契约服务（上传校验 + 渲染解码共用）；缺省
    None 时自建一个实例，且若 render_state 也是缺省自建的，把**同一实例**注入该
    RenderState（缺省装配共享单例，不各建缓存）；runner 显式构造并同源注入两处。

    optix_profiles（#961）为 OptiX 档位运行时切换服务；缺省 None 时自建恒
    unavailable 的服务（provider 无绑定——CAPTURE 选择结果缺失/非 optix 后端，
    面板档位控件禁用）。runner 注入经 provider 晚读真实选择结果的实例。

    fail_next_capture（issue #1403）为一次一采图失败注入控制器**工厂**：
    panel app 构造早于 vision server 创建（ADR 0025 启动顺序），组合根注入
    ``lambda: vision_server`` 晚绑定；缺省 None = 未接线，对应端点回 ok:false。
    """
    app = FastAPI(title="仿真 Web 面板", docs_url=None, redoc_url=None, openapi_url=None)
    # 任务卡像素契约服务缺省自建（#960）：render_state 缺省装配时注入同一实例
    if card_textures is None:
        card_textures = CardTextureService()
    store = layout_store if layout_store is not None else LayoutStore()
    profile_store_obj = profile_store if profile_store is not None else ProfileStore()
    # 渲染状态缺省自建（与 runner 同源装配）：lighting 节 + 材质目录 + **激活档案**
    # （issue #1412：畸变/线宽/材质/相机视场角初值从 active profile 取，与 runner
    # 缺省装配口径一致——runner 侧 profile 迁移与档案读取在 run_sim 启动段完成）
    if render_state is None:
        lighting_config = load_lighting_config()
        profile = profile_store_obj.load_active()
        render_state = RenderState(
            lighting=lighting_config.definition,
            materials=load_material_catalog(),
            active_lighting=lighting_config.active,
            active_materials=dict(profile.materials),
            distortion=tuple(profile.camera["distortion"][key] for key in DISTORTION_KEYS),
            tray_line_width=profile.tray_print["ring_line_width"],
            camera_fov_deg=profile.camera["horizontal_fov_deg"],
            exposure=profile.camera["exposure"],
            grain=profile.camera["grain"],
            card_textures=card_textures,
        )
    # OptiX 档位服务缺省自建（#961）：恒 unavailable（无 CAPTURE 选择绑定——
    # 非 runner 装配路径下面板档位控件禁用，路由层不做 None 分支）
    if optix_profiles is None:
        optix_profiles = OptixProfileService(lambda: None, lambda: None)
    # 材质档案目录入库（issue #742 / #752 PR-3）：缺失 = 仓库损坏，直接抛错不兜底
    # （GET /api/materials 的 available 与 POST 的档案名校验都以它为唯一数据源）
    if not MATERIALS_DIR.is_dir():
        raise SimulatorError(f"材质档案目录缺失（仓库损坏）: {MATERIALS_DIR}")
    # 静态挂载 simulator_materials/ → /materials/（档案唯一数据源；JS 按需 fetch）。
    # 须在 "/" 根挂载之前注册——根 StaticFiles 会吞掉一切未匹配路径。
    app.mount("/materials", StaticFiles(directory=MATERIALS_DIR), name="materials-static")
    scene_lock = _SceneLock()
    # 旋转步进动画执行器（issue #553/#561）：面板自有观感服务，与 world 共享同一实例
    yaw_animator = YawAnimator(world)
    ctx = PanelContext(
        world=world,
        preview_capture=preview_capture,
        executor=executor,
        layout_store=store,
        profile_store=profile_store_obj,
        render_state=render_state,
        card_textures=card_textures,
        optix_profiles=optix_profiles,
        scene_lock=scene_lock,
        yaw_animator=yaw_animator,
        fail_next_capture=fail_next_capture,
    )

    # 世界层业务异常（如散摆空间不足）→ 409，错误原样透出，不兜底（组合根注册全局
    # handler；经 add_exception_handler 而非装饰器注册，app.py 不再有任何路由装饰器）
    async def _simulator_error_handler(_request: Request, exc: SimulatorError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    app.add_exception_handler(SimulatorError, _simulator_error_handler)

    # 7 域路由（issue #868）：每域一个 APIRouter，经 register_xxx_routes(router, ctx)
    # 注册（HTTP 面与拆分前单工厂一字不差）
    for register in (
        register_scene_routes,
        register_layouts_routes,
        register_render_routes,
        register_panel_routes,
        register_arm_routes,
        register_mount_routes,
        register_profiles_routes,
    ):
        router = APIRouter()
        register(router, ctx)
        app.include_router(router)

    # ---------- 静态前端（无构建，index.html 直挂根路径） ----------

    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="panel-static")

    return app
