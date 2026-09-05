// SPDX-License-Identifier: Apache-2.0
// 托盘框线线宽前端纯逻辑单测（#1350）：node 内置 test runner。
//
// 覆盖 panel_logic.js 的框线线宽部分——UI 约束表（范围/步进/默认，与服务端
// config/mount.py 同口径，服务端校验是权威）、调参请求载荷（毫米 → 米换算唯一
// 实现）、回显铺平（米 → 毫米）。后端端点行为由
// tests/simulator/test_panel_tray_print.py（pytest）覆盖；版式数学（环矩形清单）
// 由 textures.test.mjs 覆盖。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  TRAY_LINE_WIDTH_UI,
  flattenTrayLineWidthResponse,
  trayLineWidthRequest,
} from "../../../src/simulator/web/static/panel_logic.js";

// ---------- UI 约束表（与服务端 config/mount.py 口径一致：0.1~0.6mm、默认 0.2mm） ----------

test("TRAY_LINE_WIDTH_UI：范围 0.1~0.6mm、默认 0.2mm（#1350 owner 裁决）", () => {
  assert.equal(TRAY_LINE_WIDTH_UI.minMm, 0.1);
  assert.equal(TRAY_LINE_WIDTH_UI.maxMm, 0.6);
  assert.equal(TRAY_LINE_WIDTH_UI.defaultMm, 0.2);
  assert.ok(TRAY_LINE_WIDTH_UI.stepMm > 0 && TRAY_LINE_WIDTH_UI.stepMm <= 0.1);
});

// ---------- 调参请求载荷（POST /api/tray-print/line-width 契约：毫米 → 米） ----------

test("trayLineWidthRequest：毫米 → 米换算（键名与 simulator.yaml tray_print 节一致）", () => {
  assert.deepEqual(trayLineWidthRequest(0.2), { ring_line_width: 0.0002 });
  assert.deepEqual(trayLineWidthRequest("0.35"), { ring_line_width: 0.00035 }); // 字符串数值化
});

// ---------- 回显铺平（GET /api/tray-print/line-width 响应：米 → 毫米） ----------

test("flattenTrayLineWidthResponse：米 → 毫米显示值", () => {
  assert.equal(flattenTrayLineWidthResponse({ ring_line_width: 0.0002 }), 0.2);
  assert.ok(Math.abs(flattenTrayLineWidthResponse({ ring_line_width: 0.00045 }) - 0.45) < 1e-12);
});
