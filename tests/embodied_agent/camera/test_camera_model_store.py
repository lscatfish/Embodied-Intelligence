# SPDX-License-Identifier: Apache-2.0
"""CameraModelStore 持久化单测（issue #590 Slice B）：指纹/写入即通知/平面存档。"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

# 跨目录导入测试工具（tests/vision 共享，同 tools 测试纪律；issue #717 随模块随迁）
# ——文件内 build_backend 等函数经 sys.path 引 camera_model_testkit
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from embodied_agent.camera.model import CameraModelQuality, GlobalCameraModel, IntrinsicsDiagnostics
from embodied_agent.camera.store import (
    CAMERA_MODEL_CONFIG_ITEM,
    CameraModelChange,
    CameraModelStore,
    ChangeKind,
    PlaneArchives,
    StoredCameraModel,
    effective_camera_model,
)
from embodied_agent.runtime_config import RuntimeConfigError
from robot_protocol.pose import RobotPose


def _make_model() -> GlobalCameraModel:
    return GlobalCameraModel(
        focal_px=1108.5,
        principal_u=640.0,
        principal_v=480.0,
        distortion=(-0.18, 0.06, 0.0008, -0.0006),
        h1=(1.0, 0.0, 0.0001),
        h2=(0.0, 1.0, 0.0002),
        h3_ref=(10.0, 20.0, 1.0),
        w=(0.5, 0.0, 0.0),
        reference_pose=RobotPose(0.3, -0.25, 0.6, 1.0, 0.0, 0.0, 0.0),
        anchor_touch_z=0.36,
        quality=CameraModelQuality(0.1, 0.2, 27, 3),
    )


def _publish(store: CameraModelStore) -> StoredCameraModel:
    return store.publish(
        _make_model(),
        plane_archives=PlaneArchives(slot_floor_touch_z=0.3299, table_touch_z=0.1204),
    )


def _stamp_legacy_fingerprint(payload: dict, content: dict) -> dict:
    """按 #658（含 cup_eccentricity_xy 键）/ #735（无键）legacy 存档公式为 payload
    补齐 content_sha256 与 fingerprint——与生产 store._content_sha256/_fingerprint
    同构（含键性由 content 是否带 cup_eccentricity_xy 决定）。

    刻意不 import 生产函数：本 helper 锁的是「旧文件读兼容公式」这一历史事实，
    跟随生产当前实现会使 legacy 加载测试退化为循环验证；生产若改序列化参数
    （separators/sort_keys/allow_nan）或哈希结构，须评估旧文件兼容性并同步本单点。
    本文件全部 legacy 存档构造共用此处，不再各自内联公式。
    """
    content_sha256 = hashlib.sha256(
        json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    payload["content_sha256"] = content_sha256
    payload["fingerprint"] = hashlib.sha256(
        json.dumps(
            {"revision_id": payload["revision_id"], "content_sha256": content_sha256},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return payload


def test_publish_load_roundtrip(tmp_path) -> None:
    store = CameraModelStore(tmp_path / "camera_model.json")
    stored = _publish(store)
    loaded = store.load()
    assert loaded is not None
    assert loaded.fingerprint == stored.fingerprint
    assert loaded.revision_id == stored.revision_id
    assert loaded.model.to_dict() == stored.model.to_dict()
    assert loaded.plane_archives == PlaneArchives(slot_floor_touch_z=0.3299, table_touch_z=0.1204)


def test_republish_yields_new_fingerprint(tmp_path) -> None:
    store = CameraModelStore(tmp_path / "camera_model.json")
    first = _publish(store)
    second = _publish(store)
    assert second.revision_id != first.revision_id
    assert second.fingerprint != first.fingerprint


def test_tampered_file_rejected(tmp_path) -> None:
    path = tmp_path / "camera_model.json"
    store = CameraModelStore(path)
    _publish(store)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["model"]["focal_px"] = 999.0
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert store.load() is None


def test_missing_file_returns_none(tmp_path) -> None:
    assert CameraModelStore(tmp_path / "none.json").load() is None


def test_subscribers_notified(tmp_path) -> None:
    store = CameraModelStore(tmp_path / "camera_model.json")
    events: list[CameraModelChange] = []
    store.add_subscriber(events.append)
    _publish(store)
    store.discard()
    assert [event.kind for event in events] == [ChangeKind.RELOAD, ChangeKind.REMOVE]
    store.remove_subscriber(events.append)
    _publish(store)
    assert len(events) == 2


def test_discard_semantics(tmp_path) -> None:
    store = CameraModelStore(tmp_path / "camera_model.json")
    assert store.discard() is False
    _publish(store)
    assert store.discard() is True
    assert store.load() is None


def test_reference_pose_quaternion_normalized_on_publish(tmp_path) -> None:
    model = GlobalCameraModel(
        focal_px=1108.5,
        principal_u=640.0,
        principal_v=480.0,
        distortion=(0.0, 0.0, 0.0, 0.0),
        h1=(1.0, 0.0, 0.0),
        h2=(0.0, 1.0, 0.0),
        h3_ref=(0.0, 0.0, 1.0),
        w=(0.0, 0.0, 0.0),
        reference_pose=RobotPose(0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0),  # qw<0 的负归一形态
        anchor_touch_z=0.36,
        quality=CameraModelQuality(0.0, 0.0, 9, 3),
    )
    store = CameraModelStore(tmp_path / "camera_model.json")
    store.publish(model, plane_archives=PlaneArchives(slot_floor_touch_z=0.3, table_touch_z=0.1))
    loaded = store.load()
    assert loaded is not None
    assert loaded.model.reference_pose.qw == 1.0


# ─── issue #649：平面存档缺省 + update_plane_archives ───


def test_publish_without_archives_roundtrip(tmp_path) -> None:
    """模块 1 发布相机模型、平面存档缺省：落盘 plane_archives=null，load 返回 None。"""
    path = tmp_path / "camera_model.json"
    store = CameraModelStore(path)
    stored = store.publish(_make_model(), plane_archives=None)
    assert stored.plane_archives is None
    loaded = store.load()
    assert loaded is not None
    assert loaded.plane_archives is None
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["plane_archives"] is None


def test_update_plane_archives_changes_fingerprint_and_notifies(tmp_path) -> None:
    """update_plane_archives：模型不变、新 revision/指纹、平面存档重写，订阅者通知一次。"""
    store = CameraModelStore(tmp_path / "camera_model.json")
    events: list[CameraModelChange] = []
    store.add_subscriber(events.append)
    before = store.publish(_make_model(), plane_archives=None)
    updated = store.update_plane_archives(PlaneArchives(slot_floor_touch_z=0.3299, table_touch_z=0.1204))
    assert updated.revision_id != before.revision_id
    assert updated.fingerprint != before.fingerprint
    assert updated.model.to_dict() == before.model.to_dict()  # 模型本身不变
    assert [e.kind for e in events] == [ChangeKind.RELOAD, ChangeKind.RELOAD]  # 发布 + 更新各通知一次
    loaded = store.load()
    assert loaded is not None
    assert loaded.fingerprint == updated.fingerprint
    assert loaded.plane_archives == PlaneArchives(slot_floor_touch_z=0.3299, table_touch_z=0.1204)


def test_update_plane_archives_requires_model(tmp_path) -> None:
    """相机模型未发布时 update_plane_archives 抛 ValueError（平面标定前置缺失）。"""
    store = CameraModelStore(tmp_path / "camera_model.json")
    with pytest.raises(ValueError, match="相机模型未发布"):
        store.update_plane_archives(PlaneArchives(slot_floor_touch_z=0.33, table_touch_z=0.12))


def test_legacy_file_with_eccentricity_key_loads(tmp_path) -> None:
    """v1 旧文件（含 cup_eccentricity_xy 键，issue #658）读兼容：按含键 sha 公式
    校验通过，偏心值被忽略（不迁移到工具标定 store，一次性重测），模型其余字段完好。"""
    model = _make_model()
    payload = {
        "schema_version": 1,
        "model": model.to_dict(),
        "plane_archives": None,
        "calibrated_at": "2026-01-01T00:00:00",
        "revision_id": "legacy-ecc",
        "cup_eccentricity_xy": [0.004, 0.0],
    }
    # 含键公式：sha 内容 = 模型 + 存档 + 偏心键（值被忽略，仅参与校验）
    _stamp_legacy_fingerprint(
        payload,
        {
            "model": payload["model"],
            "plane_archives": payload["plane_archives"],
            "cup_eccentricity_xy": [float(0.004), float(0.0)],
        },
    )
    path = tmp_path / "camera_model.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    loaded = CameraModelStore(path).load()
    assert loaded is not None
    assert loaded.model.to_dict() == model.to_dict()
    assert loaded.plane_archives is None
    assert loaded.revision_id == "legacy-ecc"


def test_legacy_file_without_eccentricity_key_loads(tmp_path) -> None:
    """无键新文件（issue #735 起 publish 停写偏心键）读兼容：按无键 sha 公式校验通过。"""
    model = _make_model()
    payload = {
        "schema_version": 1,
        "model": model.to_dict(),
        "plane_archives": None,
        "calibrated_at": "2026-01-01T00:00:00",
        "revision_id": "no-ecc",
    }
    _stamp_legacy_fingerprint(payload, {"model": payload["model"], "plane_archives": payload["plane_archives"]})
    path = tmp_path / "camera_model.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    loaded = CameraModelStore(path).load()
    assert loaded is not None
    assert loaded.model.to_dict() == model.to_dict()
    assert loaded.plane_archives is None
    assert loaded.revision_id == "no-ecc"


