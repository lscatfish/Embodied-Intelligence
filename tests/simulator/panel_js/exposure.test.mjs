// SPDX-License-Identifier: Apache-2.0
// 通光量前端纯逻辑单测（#1414）：node 内置 test runner。
//
// 覆盖 panel_logic.js 的通光量部分——UI 约束表（范围/步进/默认，与服务端
// config/mount.py 同口径，服务端校验是权威）、调参请求载荷组装（键名与档案
// camera 节一致）、回显铺平。后端端点行为由
// tests/simulator/test_panel_exposure.py（pytest）覆盖；exposure 进入 tone map
// 的数学由 tone_map.test.mjs（纯函数固定向量）与 GPU 层内语义对拍锁定。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  EXPOSURE_UI,
  exposureRequest,
  flattenExposureResponse,
} from "../../../src/simulator/web/static/panel_logic.js";

// ---------- UI 约束表（与服务端 config/mount.py 口径一致：0.25~4.0、默认 1.0） ----------

test("EXPOSURE_UI：范围 0.25~4.0、默认 1.0（#1414 owner 裁决）", () => {
  assert.equal(EXPOSURE_UI.min, 0.25);
  assert.equal(EXPOSURE_UI.max, 4);
  assert.equal(EXPOSURE_UI.default, 1);
  assert.ok(EXPOSURE_UI.step > 0 && EXPOSURE_UI.step <= 0.5);
});

// ---------- 调参请求载荷（POST /api/camera/exposure 契约：倍数） ----------

test("exposureRequest：数值化组装（键名与档案 camera 节一致）", () => {
  assert.deepEqual(exposureRequest(1.5), { exposure: 1.5 });
  assert.deepEqual(exposureRequest("2"), { exposure: 2 }); // 字符串数值化
});

// ---------- 回显铺平（GET /api/camera/exposure 响应 → 数值输入显示值） ----------

test("flattenExposureResponse：响应键原样取数", () => {
  assert.equal(flattenExposureResponse({ exposure: 1 }), 1);
  assert.equal(flattenExposureResponse({ exposure: 0.25 }), 0.25);
});
