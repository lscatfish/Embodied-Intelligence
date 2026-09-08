# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板工具头安装参数调参端点测试（issue #469）。

FastAPI TestClient 直测 create_panel_app：GET/POST /api/toolhead/mount（相机字段直写 +
吸盘 rematerialize 重建引擎场景——吸嘴尖/安装几何随新参数变化、相机参数视图回显）、
保存写回 simulator.yaml（ruamel round-trip 保留注释/格式）、重置为文件值、运动中拒调
409（真实在途运动 move_to + busy + stop 驱动，与 test_panel_layouts 同手法）、非法吸盘
倾角 422、场景写入独占窗口竞态回归（动画在途调参 + 同窗口并发运动，issue #1098，
AsyncClient 同循环并发编排）。save/reload 端点经 monkeypatch 把文件路径引到 tmp_path，
绝不触碰仓库根真实 simulator.yaml。TCP 协议零改动（既有 test_robot_server 兜底）。
"""

from __future__ import annotations

import asyncio
from functools import partial

import httpx
import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service
from sim_world_testkit import _down_pose

from robot_protocol.pose import RobotPose
from simulator.config.mount import ToolheadMount, load_toolhead_mount, save_toolhead_mount
from simulator.motion.motion_executor import MotionExecutor
from simulator.web.app import create_panel_app
from simulator.world.layout import default_world

# 采样 yaml：带注释 + 全部合法键（与仓库根 simulator.yaml 同构，save 须保留注释）
_YAML_WITH_COMMENTS = (
    "# 仿真器工具头安装参数（ADR 0018，issue #456）\n"
    "camera:\n"
    "  dx: 0.10 # 占位值，待真机实测替换\n"
    "  dy: 0.0\n"
    "  dz: 0.0\n"
    "  rx: 0.0\n"
    "  ry: 0.0\n"
    "  rz: 0.0\n"
    "suction:\n"
    "  mount_drop: 0.0\n"
    "  tilt_sx: 0.0\n"
    "  tilt_sy: 0.0\n"
    "  rest_length: 0.06\n"
)


@pytest.fixture
def rig():
    """面板 + 注入同一 MotionExecutor（time_scale 加速，测试快跑）。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=100.0)
    app = create_panel_app(world, make_capture_service(world), executor=executor)
    return world, executor, TestClient(app)


def _redirect_mount_path(monkeypatch, path):
    """把面板端点的 save/reload 文件路径引到 tmp_path（绝不写仓库根 simulator.yaml）。"""
    monkeypatch.setattr("simulator.web.app.save_toolhead_mount", partial(save_toolhead_mount, path=path))
    monkeypatch.setattr("simulator.web.app.load_toolhead_mount", partial(load_toolhead_mount, path=path))


# ---------- 回显 ----------


def test_get_mount_returns_current_params(rig) -> None:
    """GET /api/toolhead/mount 回显当前运行态十参数（camera/suction 两节，与 POST 同构）。"""
    world, _executor, client = rig
    response = client.get("/api/toolhead/mount")
    assert response.status_code == 200
    assert response.json() == {
        "camera": {
            "dx": world.toolhead.camera_dx,
            "dy": world.toolhead.camera_dy,
            "dz": world.toolhead.camera_dz,
            "rx": world.toolhead.camera_rx,
            "ry": world.toolhead.camera_ry,
            "rz": world.toolhead.camera_rz,
        },
        "suction": {
            "mount_drop": world.toolhead.spring.mount_drop,
            "tilt_sx": world.toolhead.spring.tilt_sx,
            "tilt_sy": world.toolhead.spring.tilt_sy,
            "rest_length": world.toolhead.spring.rest_length,
        },
    }


# ---------- 实时调参：相机字段直写 / 吸盘 rematerialize ----------


def test_camera_param_direct_write_no_rebuild(rig) -> None:
    """相机参数 → 字段直写（活参数，不重建引擎）：吸盘弹簧对象身份不变、视图回显新值。"""
    world, _executor, client = rig
    spring = world.toolhead.spring
    response = client.post("/api/toolhead/mount", json={"camera": {"dx": 0.12, "ry": 0.02, "rz": 1.5708}})
    assert response.status_code == 200
    assert world.toolhead.camera_dx == pytest.approx(0.12)
    assert world.toolhead.camera_ry == pytest.approx(0.02)
    assert world.toolhead.camera_rz == pytest.approx(1.5708)  # 安装转角直写全角度生效（issue #533）
    assert world.toolhead.spring is spring  # 未 rematerialize：吸盘对象身份不变
    # 视图回显（面板渲染/滑块回读共用同一运行态）
    view_toolhead = response.json()["toolhead"]
    assert view_toolhead["camera"]["dx"] == pytest.approx(0.12)
    assert view_toolhead["camera"]["ry"] == pytest.approx(0.02)
    assert view_toolhead["camera"]["rz"] == pytest.approx(1.5708)