def test_backend_block_height_reader(tmp_path) -> None:
    """块高运行期读取点（issue #660）：全触摸链差分 = anchor 块顶触摸 − 台面触摸
    （锚定台面口径 2026-09-25）；未标定/存档缺省返回 None。"""
    from camera_model_testkit import ANCHOR_TOUCH, build_backend

    _store, backend, archives = build_backend(tmp_path)
    assert backend.block_height_m() == pytest.approx(ANCHOR_TOUCH - archives.table_touch_z, abs=1e-12)
    # 存档缺省（模块 1 已发布、模块 2 未标定）→ None
    bare_store = CameraModelStore(tmp_path / "bare.json")
    bare_store.publish(_make_model(), plane_archives=None)
    from embodied_agent.vision.opencv.backend import OpenCVDetectBackend

    bare_backend = OpenCVDetectBackend.load_all(bare_store)
    assert bare_backend.block_height_m() is None


# ─── 运行时畸变开关（issue #670 期 1）：effective_camera_model 单一实现 ───


def test_effective_camera_model_none_passthrough(tmp_path) -> None:
    """未标定（None）两开关取值都原样返回 None。"""
    assert effective_camera_model(None, distortion_apply=True) is None
    assert effective_camera_model(None, distortion_apply=False) is None


def test_effective_camera_model_apply_true_returns_same_object(tmp_path) -> None:
    """apply=True：原样返回（不包装指纹——零迁移冲击，历史经验不失效）。"""
    store = CameraModelStore(tmp_path / "camera_model.json")
    stored = _publish(store)
    effective = effective_camera_model(stored, distortion_apply=True)
    assert effective is stored
    assert effective.fingerprint == stored.fingerprint


