# SPDX-License-Identifier: Apache-2.0
"""生成仿真专用 runtime 快照：实机 runtime_config 整体 z 平移 −TABLE_LIFT。

为什么：仿真台面钉在 z=0（引擎 ground plane），实机桌面在机器人系 z≈+66.5mm
（09-27 上午推导：锚触 0.142486 − 弹簧静止长 0.06 − 块高 0.016 = 0.066486）。
直接用实机 runtime 会：观察位悬高 +66.5mm（视高差 17%）、触摸链悬空、
相机模型平面基准错位。整体平移后相对几何逐位不变——点位高度、平面存档、
模型单应族的相对距离参数全部自洽（模型数学只吃「位姿 z − 平面触高」差）。

用法：`uv run python tools/make_sim_runtime.py`（重跑覆盖）。
跑 agent 连仿真时：`EMBODIED_RUNTIME_CONFIG=data/sim_runtime_0927 uv run embodied-agent`。
实机 runtime_config 零改动；几何指纹随平移变化 → 补偿经验按既有行为作废重建。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

SRC = Path("runtime_config")
DST = Path("data/sim_runtime_0927")
# 实机桌面在机器人系的高度（米）：锚点块顶触高 − 静止长 − 块高（9/27 上午实测链）
TABLE_LIFT = 0.142486 - 0.06 - 0.016

POSE_KEYS = ("bd", "home", "safe_position", "scene_obs", "source_area_obs", "source_sub_1", "spare_1", "spare_2", "spare_3", "spare_4", "target_area_obs", "target_sub_1", "task_card_obs")


def shift_waypoints(data: dict) -> dict:
    for name in POSE_KEYS:
        if name in data:
            data[name]["z"] = round(data[name]["z"] - TABLE_LIFT, 6)
    return data


def shift_camera_model(src_file: Path, dst_file: Path) -> None:
    """经 CameraModelStore.publish 重发布（内容指纹/身份指纹单一来源，勿手搓 sha）。"""
    from dataclasses import replace

    from embodied_agent.camera.model import GlobalCameraModel
    from embodied_agent.camera.store import CameraModelStore
    from robot_protocol.pose import RobotPose

    stored = CameraModelStore(str(src_file)).load()
    assert stored is not None, f"源模型缺失: {src_file}"
    model = stored.model
    shifted = replace(
        model,
        anchor_touch_z=round(model.anchor_touch_z - TABLE_LIFT, 6),
        reference_pose=replace(model.reference_pose, z=round(model.reference_pose.z - TABLE_LIFT, 6)),
    )
    pa = stored.plane_archives
    if pa is not None:
        pa = replace(
            pa,
            slot_floor_touch_z=round(pa.slot_floor_touch_z - TABLE_LIFT, 6),
            table_touch_z=round(pa.table_touch_z - TABLE_LIFT, 6),
        )
    CameraModelStore(str(dst_file)).publish(shifted, plane_archives=pa, calibrated_at=stored.calibrated_at)


def main() -> None:
    if DST.exists():
        shutil.rmtree(DST)
    shutil.copytree(SRC, DST)
    wp = DST / "waypoints.json"
    wp.write_text(json.dumps(shift_waypoints(json.loads(wp.read_text(encoding="utf-8"))), ensure_ascii=False, indent=2), encoding="utf-8")
    cm = DST / "calibration" / "camera_model.json"
    shift_camera_model(SRC / "calibration" / "camera_model.json", cm)
    print(f"生成 {DST}（TABLE_LIFT={TABLE_LIFT*1000:.3f}mm）：waypoints/camera_model z 已平移，其余原样")


if __name__ == "__main__":
    main()
