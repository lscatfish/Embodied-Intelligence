"""仿真 Web 面板 FastAPI 应用工厂（issue #407）。

`create_panel_app(world, renderer)` 注入仿真世界与渲染器（引用注入，面板操作直接
写世界状态，渲染器按当前法兰位姿出图——与仿真机械臂 TCP 服务（issue #405）
共享同一个 SimWorld 实例时，面板所见即 TCP 指令所改）。

通信方案（V1 从简）：**REST 轮询，不上 Socket.IO**。面板是低频人机界面——快照
10Hz、腕部相机图 ~2Hz、裁判操作均为离散事件；轮询在浏览器端是 setInterval +
fetch，服务端是普通路由，无连接生命周期/断线重连语义要维护。python-socketio
已是依赖，若后续需要"运动中位姿平滑动画"等高帧率推送，再在此加 Socket.IO 通道
（快照契约不变，REST 保留给调试 curl）。

裁判 REST 一览（全部操作写世界状态，操作后 GET /api/panel/view 立即可见）：

- GET  /api/panel/view              sim 内部通道：引擎真值直喂前端（SimWorld.panel_view）
- POST /api/blocks/{color}/move      {x, y, yaw} 工作台局部系；被吸住的方块拒动（409）
- POST /api/tray/move                {x, y, yaw} 工作台局部系
- POST /api/cards/{slot}/move        {x, y, yaw} 工作台局部系；slot ∈ {1, 2}
- POST /api/workbench/move           {x, y, yaw} 基坐标系；locked 时拒绝（409）
- POST /api/workbench/lock           {locked: bool}
- POST /api/cards/{slot}/image       请求体即图片字节（image/*），存为 TaskCard.image
- GET  /api/cards/{slot}/image       返回任务卡图片字节（无图 404，前端画占位卡）
- POST /api/randomize                {seed?: int} 调 world.randomize_layout
- POST /api/reset                    就地重置为默认布局（default_world），不替换世界对象

**裁判 POST 返回体统一切为面板视图载荷（SimWorld.panel_view()）**：这些端点的唯一
消费者就是本 Web 前端，属 sim 内部通道（ADR 0019 预留「内部信息走 sim 自有面板
内部通道」）；对外 GET /api/snapshot 一字不改（协议红线），保留供测试与 curl 调试。

图片上传用裸字节体而非 multipart 表单：python-multipart 不在依赖里（本 ticket
不加新依赖），裸字节对裁判场景够用，前端 fetch body=File 即可。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from simulator.entities import BlockColor, BlockState, TaskCard
from simulator.errors import SimulatorError
from simulator.layout import default_world
from simulator.renderer import SceneRenderer
from simulator.world import SimWorld

# 面板默认监听地址/端口（uvicorn 启动归 CLI ticket #408，这里先立常量供其复用）
PANEL_DEFAULT_HOST = "0.0.0.0"
PANEL_DEFAULT_PORT = 8090

# 静态资源目录（无构建纯静态前端；vendor/three.js 现场按 README 放置，gitignore 不入库）
STATIC_DIR = Path(__file__).parent / "static"

# 任务卡图片媒体类型嗅探（上传字节原样存储，GET 时按魔数回正确的 Content-Type）
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"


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


def _sniff_image_media_type(data: bytes) -> str:
    if data.startswith(_PNG_MAGIC):
        return "image/png"
    if data.startswith(_JPEG_MAGIC):
        return "image/jpeg"
    return "application/octet-stream"


def _find_card(world: SimWorld, slot: int) -> TaskCard:
    for card in world.task_cards:
        if card.slot_index == slot:
            return card
    raise HTTPException(status_code=404, detail=f"任务卡卡位不存在: {slot}")


def _reset_world_in_place(world: SimWorld) -> None:
    """就地重置为默认布局：逐字段拷贝进现有实体，不替换世界/实体对象（引用注入语义）。

    任务卡图片一并清空（回到占位贴图）；工具头复位到默认悬停位并解除吸附；
    实体位姿变更后整体镜像到引擎（ADR 0019：引擎是位姿权威）。
    """
    fresh = default_world()
    world.workbench.x = fresh.workbench.x
    world.workbench.y = fresh.workbench.y
    world.workbench.yaw = fresh.workbench.yaw
    world.workbench.locked = fresh.workbench.locked
    world.toolhead.flange = fresh.toolhead.flange
    world.toolhead.holding = None
    world.toolhead.light_on = False
    fresh_blocks = {block.color: block for block in fresh.blocks}
    for block in world.blocks:
        source = fresh_blocks[block.color]
        block.x, block.y, block.yaw, block.state = source.x, source.y, source.yaw, source.state
        block.z = 0.0
    world.tray.x = fresh.tray.x
    world.tray.y = fresh.tray.y
    world.tray.yaw = fresh.tray.yaw
    for card in world.task_cards:
        source = next(c for c in fresh.task_cards if c.slot_index == card.slot_index)
        card.x, card.y, card.yaw, card.image = source.x, source.y, source.yaw, source.image
    world.sync_entities_to_engine()


def create_panel_app(world: SimWorld, renderer: SceneRenderer) -> FastAPI:
    """创建仿真 Web 面板 FastAPI 应用。

    world / renderer 均为引用注入：面板操作直接写 world；frame 端点调
    renderer.render_jpeg(world) 按当前法兰位姿出图。
    """
    app = FastAPI(title="仿真 Web 面板", docs_url=None, redoc_url=None, openapi_url=None)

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
        """面板内部视图（SimWorld.panel_view() 原样透出）：引擎真值直喂前端。

        sim 自有面板内部通道（ADR 0019 预留），与对外 GET /api/snapshot 并行——
        方块/托盘板基系 3D 位姿（含 z 与四元数姿态）、几何尺寸表供前端纯渲染；
        对外 snapshot 字段一字不改。裁判 POST 返回体统一切为视图载荷。
        """
        return world.panel_view()

    @app.get("/api/frame.jpeg")
    async def get_frame() -> Response:
        """腕部相机实时画面（渲染器按当前法兰位姿出 JPEG）。"""
        return Response(content=renderer.render_jpeg(world), media_type="image/jpeg")

    # ---------- 裁判模式 ----------

    @app.post("/api/blocks/{color}/move")
    async def move_block(color: str, body: _MoveRequest) -> dict:
        try:
            block_color = BlockColor(color)
        except ValueError:
            raise HTTPException(status_code=404, detail=f"未知方块颜色: {color}") from None
        block = next(b for b in world.blocks if b.color is block_color)
        if block.state is BlockState.GRIPPED:
            raise HTTPException(status_code=409, detail=f"方块 {color} 被吸盘持有中，拒动")
        # 裁判拖拽：工作台局部系位姿写入引擎（实体 = 引擎刚体视图，ADR 0019）；
        # 落槽状态重判与 release 同一语义源（Tray.slot_at）
        world.set_block_pose(block, body.x, body.y, body.yaw)
        return world.panel_view()

    @app.post("/api/tray/move")
    async def move_tray(body: _MoveRequest) -> dict:
        world.tray.x, world.tray.y, world.tray.yaw = body.x, body.y, body.yaw
        world.sync_entities_to_engine()
        return world.panel_view()

    @app.post("/api/cards/{slot}/move")
    async def move_card(slot: int, body: _MoveRequest) -> dict:
        card = _find_card(world, slot)
        card.x, card.y, card.yaw = body.x, body.y, body.yaw
        return world.panel_view()

    @app.post("/api/workbench/move")
    async def move_workbench(body: _MoveRequest) -> dict:
        if world.workbench.locked:
            raise HTTPException(status_code=409, detail="工作台已锁定，先 POST /api/workbench/lock 解锁")
        world.workbench.x, world.workbench.y, world.workbench.yaw = body.x, body.y, body.yaw
        # 工作台变换变化 → 全实体（方块/托盘板）基系位姿须重镜像到引擎
        world.sync_entities_to_engine()
        return world.panel_view()

    @app.post("/api/workbench/lock")
    async def lock_workbench(body: _LockRequest) -> dict:
        world.workbench.locked = body.locked
        return world.panel_view()

    @app.post("/api/cards/{slot}/image")
    async def upload_card_image(slot: int, request: Request) -> dict:
        """上传任务卡图片：请求体即图片字节，存为 TaskCard.image（渲染器直接解码贴图）。"""
        card = _find_card(world, slot)
        data = await request.body()
        if not data:
            raise HTTPException(status_code=400, detail="请求体为空：需要图片字节")
        card.image = data
        return world.panel_view()

    @app.get("/api/cards/{slot}/image")
    async def get_card_image(slot: int) -> Response:
        """任务卡图片字节（供 three.js 贴图）；未上传过图片时 404（前端画占位卡）。"""
        card = _find_card(world, slot)
        if not isinstance(card.image, bytes) or not card.image:
            raise HTTPException(status_code=404, detail=f"任务卡 {slot} 尚无上传图片")
        return Response(content=card.image, media_type=_sniff_image_media_type(card.image))

    @app.post("/api/randomize")
    async def randomize(body: _RandomizeRequest) -> dict:
        world.randomize_layout(seed=body.seed)
        return world.panel_view()

    @app.post("/api/reset")
    async def reset() -> dict:
        _reset_world_in_place(world)
        return world.panel_view()

    # ---------- 静态前端（无构建，index.html 直挂根路径） ----------

    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="panel-static")

    return app