def test_effective_camera_model_apply_false_zeroes_distortion(tmp_path) -> None:
    """apply=False：replace 副本畸变置零 + 等效指纹；结构/存档/内容 sha 不动。"""
    store = CameraModelStore(tmp_path / "camera_model.json")
    stored = _publish(store)
    effective = effective_camera_model(stored, distortion_apply=False)
    assert effective is not stored
    assert effective.model.distortion == (0.0, 0.0, 0.0, 0.0)
    assert effective.model.to_dict()["h1"] == stored.model.to_dict()["h1"]  # 结构列不变
    assert effective.content_sha256 == stored.content_sha256  # 校验盘文件原文，与等效视图无关
    assert effective.revision_id == stored.revision_id
    assert effective.plane_archives == stored.plane_archives
    assert effective.fingerprint != stored.fingerprint  # 等效指纹翻转 → 失效链触发
    # 原对象不被修改；盘文件不动（load 再读仍是原畸变）
    assert stored.model.distortion != (0.0, 0.0, 0.0, 0.0)
    assert store.load().model.distortion == stored.model.distortion


def test_effective_camera_model_fingerprint_stable_and_distinct(tmp_path) -> None:
    """等效指纹稳定性（同 base 同开关 → 同指纹）与差异性（不同 base / 不同开关）。"""
    store = CameraModelStore(tmp_path / "camera_model.json")
    stored = _publish(store)
    first = effective_camera_model(stored, distortion_apply=False)
    second = effective_camera_model(stored, distortion_apply=False)
    assert first.fingerprint == second.fingerprint
    # 重发布产生新 base 指纹 → 等效指纹随之不同
    republished = _publish(store)
    assert republished.fingerprint != stored.fingerprint
    other = effective_camera_model(republished, distortion_apply=False)
    assert other.fingerprint != first.fingerprint
    # apply=True 与 apply=False 指纹不同
    assert first.fingerprint != stored.fingerprint


