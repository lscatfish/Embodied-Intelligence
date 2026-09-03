# SPDX-License-Identifier: Apache-2.0
"""GUI REST 路由公开 interface 契约测试。"""

from __future__ import annotations

from unittest.mock import MagicMock

from fastapi.testclient import TestClient

_ROUTE_CONTRACT = {
    ("GET", "/api/config"),
    ("POST", "/api/config"),
    ("GET", "/api/waypoints"),
    ("POST", "/api/waypoints/capture"),
    ("POST", "/api/waypoints/create"),
    ("POST", "/api/waypoints/goto"),
    ("DELETE", "/api/waypoints/{name}"),
    ("POST", "/api/waypoints/note"),
    ("POST", "/api/waypoints/pin"),
    ("POST", "/api/waypoints/clear"),
    ("POST", "/api/text_command"),
    ("POST", "/api/task/abort"),
    ("POST", "/api/precheck"),
    ("GET", "/api/service_status"),
    ("GET", "/api/motion/configuration"),
    ("PUT", "/api/motion/configuration"),
    ("GET", "/api/motion/profiles"),
    ("GET", "/api/motion/active"),
    ("GET", "/api/motion/step-options"),
    ("POST", "/api/motion/activate"),
    ("POST", "/api/motion/deactivate"),
    ("POST", "/api/motion/jog"),
    ("GET", "/api/speech/status"),
    ("POST", "/api/speech/start"),
    ("POST", "/api/speech/stop"),
    ("GET", "/api/speech/env"),
    ("POST", "/api/speech/env"),
    ("GET", "/api/speech/inference-location"),
    ("POST", "/api/speech/inference-location"),
    ("GET", "/api/images"),
    ("GET", "/api/task-image-preview"),
    ("POST", "/api/camera/snapshot"),
    ("GET", "/api/images/{filename}"),
    ("GET", "/api/health"),
    ("GET", "/api/logs/files"),
    ("GET", "/api/logs/read"),
    ("GET", "/api/logs/read_before"),
    ("GET", "/api/eai_box/env"),
    ("POST", "/api/eai_box/env"),
    ("GET", "/api/eai_box/speech_env"),
    ("POST", "/api/eai_box/speech_env"),
    ("GET", "/api/host/ips"),
    ("GET", "/api/zones"),
    ("POST", "/api/zones/save"),
    ("POST", "/api/zones/goto"),
    ("GET", "/api/observation-sites"),
    ("POST", "/api/observation-sites/sub"),
    ("DELETE", "/api/observation-sites/sub/{name}"),
    # 人工高度档案（#1364 手填入口；条件注册，注入前两侧同缺恒等盲区）
    ("GET", "/api/assembly/heights"),
    ("PUT", "/api/assembly/heights"),
    ("POST", "/api/calibration/detect"),
    ("GET", "/api/placement-correction"),
    ("PUT", "/api/placement-correction/settings"),
    ("POST", "/api/placement-correction/session/start"),
    ("GET", "/api/placement-correction/session"),
    ("POST", "/api/placement-correction/session/step/{step_id}/prepare"),
    ("POST", "/api/placement-correction/session/step/{step_id}/confirm"),
    ("POST", "/api/placement-correction/session/step/{step_id}/skip"),
    ("POST", "/api/placement-correction/session/cancel"),
    ("POST", "/api/placement-correction/session/continue"),
    ("POST", "/api/placement-correction/session/end"),
    ("POST", "/api/placement-correction/samples/{sample_id}/activation"),
    ("DELETE", "/api/placement-correction/samples/{sample_id}"),
    ("POST", "/api/eai_box/test"),
    ("POST", "/api/eai_box/deploy"),
    ("GET", "/api/eai_box/deploy-status"),
    ("POST", "/api/eai_box/start"),
    ("POST", "/api/eai_box/stop"),
    ("POST", "/api/eai_box/status"),
    ("GET", "/api/calibration/homography/status"),
    ("DELETE", "/api/calibration/homography/model"),
    ("GET", "/api/calibration/homography/session"),
    ("POST", "/api/calibration/homography/start"),
    ("GET", "/api/calibration/homography/shapes"),
    ("POST", "/api/calibration/homography/step/{step_id}/prepare"),
    ("POST", "/api/calibration/homography/step/{step_id}/confirm"),
    ("POST", "/api/calibration/homography/step/{step_id}/skip"),
    ("POST", "/api/calibration/homography/exclude"),
    ("POST", "/api/calibration/homography/cancel"),
    ("GET", "/api/calibration/plane/session"),
    ("POST", "/api/calibration/plane/start"),
    ("POST", "/api/calibration/plane/step/{step_id}/prepare"),
    ("POST", "/api/calibration/plane/step/{step_id}/confirm"),
    ("POST", "/api/calibration/plane/step/{step_id}/skip"),
    ("POST", "/api/calibration/plane/cancel"),
    ("POST", "/api/calibration/color/capture"),
    ("POST", "/api/calibration/color/sample"),
    ("GET", "/api/calibration/color/profile/{waypoint}"),
    ("DELETE", "/api/calibration/color/sample"),
    # verticality 域（条件注册，issue #1132：注入前两侧同缺恒等盲区）
    ("GET", "/api/verticality"),
    ("GET", "/api/verticality/session"),
    ("POST", "/api/verticality/session/start"),
    ("POST", "/api/verticality/session/step/{step_id}/prepare"),
    ("POST", "/api/verticality/session/step/{step_id}/confirm"),
    ("POST", "/api/verticality/session/step/{step_id}/skip"),
    ("DELETE", "/api/verticality/correction"),
    ("POST", "/api/verticality/session/cancel"),
    ("POST", "/api/verticality/session/end"),
    ("POST", "/api/verticality/session/resolve-recovery"),
    # placement-compensation 域（条件注册，issue #1132）
    ("GET", "/api/placement-compensation"),
    ("GET", "/api/placement-compensation/precheck"),
    ("POST", "/api/placement-compensation/session/start"),
    ("POST", "/api/placement-compensation/session/confirm-reset"),
    ("POST", "/api/placement-compensation/session/cancel"),
    ("POST", "/api/placement-compensation/session/resolve-recovery"),
    ("POST", "/api/placement-compensation/session/dismiss"),
    ("PUT", "/api/placement-compensation/layers"),
    ("POST", "/api/placement-compensation/experience/reset"),
    # tool 域（条件注册，issue #1132：同文件同机制第三处盲区）
    ("GET", "/api/tool"),
    ("GET", "/api/tool/session"),
    ("POST", "/api/tool/session/start"),
    ("POST", "/api/tool/session/step/{step_id}/prepare"),
    ("POST", "/api/tool/session/step/{step_id}/confirm"),
    ("POST", "/api/tool/session/step/{step_id}/skip"),
    ("DELETE", "/api/tool/eccentricity"),
    ("POST", "/api/tool/session/cancel"),
    ("POST", "/api/tool/session/end"),
}