def test_suction_param_rematerializes_and_changes_engine(rig) -> None:
    """吸盘参数 → rematerialize 重建引擎场景：吸嘴尖随安装几何位移、弹簧参数更新。

    mount_drop=0.02（法兰局部 +Z，法兰朝下工作姿态 (0,1,0,0) 下局部 +Z = 基系下方）：
    安装点与吸嘴尖整体沿基系 -Z 下探 0.02m（引擎读，与 _toolhead_dict 同口径）。
    """
    world, _executor, client = rig
    before = world.physics.get_pose("toolhead_suction")
    response = client.post("/api/toolhead/mount", json={"suction": {"mount_drop": 0.02}})
    assert response.status_code == 200
    after = world.physics.get_pose("toolhead_suction")
    assert world.toolhead.spring.mount_drop == pytest.approx(0.02)
    # 吸嘴尖 z 沿基系 -Z 下探 ~0.02m（500 步沉降余量 < 0.3mm，容差 1e-3）
    assert after.z == pytest.approx(before.z - 0.02, abs=1e-3)
    assert (after.x, after.y) == pytest.approx((before.x, before.y), abs=1e-9)
    # 视图吸盘安装几何随新参数（安装点 mount[2] = mount_drop）
    assert response.json()["toolhead"]["suction"]["mount"][2] == pytest.approx(0.02)


def test_partial_suction_update_keeps_other_params(rig) -> None:
    """部分吸盘参数：只改 rest_length，mount_drop/倾角保留当前值。"""
    world, _executor, client = rig
    client.post("/api/toolhead/mount", json={"suction": {"mount_drop": 0.01}})
    response = client.post("/api/toolhead/mount", json={"suction": {"rest_length": 0.05}})
    assert response.status_code == 200
    assert world.toolhead.spring.rest_length == pytest.approx(0.05)
    assert world.toolhead.spring.mount_drop == pytest.approx(0.01)  # 前次调参保留


def test_adjust_bad_request_400(rig) -> None:
    """请求体空（无 camera/suction 节）→ 400。"""
    _world, _executor, client = rig
    assert client.post("/api/toolhead/mount", json={}).status_code == 400


def test_adjust_invalid_suction_tilt_422(rig) -> None:
    """非法吸盘倾角（轴不再指向工作方向）由 SuctionSpring 构造校验 → 422 透出。"""
    world, _executor, client = rig
    response = client.post("/api/toolhead/mount", json={"suction": {"tilt_sx": 2.0}})
    assert response.status_code == 422
    assert "过大" in response.json()["detail"]
    # 校验失败不改变世界状态（rematerialize 内先构造校验再重建）
    assert world.toolhead.spring.tilt_sx == pytest.approx(0.0)


# ---------- 运动中拒调（MotionExecutor.busy → 409） ----------