def test_backend_distortion_apply_false_zeroes_internal_model(tmp_path) -> None:
    """backend distortion_apply=False：构造/load_all 捕获开关 → 内部模型零畸变 +
    等效指纹（与应用档不同）。"""
    from camera_model_testkit import build_backend

    from embodied_agent.vision.opencv.backend import OpenCVDetectBackend

    store, backend, _archives = build_backend(tmp_path)  # 缺省 apply=True
    assert tuple(backend.stored_model().model.distortion) != (0.0, 0.0, 0.0, 0.0)
    off = OpenCVDetectBackend.load_all(store, distortion_apply=False)
    assert off.stored_model().model.distortion == (0.0, 0.0, 0.0, 0.0)
    assert off.fingerprint() != backend.fingerprint()
    assert off.fingerprint() == effective_camera_model(store.load(), distortion_apply=False).fingerprint


def test_resolve_fingerprints_distortion_apply_false_changes_camera_fingerprint(tmp_path) -> None:
    """placement 指纹解析：distortion_apply=False → camera_model 取等效指纹 ≠ 存档指纹
    （经验失效链诚实清零语义，#670 期 1）。"""
    from camera_model_testkit import build_backend

    from embodied_agent.calibration.placement.correction import resolve_calibration_fingerprints

    store, _backend, _archives = build_backend(tmp_path)
    on = resolve_calibration_fingerprints(store, distortion_apply=True)
    assert on["camera_model"] == store.load().fingerprint
    off = resolve_calibration_fingerprints(store, distortion_apply=False)
    assert off["camera_model"] != on["camera_model"]
    assert off["camera_model"] == effective_camera_model(store.load(), distortion_apply=False).fingerprint


# ─── issue #1039：畸形存档的 load() 契约一致性（损坏 → None，不裸抛） ───


def _no_ecc_payload() -> dict:
    """无键（issue #735 后 publish 形态）且 sha/fingerprint 正确的基准 payload。"""
    model = _make_model()
    payload = {
        "schema_version": 1,
        "model": model.to_dict(),
        "plane_archives": None,
        "calibrated_at": "2026-01-01T00:00:00",
        "revision_id": "base",
    }
    _stamp_legacy_fingerprint(payload, {"model": payload["model"], "plane_archives": payload["plane_archives"]})
    return payload


def _legacy_payload_with_ecc(ecc: list) -> dict:
    """含 cup_eccentricity_xy 键的旧文件形态（#658/#735 读兼容）；长度 ≥2 时按
    含键 sha 公式补齐可校验的指纹（ecc 长度 0/1 时写入方 sha 公式本身无法求值，
    畸形路径在 sha 校验前即应被拒，指纹取占位值即可）。"""
    payload = _no_ecc_payload()
    payload["revision_id"] = "ecc-malformed"
    payload["cup_eccentricity_xy"] = ecc
    if len(ecc) >= 2:
        _stamp_legacy_fingerprint(
            payload,
            {
                "model": payload["model"],
                "plane_archives": payload["plane_archives"],
                "cup_eccentricity_xy": [float(ecc[0]), float(ecc[1])],
            },
        )
    return payload


@pytest.mark.parametrize("ecc", [[], [0.004]])
def test_malformed_ecc_too_short_load_returns_none(tmp_path, ecc) -> None:
    """issue #1039：cup_eccentricity_xy 短数组（列表越界形态，[] 或 [x]）→ load()
    返回 None 而非裸抛 IndexError（#658 引入索引解析时漏扩 except 元组的疏漏归队）；
    validate 链把损坏转成可读 RuntimeConfigError（而非裸 IndexError 穿透）。"""
    path = tmp_path / "camera_model.json"
    path.write_text(json.dumps(_legacy_payload_with_ecc(ecc), ensure_ascii=False), encoding="utf-8")
    assert CameraModelStore(path).load() is None
    with pytest.raises(RuntimeConfigError, match="全局相机模型文件无效"):
        CAMERA_MODEL_CONFIG_ITEM.validate(path)