def _full_app(gui, config, tmp_path, make_app):
    """契约面装配：create_router 全量，含三条件注册域（verticality / placement-compensation / tool）。

    openapi 生成只读路由注册不执行 handler 体，三域服务以 MagicMock 注入即可；
    补齐后契约「全量」名副其实（issue #1132：注入前两侧同缺、恒等盲区）。
    """
    return make_app(
        gui,
        config,
        calibration=MagicMock(),
        image_dir=str(tmp_path / "images"),
        motion=MagicMock(),
        robot=MagicMock(),
        placement_correction=MagicMock(),
        placement_compensation=MagicMock(),
        verticality=MagicMock(),
        tool_calibration=MagicMock(),
        height_store=MagicMock(),
    )


def test_create_router_preserves_http_interface(gui, config, tmp_path, make_app):
    """路由拆分前后必须保留全部 HTTP 方法与路径。"""
    app = _full_app(gui, config, tmp_path, make_app)

    actual = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        if path.startswith("/api/")
        for method in operations
    }
    assert actual == _ROUTE_CONTRACT


def test_color_recognition_routes_removed(gui, config, tmp_path, make_app):
    """issue #240：任务二识别调试接口随功能整体删除，不再注册（404）。"""
    client = TestClient(_full_app(gui, config, tmp_path, make_app))

    removed_routes = (
        ("GET", "/api/color-recognition/session"),
        ("POST", "/api/color-recognition/session"),
        ("POST", "/api/color-recognition/session/next"),
        ("POST", "/api/color-recognition/session/reset"),
        # plane /status 与 /session 返回同一会话视图且前端零消费，旁路去重删除（issue #704）
        ("GET", "/api/calibration/plane/status"),
    )
    for method, path in removed_routes:
        response = client.request(method, path, json={} if method == "POST" else None)
        assert response.status_code == 404
