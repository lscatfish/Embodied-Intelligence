# SPDX-License-Identifier: Apache-2.0
"""有效焦距估计 REST 接缝（issue #1811）：GET status 诊断字段三态（estimated /
not_estimated / 未标定 null）、{model, zones} 包装保持、前端消费契约。
会话业务语义在 calibration 侧 test_homography_intrinsics.py 锁定，此处只锁路由
适配层（mount 单子路由，自备 store/config，GET status 不需要机器人）。"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# tests/vision 目录入 sys.path（camera_model_testkit 共享符号）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from camera_model_testkit import FOCAL, synthetic_model  # noqa: E402

from embodied_agent.camera.model import IntrinsicsDiagnostics  # noqa: E402
from embodied_agent.camera.store import CameraModelStore  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.gui.api.homography import create_homography_router  # noqa: E402


def _diagnostics() -> IntrinsicsDiagnostics:
    return IntrinsicsDiagnostics(
        status="estimated",
        normalization_focal_px=FOCAL,
        estimated_focal_px=FOCAL,
        fx_px=FOCAL,
        fy_px=FOCAL,
        principal_u_px=640.0,
        principal_v_px=480.0,
        skew_px=0.0,
        tier_span_m=0.10,
        point_count=27,
        subset_focal_spread=0.002,
        heldout_rms_px=0.2,
    )


@pytest.fixture
def make_status_client(tmp_path):
    """按发布形态建 TestClient：None = 不发布（未标定）、dict = publish 的 kwargs。"""

    def _make(publish_kwargs):
        store = CameraModelStore(tmp_path / "camera_model.json")
        if publish_kwargs is not None:
            store.publish(synthetic_model(), **publish_kwargs)
        router = create_homography_router(
            MagicMock(),
            AppConfig(_env_file=None),
            camera_model_store=store,
            sweep_service=MagicMock(),
            plane_service=MagicMock(),
        )
        app = FastAPI()
        app.include_router(router)
        return TestClient(app)

    return _make


def test_estimated_model_exposes_diagnostics(make_status_client):
    """带诊断存档：model.intrinsics_estimate 透出完整诊断（status=estimated 与
    估计焦距），zones 分区同源共享同一模型状态（{model, zones} 包装保持）。"""
    client = make_status_client({"intrinsics_estimate": _diagnostics()})
    data = client.get("/calibration/homography/status").json()
    estimate = data["model"]["intrinsics_estimate"]
    assert estimate["status"] == "estimated"
    assert estimate["estimated_focal_px"] == pytest.approx(FOCAL)
    assert estimate["point_count"] == 27
    # zones 分区包装保持：两区共享同一模型状态（含诊断字段）
    assert set(data) >= {"model", "zones"}
    for zone_payload in data["zones"].values():
        assert zone_payload["intrinsics_estimate"] == estimate


def test_legacy_model_without_estimate_reports_not_estimated(make_status_client):
    """旧存档（无诊断字段）：正常读取，状态 not_estimated（历史事实的正式表达，
    非双套兼容）——重新标定后自然写诊断。"""
    client = make_status_client({})
    data = client.get("/calibration/homography/status").json()
    assert data["model"]["calibrated"] is True
    assert data["model"]["intrinsics_estimate"] == {"status": "not_estimated"}


def test_uncalibrated_reports_null(make_status_client):
    client = make_status_client(None)
    data = client.get("/calibration/homography/status").json()
    assert data["model"]["calibrated"] is False
    assert data["model"]["intrinsics_estimate"] is None


def test_frontend_consumes_intrinsics_estimate():
    """前端契约（issue #1811）：HomographyView 消费 intrinsics_estimate（状态/估计
    焦距/离散度/留出误差），文案走 locales 机制；配置面板不再展示 camera_focal_px
    手填入口（求解归一化初值仅 .env 可改）。"""
    frontend = Path(__file__).resolve().parents[3] / "src" / "embodied_agent" / "gui" / "frontend" / "src"
    view = (frontend / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    panel = (frontend / "components" / "ConfigPanel.vue").read_text(encoding="utf-8")

    assert "model.intrinsics_estimate" in view
    assert "finishResult.intrinsics_estimate" in view
    assert "intrinsicsStatus_" in view  # 状态词表经 i18n 键渲染
    for locale in ("zh", "en"):
        messages = (frontend / "locales" / f"{locale}.json").read_text(encoding="utf-8")
        assert "intrinsicsStatus_estimated" in messages
        assert "camera_focal_px" not in messages  # 设置表单文案随字段移除（不新增手填入口）
    # ConfigPanel 通用渲染无焦距特化（字段已从 to_groups 移除，不再出现）
    assert "camera_focal_px" not in panel
