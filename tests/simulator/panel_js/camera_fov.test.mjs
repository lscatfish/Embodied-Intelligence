// SPDX-License-Identifier: Apache-2.0
// 相机视场角前端纯逻辑单测（#1413）：node 内置 test runner。
//
// 覆盖 panel_logic.js 的视场角部分——UI 约束表（范围/步进/默认，与服务端
// config/mount.py 同口径，服务端校验是权威）、调参请求载荷组装（键名与档案
// camera 节一致）、回显铺平。后端端点行为由
// tests/simulator/test_panel_camera_fov.py（pytest）覆盖；快照内参随 FOV
// 重算的数学由 tests/simulator/test_renderer.py 覆盖。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  CAMERA_FOV_UI,
  cameraFovRequest,
  flattenCameraFovResponse,
} from "../../../src/simulator/web/static/panel_logic.js";

// ---------- UI 约束表（与服务端 config/mount.py 口径一致：40~80°、默认 60°） ----------

test("CAMERA_FOV_UI：范围 40~80°、默认 60°（#1413 owner 裁决）", () => {
  assert.equal(CAMERA_FOV_UI.minDeg, 40);
  assert.equal(CAMERA_FOV_UI.maxDeg, 80);
  assert.equal(CAMERA_FOV_UI.defaultDeg, 60);
  assert.ok(CAMERA_FOV_UI.stepDeg > 0 && CAMERA_FOV_UI.stepDeg <= 5);
});

// ---------- 调参请求载荷（POST /api/camera/fov 契约：度） ----------

test("cameraFovRequest：数值化组装（键名与档案 camera 节一致）", () => {
  assert.deepEqual(cameraFovRequest(60), { horizontal_fov_deg: 60 });
  assert.deepEqual(cameraFovRequest("45.5"), { horizontal_fov_deg: 45.5 }); // 字符串数值化
});

// ---------- 回显铺平（GET /api/camera/fov 响应 → 数值输入显示值） ----------

test("flattenCameraFovResponse：响应键原样取数", () => {
  assert.equal(flattenCameraFovResponse({ horizontal_fov_deg: 60 }), 60);
  assert.equal(flattenCameraFovResponse({ horizontal_fov_deg: 40 }), 40);
});
