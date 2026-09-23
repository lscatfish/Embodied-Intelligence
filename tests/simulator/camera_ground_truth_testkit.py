# SPDX-License-Identifier: Apache-2.0
"""仿真世界 ground truth → 全局相机模型合成 testkit（#697 期 1，联动共享夹具）。

同一功能全仓库单一实现（根 AGENTS.md「同一功能禁止重复实现」），两处消费：

- ``tests/simulator/test_e2e_assembly.py``（sim 侧装配闭环，原 ``_ground_truth_model``
  就地收敛至此）；
- ``tests/embodied_agent/e2e/test_assembly_smoke.py``（Agent↔Simulator 联动 e2e，
  经 sys.path.insert 跨目录复用，同 calibration/vision testkit 互引先例）。

合成方向与生产消费相反：生产 ``GlobalCameraModel.transform`` 做像素 → 基坐标；
本 testkit 用 ``VirtualCamera.project``（投影数学单一来源，simulator/render/camera.py）
做基坐标 → 像素，产出合法标定输入（像素 ↔ 基坐标 mm 点对）喂生产
``GlobalCameraModel.calibrate`` 原样求解（含畸变自标定的生产求解路径）——测试侧
不复刻任何生产数学。

内置 round-trip 自检（#697 设计风险 4：模型字段语义错配表现为静默坐标漂移而非
红测试）：合成后用未参与拟合的新世界点投影精确像素 → 生产 ``transform`` 反解回
世界坐标。校验位姿带 XY 平移与抬升、目标面换高度（plane_touch_z ≠ anchor_touch_z），
且相机抬升 − 平面抬升 = t ≠ 0——显式穿越 ``columns_for`` 的 −Δx·h1−Δy·h2 与
t·w 修正（h3_ref / w / anchor_touch_z 联合语义，w 置零/错配必被检出）；针孔零
畸变下误差应为数值精度级，字段语义错配（单位 mm↔m、参考位姿、锚定面高度）必炸红。
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from embodied_agent.camera.model import GlobalCameraModel, SweepTier
from robot_protocol.pose import RobotPose
from simulator.render.camera import CAMERA_HORIZONTAL_FOV_DEG, NO_DISTORTION, VirtualCamera, validate_distortion
from simulator.world.world import SimWorld

# 合成质量门槛（px）：针孔零畸变场景下生产求解应精确恢复（沿用 e2e 装配既有门槛）
_REPROJECTION_TOL_PX = 0.05
# 畸变场景门槛（px，#1880 中等畸变 e2e）：畸变自标定是 Nelder-Mead 数值优化，
# 对干净合成对的残差高于结构化 DLT 的数值精度级——门槛放宽到优化残差量级
_REPROJECTION_TOL_DISTORTED_PX = 1.0
# round-trip 自检容差（米）：结构化 DLT 数值精度 ~1e-9 级，0.5mm 容差只为容纳
# 浮点噪声与畸变自标定的数值残差；字段语义错配的漂移量级是 cm 以上，必炸红
_ROUNDTRIP_TOL_M = 5e-4
# round-trip 校验位姿相对标定基准的 XY 平移 / 抬升（米）：覆盖模型位姿修正全分支
_CHECK_DXY = (0.04, -0.03)
# 相机抬升须与 _CHECK_PLANE_LIFT 错开使 t = _CHECK_DZ − _CHECK_PLANE_LIFT ≠ 0：
# 显式穿越 columns_for 的 t·w 分支（w 置零或语义错配会被自检检出；t=0 时该分支
# 静默不参与，评审 #697 期 1 minor-2 曾证 w 置零检不出）
_CHECK_DZ = 0.06
# round-trip 校验的目标面抬升（米）：覆盖 plane_touch_z ≠ anchor_touch_z 的换平面解算
_CHECK_PLANE_LIFT = 0.03
# round-trip 校验点相对校验位姿光心的偏移（米）：避开拟合网格点，锁泛化而非插值
_CHECK_POINTS = ((-0.12, 0.06), (0.0, 0.0), (0.09, -0.10))


def synthesize_ground_truth_model(
    world: SimWorld,
    reference_pose: RobotPose,
    *,
    plane_z: float,
    anchor_touch_z: float,
    raises_m: tuple[float, ...] = (0.0, 0.05, 0.10),
    grid_offset_m: tuple[float, ...] = (-0.1, 0.0, 0.1),
    fov_deg: float | None = None,
    distortion: tuple[float, ...] | None = None,
    pixel_noise_sigma: float = 0.0,
    noise_seed: int = 0,
) -> GlobalCameraModel:
    """从仿真世界 ground truth 合成全局相机模型（生产 calibrate 原样求解）。

    流程：多档法兰高度（raises_m，首档 = 标定基准高度）下，锚定平面（基系 z =
    plane_z）上以各档光心为中心的标准网格点经 ``VirtualCamera.project`` 投影得
    像素，与基坐标 mm 真值配对组装 ``SweepTier`` 喂 ``GlobalCameraModel.calibrate``。

    语义约定（调用方负责传对，round-trip 自检兜底）：

    - ``reference_pose``：标定基准拍照位姿（朝向锁死 = 检测拍照朝向，ADR 0014）；
      各档只在基准之上抬升（多高度扫点模型只取向与高度关系）。
    - ``plane_z``：锚定平面基系高度（真值，虚拟标靶平面——渲染画面无需出现网格）。
    - ``anchor_touch_z``：锚定平面接触高度 = 杯尖触到该平面时的法兰 Z =
      ``plane_z + SUCTION_REST_LENGTH``（杯尖 = 法兰 − 弹簧静止长，默认
      mount_drop=0 无倾角口径，同 test_e2e_assembly）。
    - 网格以各档相机光心为中心（安装偏移 camera_dx 使光心 ≠ 法兰 XY）。
    - ``fov_deg``（实机 FOV 对齐）：合成投影相机的水平视场角（度）——与渲染侧
      RenderState.camera_fov_deg 同参时，合成模型的焦距与渲染视野一致（实机
      camera_model.json fx≈3458 → 47.9°）；缺省 None = sim 默认 60°（现行口径
      不变）。
    - ``distortion``（#1880）：合成投影相机带同参畸变（与渲染 GLSL 同一数学，
      对拍锁定）——渲染侧 RenderState.distortion 与本参数须一致，生产
      ``calibrate(solve_distortion=True)`` 估回系数，模型与畸变渲染自洽；
      缺省 None = 无畸变（现行口径不变）。k3 恒 0：生产自标定只解 (k1,k2,p1,p2)。
    - ``pixel_noise_sigma``（标定噪声分级，2026-09-23）：给每个投影像素加
      高斯噪声（种子 = noise_seed，逐档派生）模拟真机标定观测残差（实机
      camera_model.json 重投影残差 ≈1.29px）——世界坐标真值不动，只污染像素
      观测。sigma>0 时残差门槛放宽到 max(默认, 4σ) 且跳过零噪声 round-trip
      自检（噪声模型的精度由调用方分级实测，不在此锁）。

    副作用：直接驱动 ``world.move_flange`` 逐档投影（绕过 TCP，调用方世界对象
    法兰位姿被移动）；结束前复位到 ``reference_pose``。合成全程与渲染/检测无关，
    不产生图像文件。
    """
    camera = VirtualCamera(
        horizontal_fov_deg=fov_deg if fov_deg is not None else CAMERA_HORIZONTAL_FOV_DEG,
        distortion=validate_distortion(distortion) if distortion is not None else None,
    )
    rng = np.random.default_rng(noise_seed)
    tiers = []
    for raise_m in raises_m:
        tier_pose = replace(reference_pose, z=reference_pose.z + raise_m)
        world.move_flange(tier_pose)
        view = camera.view_from_toolhead(world.toolhead)
        cx, cy = view.center[0], view.center[1]
        pairs = tuple(
            (
                camera.project(view, (cx + dx, cy + dy, plane_z)),
                ((cx + dx) * 1000.0, (cy + dy) * 1000.0),
            )
            for dx in grid_offset_m
            for dy in grid_offset_m
        )
        if pixel_noise_sigma > 0.0:
            pairs = tuple(
                ((u + rng.normal(0.0, pixel_noise_sigma), v + rng.normal(0.0, pixel_noise_sigma)), world_mm)
                for (u, v), world_mm in pairs
            )
        tiers.append(SweepTier(flange_z=tier_pose.z, point_pairs=pairs))
    model = GlobalCameraModel.calibrate(
        tiers,
        reference_pose=reference_pose,
        anchor_touch_z=anchor_touch_z,
        focal_px=camera.fx,
        image_size=(camera.width, camera.height),
    )
    reprojection_tol = _REPROJECTION_TOL_PX if camera.distortion == NO_DISTORTION else _REPROJECTION_TOL_DISTORTED_PX
    reprojection_tol = max(reprojection_tol, 4.0 * pixel_noise_sigma)
    assert model.quality.reprojection_error_px < reprojection_tol, "合成场景生产求解残差异常"

    if pixel_noise_sigma == 0.0:
        _assert_roundtrip(world, camera, model, reference_pose, plane_z, anchor_touch_z)
    world.move_flange(reference_pose)  # 复位：调用方世界法兰回到标定基准位姿
    return model


def _assert_roundtrip(
    world: SimWorld,
    camera: VirtualCamera,
    model: GlobalCameraModel,
    reference_pose: RobotPose,
    plane_z: float,
    anchor_touch_z: float,
) -> None:
    """round-trip 自检：新世界点 → VirtualCamera 投影精确像素 → 生产模型反解。

    校验位姿相对基准带 XY 平移 + 抬升、目标面带抬升（换平面），且相机抬升 −
    平面抬升 = t ≠ 0，穿越生产 ``transform``（去畸变 + ``columns_for`` 位姿修正
    含 t·w 项 + 单应求交）后应回到原世界点——reference_pose / h3_ref / w /
    anchor_touch_z 任一字段语义错配都会在此放大。
    """
    check_pose = replace(
        reference_pose,
        x=reference_pose.x + _CHECK_DXY[0],
        y=reference_pose.y + _CHECK_DXY[1],
        z=reference_pose.z + _CHECK_DZ,
    )
    world.move_flange(check_pose)
    view = camera.view_from_toolhead(world.toolhead)
    cx, cy = view.center[0], view.center[1]
    for dx, dy in _CHECK_POINTS:
        point = (cx + dx, cy + dy, plane_z + _CHECK_PLANE_LIFT)
        u, v = camera.project(view, point)
        x_mm, y_mm = model.transform(u, v, capture_pose=check_pose, plane_touch_z=anchor_touch_z + _CHECK_PLANE_LIFT)
        assert abs(x_mm / 1000.0 - point[0]) < _ROUNDTRIP_TOL_M, f"round-trip x 漂移: {x_mm / 1000.0} vs {point[0]}"
        assert abs(y_mm / 1000.0 - point[1]) < _ROUNDTRIP_TOL_M, f"round-trip y 漂移: {y_mm / 1000.0} vs {point[1]}"
