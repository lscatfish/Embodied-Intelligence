// SPDX-License-Identifier: Apache-2.0
// 出图颗粒前端纯逻辑单测（#1419）：node 内置 test runner。
//
// 覆盖 panel_logic.js 的出图颗粒部分——UI 约束表（范围/步进/默认，与服务端
// config/mount.py 同口径，服务端校验是权威）、调参请求载荷组装（键名与档案
// camera 节一致）、回显铺平。后端端点行为由
// tests/simulator/test_panel_grain.py（pytest）覆盖；grain 进入 finish pass 的
// uniform 参数化由 post.test.mjs 与 GPU 层内语义对拍锁定。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  GRAIN_UI,
  grainRequest,
  flattenGrainResponse,
} from "../../../src/simulator/web/static/panel_logic.js";

// ---------- UI 约束表（与服务端 config/mount.py 口径一致：0.0~0.05、默认 0.012 实测对齐） ----------

test("GRAIN_UI：范围 0.0~0.05、默认 0.012（#1419 真机实测对齐；0 = 关闭颗粒）", () => {
  assert.equal(GRAIN_UI.min, 0);
  assert.equal(GRAIN_UI.max, 0.05);
  assert.equal(GRAIN_UI.default, 0.012);
  assert.ok(GRAIN_UI.step > 0 && GRAIN_UI.step <= 0.005);
});

// ---------- 调参请求载荷（POST /api/camera/grain 契约：线性域幅度） ----------

test("grainRequest：数值化组装（键名与档案 camera 节一致）", () => {
  assert.deepEqual(grainRequest(0.02), { grain: 0.02 });
  assert.deepEqual(grainRequest("0.03"), { grain: 0.03 }); // 字符串数值化
});

// ---------- 回显铺平（GET /api/camera/grain 响应 → 数值输入显示值） ----------

test("flattenGrainResponse：响应键原样取数", () => {
  assert.equal(flattenGrainResponse({ grain: 0.012 }), 0.012);
  assert.equal(flattenGrainResponse({ grain: 0 }), 0);
});