def test_adjust_and_reload_rejected_while_motion_busy(wait_until) -> None:
    """运动中拒调：真实在途运动（move_to + busy + stop）时，调参/重置端点返 409；
    保存（只写文件不碰引擎）不受限。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=1.0)
    client = TestClient(create_panel_app(world, make_capture_service(world), executor=executor))

    async def _run() -> None:
        # 真实在途运动：VERY_SLOW 远目标（距 home ≈1.12m，自然时长 ~45s）持锁秒级，
        # 期间 busy = True，调参/重置端点 409；stop() 公开打断，move_to 回 stopped
        target = RobotPose(x=0.5, y=0.3, z=0.2, qw=0.0, qx=1.0, qy=0.0, qz=0.0)
        move_task = asyncio.create_task(executor.move_to(target, "VERY_SLOW"))
        await wait_until(lambda: executor.busy)
        try:
            assert executor.busy is True
            assert client.post("/api/toolhead/mount", json={"camera": {"dx": 0.12}}).status_code == 409
            assert client.post("/api/toolhead/mount/reload", json={}).status_code == 409
        finally:
            executor.stop()
        outcome = await asyncio.wait_for(move_task, timeout=5.0)
        assert outcome.status == "stopped"
        assert executor.busy is False
        # 运动结束后恢复可调
        assert client.post("/api/toolhead/mount", json={"camera": {"dx": 0.12}}).status_code == 200

    asyncio.run(_run())


def test_busy_defaults_false(rig) -> None:
    """busy 无在途运动时默认 False；「运动中 True → 结束后恢复 False」由
    test_adjust_and_reload_rejected_while_motion_busy 真实覆盖。"""
    _world, executor, _client = rig
    assert executor.busy is False


# ---------- 场景写入独占窗口（issue #1098） ----------


def test_adjust_mount_rebuild_exclusive_with_animation_and_motion() -> None:
    """竞态回归（issue #1098）：动画在途（stop_and_wait 真实让位 = 原 TOCTOU 窗口）
    时调吸盘参数，同窗口内并发 move_to——重建独占运动通道，运动排队到重建完成后
    才起步，全链结果正确（调参生效/动画让位/运动 completed）。

    锁语义（窗口内新运动不插值、busy 快照与获锁之间无调度点）由
    test_motion_executor 的 exclusive_window 直测锁定，本测锁定端点接线。
    """
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=100.0)
    app = create_panel_app(world, make_capture_service(world), executor=executor)
    yaw0 = world.tray.yaw
    rest0 = world.toolhead.spring.rest_length

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            # ① 动画在途（45° → 0.5s；调参端点的 stop_and_wait 将真实让位）。
            #    前置用轮询而非固定 sleep：CI 慢机上 POST 处理与动画首步等待
            #    （step_wall≈33ms）合计可能超过 0.1s，固定 sleep 会把「请求尚未
            #    生效」误判为「动画未推进」；轮询到 yaw 真实推进才继续，此刻
            #    动画必然在途（45° 总时长 0.5s 远未走完）
            rotate_task = asyncio.create_task(
                ac.post("/api/panel/rotate_yaw", json={"target": "tray", "delta_deg": 45})
            )
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 2.0
            while world.tray.yaw <= yaw0:
                assert loop.time() < deadline, "前置：rotate_yaw 动画 2s 内未起步（请求未生效）"
                await asyncio.sleep(0.01)
            # ② 调参（busy=False 通过快照检查 → 进独占窗口 → 挂起等动画让位）
            adjust_task = asyncio.create_task(
                ac.post("/api/toolhead/mount", json={"suction": {"rest_length": rest0 + 0.01}})
            )
            await asyncio.sleep(0.01)  # 让 adjust 走到窗口内的动画让位点
            # ③ 同窗口内并发运动（TCP/面板共用同一 executor 通道）
            move_task = asyncio.create_task(executor.move_to(_down_pose(-0.6, 0.1, 0.3), "FAST"))
            response = await asyncio.wait_for(adjust_task, timeout=5.0)
            assert response.status_code == 200
            assert world.toolhead.spring.rest_length == pytest.approx(rest0 + 0.01)
            rotate_response = await asyncio.wait_for(rotate_task, timeout=5.0)
            assert rotate_response.json()["interrupted"] is True, "动画应被让位打断"
            outcome = await asyncio.wait_for(move_task, timeout=5.0)
            assert outcome.status == "completed", "重建完成后从新场景起步，正常走完"

    asyncio.run(_run())


# ---------- 保存写回 / 重置为文件值 ----------


def test_save_writes_current_runtime_to_yaml_preserving_comments(tmp_path, monkeypatch, rig) -> None:
    """保存写回：把当前运行态参数写入 simulator.yaml，注释/格式保留（ruamel round-trip）。"""
    world, _executor, client = rig
    path = tmp_path / "simulator.yaml"
    path.write_text(_YAML_WITH_COMMENTS, encoding="utf-8")
    _redirect_mount_path(monkeypatch, path)

    # 先调参（运行态改值），再显式保存
    client.post("/api/toolhead/mount", json={"camera": {"dx": 0.12}, "suction": {"rest_length": 0.05}})
    response = client.post("/api/toolhead/mount/save", json={})
    assert response.status_code == 200

    text = path.read_text(encoding="utf-8")
    assert "# 仿真器工具头安装参数" in text  # 注释保留
    assert "占位值" in text  # 行内注释保留
    assert "dx: 0.12" in text
    assert "rest_length: 0.05" in text
    # 落盘值可被 load 侧读回（与运行态一致）
    assert load_toolhead_mount(path).camera_dx == pytest.approx(0.12)
    assert load_toolhead_mount(path).suction_rest_length == pytest.approx(0.05)


def test_save_creates_missing_file(tmp_path, monkeypatch, rig) -> None:
    """文件不存在时保存新建 camera/suction 两节（collision 取默认），load 侧可读回。"""
    _world, _executor, client = rig
    path = tmp_path / "simulator.yaml"
    _redirect_mount_path(monkeypatch, path)

    response = client.post("/api/toolhead/mount/save", json={})
    assert response.status_code == 200
    assert path.is_file()
    saved = load_toolhead_mount(path)
    assert saved == ToolheadMount()  # 默认参数原样落盘


def test_save_preserves_unknown_sections(tmp_path, monkeypatch, rig) -> None:
    """保存保留未知节（collision 等非调参节）——ruamel round-trip 只写 camera/suction。"""
    _world, _executor, client = rig
    path = tmp_path / "simulator.yaml"
    path.write_text(
        _YAML_WITH_COMMENTS + "collision:\n  max_penetration: 0.005\n  max_contact_force: 50.0\n",
        encoding="utf-8",
    )
    _redirect_mount_path(monkeypatch, path)

    client.post("/api/toolhead/mount", json={"camera": {"dx": 0.15}})
    client.post("/api/toolhead/mount/save", json={})
    text = path.read_text(encoding="utf-8")
    assert "max_penetration: 0.005" in text
    assert "max_contact_force: 50.0" in text


def test_reload_resets_runtime_from_file(tmp_path, monkeypatch, rig) -> None:
    """重置为文件值：从 simulator.yaml 重读重置运行态（吸盘走 rematerialize）。"""
    world, _executor, client = rig
    path = tmp_path / "simulator.yaml"
    path.write_text(
        "camera:\n  dx: 0.13\n  ry: -0.01\n  rz: 3.1416\nsuction:\n  rest_length: 0.055\n", encoding="utf-8"
    )
    _redirect_mount_path(monkeypatch, path)

    # 先调参改掉运行态
    client.post("/api/toolhead/mount", json={"suction": {"rest_length": 0.05}, "camera": {"dx": 0.1, "rz": 0.0}})
    assert world.toolhead.spring.rest_length == pytest.approx(0.05)

    response = client.post("/api/toolhead/mount/reload", json={})
    assert response.status_code == 200
    assert world.toolhead.spring.rest_length == pytest.approx(0.055)
    assert world.toolhead.camera_dx == pytest.approx(0.13)
    assert world.toolhead.camera_ry == pytest.approx(-0.01)
    assert world.toolhead.camera_rz == pytest.approx(3.1416)


def test_reload_missing_file_resets_to_defaults(tmp_path, monkeypatch, rig) -> None:
    """文件缺失时 reload 回落内置默认（与 load_toolhead_mount 语义一致）。"""
    world, _executor, client = rig
    path = tmp_path / "simulator.yaml"  # 不存在
    _redirect_mount_path(monkeypatch, path)

    client.post("/api/toolhead/mount", json={"suction": {"rest_length": 0.05}})
    response = client.post("/api/toolhead/mount/reload", json={})
    assert response.status_code == 200
    assert world.toolhead.spring.rest_length == pytest.approx(0.06)  # 内置默认


# ---------- 调参端点无需执行器（无运动通道时可用） ----------


def test_mount_endpoints_work_without_executor() -> None:
    """未注入 MotionExecutor 时调参端点照常可用（busy 检查跳过：无运动通道）。"""
    world = default_world(seed=42)
    client = TestClient(create_panel_app(world, make_capture_service(world)))
    assert client.post("/api/toolhead/mount", json={"camera": {"dx": 0.11}}).status_code == 200
    assert world.toolhead.camera_dx == pytest.approx(0.11)


# ---------- 事件循环红线（#1105：save/reload 磁盘 I/O 必须 to_thread 下放） ----------


def _off_loop_guard() -> None:
    """to_thread 工作线程无 running loop；在事件循环线程执行即失败（#1105 红线）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise AssertionError("磁盘 I/O 不得在事件循环线程执行")


def test_save_reload_offload_disk_io_to_thread(rig, monkeypatch, tmp_path) -> None:
    """save/reload：写回/重读 simulator.yaml 在 to_thread 工作线程执行（#1105 红线，
    对齐 test_panel_optix_profile 的事件循环红线手法）。"""
    _world, _executor, client = rig
    path = tmp_path / "simulator.yaml"
    path.write_text(_YAML_WITH_COMMENTS, encoding="utf-8")
    real_save = partial(save_toolhead_mount, path=path)
    real_load = partial(load_toolhead_mount, path=path)

    def _guarded_save(mount: ToolheadMount) -> None:
        _off_loop_guard()
        real_save(mount)

    def _guarded_load() -> ToolheadMount:
        _off_loop_guard()
        return real_load()

    monkeypatch.setattr("simulator.web.app.save_toolhead_mount", _guarded_save)
    monkeypatch.setattr("simulator.web.app.load_toolhead_mount", _guarded_load)
    assert client.post("/api/toolhead/mount/save", json={}).status_code == 200
    assert client.post("/api/toolhead/mount/reload", json={}).status_code == 200