def test_malformed_ecc_length_three_still_loads(tmp_path) -> None:
    """issue #1039：ecc 长度 ≥3 的宽容解析现状锁定（取前两元素，值被忽略，不强制收紧）。"""
    path = tmp_path / "camera_model.json"
    path.write_text(json.dumps(_legacy_payload_with_ecc([0.004, 0.0, 0.001]), ensure_ascii=False), encoding="utf-8")
    loaded = CameraModelStore(path).load()
    assert loaded is not None
    assert loaded.model.to_dict() == _make_model().to_dict()


def test_top_level_non_dict_load_returns_none(tmp_path) -> None:
    """issue #1039：JSON 顶层非 dict（如数组）→ load() 返回 None（数据契约校验，
    非异常兜底），不裸抛 AttributeError（#590 起同族逃逸，复查补修）。"""
    path = tmp_path / "camera_model.json"
    path.write_text(json.dumps([1, 2, 3], ensure_ascii=False), encoding="utf-8")
    assert CameraModelStore(path).load() is None


def test_single_sided_null_plane_archives_rejected(tmp_path) -> None:
    """issue #1039 声称 2 修正：单边 null 平面存档无法由写路径产生（publish 写时
    float(None) 即抛 TypeError，两字段同存同空），盘上出现必然来自外部改动 →
    load() 返回 None、validate 报「文件无效」——不是静默判未标定（有效模型未丢失），
    行为正确，仅锁回归。"""
    payload = _no_ecc_payload()
    payload["plane_archives"] = {"slot_floor_touch_z": 0.33, "table_touch_z": None}
    path = tmp_path / "camera_model.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    assert CameraModelStore(path).load() is None
    with pytest.raises(RuntimeConfigError, match="全局相机模型文件无效"):
        CAMERA_MODEL_CONFIG_ITEM.validate(path)


# ─── 有效焦距估计诊断存档（issue #1811）───


def _make_diagnostics() -> IntrinsicsDiagnostics:
    return IntrinsicsDiagnostics(
        status="estimated",
        normalization_focal_px=2660.4,
        estimated_focal_px=2655.1,
        fx_px=2655.6,
        fy_px=2654.6,
        principal_u_px=1536.2,
        principal_v_px=1023.8,
        skew_px=0.4,
        condition=1685.9,
        tier_span_m=0.10,
        point_count=27,
        subset_focal_spread=0.008,
        heldout_rms_px=0.35,
    )


def test_publish_with_intrinsics_estimate_roundtrip(tmp_path) -> None:
    """带诊断发布：盘上落 intrinsics_estimate 键，load 往返一致，内容 sha 覆盖诊断
    （篡改诊断字段 → 指纹不符拒载——诊断与模型同一失效链）。"""
    path = tmp_path / "camera_model.json"
    store = CameraModelStore(path)
    stored = store.publish(_make_model(), plane_archives=None, intrinsics_estimate=_make_diagnostics())
    assert stored.intrinsics_estimate == _make_diagnostics()
    loaded = store.load()
    assert loaded is not None
    assert loaded.intrinsics_estimate is not None
    assert loaded.intrinsics_estimate.to_dict() == _make_diagnostics().to_dict()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["intrinsics_estimate"]["status"] == "estimated"
    # 篡改诊断 → 指纹失配拒载
    data["intrinsics_estimate"]["estimated_focal_px"] = 9999.0
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert CameraModelStore(path).load() is None


def test_publish_without_intrinsics_estimate_keeps_legacy_schema(tmp_path) -> None:
    """不带诊断发布（测试合成/历史路径）：盘上不落 intrinsics_estimate 键——键出现
    语义即格式；内容 sha 与旧公式一致（旧 golden 可校验），load 诊断为 None。"""
    path = tmp_path / "camera_model.json"
    store = CameraModelStore(path)
    stored = store.publish(_make_model(), plane_archives=None)
    assert stored.intrinsics_estimate is None
    data = json.loads(path.read_text(encoding="utf-8"))
    assert "intrinsics_estimate" not in data
    loaded = store.load()
    assert loaded is not None
    assert loaded.intrinsics_estimate is None
    assert loaded.fingerprint == stored.fingerprint


def test_legacy_file_without_estimate_key_keeps_none(tmp_path) -> None:
    """旧存档（无 intrinsics_estimate 键）读兼容：正常加载、诊断为 None（历史事实，
    对外展示层推断为 not_estimated），旧 golden 哈希公式不受影响。"""
    legacy = _no_ecc_payload()
    assert "intrinsics_estimate" not in legacy
    path = tmp_path / "camera_model.json"
    path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    loaded = CameraModelStore(path).load()
    assert loaded is not None
    assert loaded.intrinsics_estimate is None


def test_update_plane_archives_preserves_intrinsics_estimate(tmp_path) -> None:
    """平面存档重写：模型与诊断原样透传（update_plane_archives 不因平面更新丢
    诊断），指纹随平面变化、诊断内容仍参与新指纹校验。"""
    store = CameraModelStore(tmp_path / "camera_model.json")
    store.publish(
        _make_model(),
        plane_archives=None,
        intrinsics_estimate=_make_diagnostics(),
    )
    updated = store.update_plane_archives(PlaneArchives(slot_floor_touch_z=0.3299, table_touch_z=0.1204))
    assert updated.intrinsics_estimate is not None
    assert updated.intrinsics_estimate.to_dict() == _make_diagnostics().to_dict()
    loaded = store.load()
    assert loaded is not None
    assert loaded.intrinsics_estimate is not None
    assert loaded.intrinsics_estimate.status == "estimated"


# ─── 世界偏移通道（issue #1863）：进内容指纹 + 旧 JSON 缺省兼容读 ───


def test_world_offset_changes_fingerprint(tmp_path) -> None:
    """非零 world_offset_mm 参与内容指纹：改偏移 = 新指纹（依赖模型的补偿经验
    按失效链自动作废——§3 安全网语义）；零偏移发布与旧公式逐字节兼容。"""
    from dataclasses import replace

    base_store = CameraModelStore(tmp_path / "base.json")
    base = base_store.publish(_make_model(), plane_archives=None)  # 缺省 (0,0)
    assert "world_offset_mm" not in base.model.to_dict()  # 零偏移不落键（旧公式兼容）
    assert base_store.load() is not None

    offset_store = CameraModelStore(tmp_path / "offset.json")
    offset_model = replace(_make_model(), world_offset_mm=(-3.06, 0.69))
    offset = offset_store.publish(offset_model, plane_archives=None)
    assert offset.fingerprint != base.fingerprint  # 偏移进指纹 → 失效链触发
    loaded = offset_store.load()
    assert loaded is not None
    assert loaded.fingerprint == offset.fingerprint
    assert loaded.model.world_offset_mm == (-3.06, 0.69)
    # 同偏移重发布指纹仍随 revision 变化（非偏移字段主导的既有语义不受影响）
    again = offset_store.publish(offset_model, plane_archives=None)
    assert again.fingerprint != offset.fingerprint


def test_legacy_file_without_world_offset_key_reads_zero(tmp_path) -> None:
    """旧 JSON（model 无 world_offset_mm 键）读兼容：读 (0,0) 且指纹校验通过——
    to_dict 零偏移不落键使旧文件字节级往返（现场存量模型升级后不受影响）。"""
    payload = _no_ecc_payload()
    assert "world_offset_mm" not in payload["model"]  # _make_model 缺省 (0,0) → 本就不落键
    path = tmp_path / "camera_model.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    loaded = CameraModelStore(path).load()
    assert loaded is not None
    assert loaded.model.world_offset_mm == (0.0, 0.0)
    assert loaded.model.to_dict() == _make_model().to_dict()


def test_reproj_over_threshold_still_calibrated_but_loadable(tmp_path) -> None:
    """有全局相机模型即已标定（比赛现场能用先顶着）；高重投影误差仅警示不阻断发布加载。"""
    model = GlobalCameraModel(
        focal_px=1108.5,
        principal_u=640.0,
        principal_v=480.0,
        distortion=(0.0, 0.0, 0.0, 0.0),
        h1=(1.0, 0.0, 0.0),
        h2=(0.0, 1.0, 0.0),
        h3_ref=(0.0, 0.0, 1.0),
        w=(0.0, 0.0, 0.0),
        reference_pose=RobotPose(0.3, -0.25, 0.6, 1.0, 0.0, 0.0, 0.0),
        anchor_touch_z=0.36,
        quality=CameraModelQuality(5.0, 0.2, 27, 3),  # 重投影误差 5px：仍标定，仅警示
    )
    store = CameraModelStore(tmp_path / "camera_model.json")
    store.publish(model, plane_archives=PlaneArchives(slot_floor_touch_z=0.33, table_touch_z=0.12))
    loaded = store.load()
    assert loaded is not None  # 高误差模型仍可加载（已标定，质量指标在 status 展示）
    assert loaded.model.quality.reprojection_error_px == pytest.approx(5.0)
