// SPDX-License-Identifier: Apache-2.0
// 镜头畸变前端纯逻辑单测（#795）：node 内置 test runner。
//
// 覆盖 panel_logic.js 的畸变部分——五系数参数表（键序 = OpenCV 惯例，与
// simulator.yaml camera 节 / project_camera / GLSL 后处理同序；每参数带注释，
// owner 要求面板注释到每个参数）、调参请求载荷组装（全量必填）、回显铺平。
// 后端端点行为由 tests/simulator/test_panel_distortion.py（pytest）覆盖；真实
// WebGL 畸变 warp 语义（GLSL 与 project_camera 对拍）由
// tests/simulator/render/webgl/（skipif）覆盖。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  DISTORTION_PARAMS,
  distortionRequest,
  flattenDistortionResponse,
} from "../../../src/simulator/web/static/panel_logic.js";

// ---------- 参数表（键序 = OpenCV 惯例 (k1,k2,p1,p2,k3)，逐参数带注释） ----------

test("DISTORTION_PARAMS：五系数键序与 OpenCV 惯例一致", () => {
  assert.deepEqual(
    DISTORTION_PARAMS.map((p) => p.key),
    ["k1", "k2", "p1", "p2", "k3"],
  );
});

test("DISTORTION_PARAMS：每参数带非空注释（owner 要求面板注释到每个参数）", () => {
  for (const p of DISTORTION_PARAMS) {
    assert.equal(typeof p.note, "string");
    assert.ok(p.note.length > 10, `${p.key} 注释过短，不足以说明形变语义`);
  }
});

// ---------- 调参请求载荷（POST /api/camera/distortion 契约：全量必填） ----------

test("distortionRequest：五系数全量组装，数值化", () => {
  const body = distortionRequest({ k1: "-0.2", k2: 0.05, p1: 0.001, p2: -0.002, k3: 0.01 });
  assert.deepEqual(body, { k1: -0.2, k2: 0.05, p1: 0.001, p2: -0.002, k3: 0.01 });
});

// ---------- 回显铺平（GET /api/camera/distortion 响应 → 平铺 values） ----------

test("flattenDistortionResponse：响应键原样铺平（含 null 透传——无畸变能力渲染器）", () => {
  assert.deepEqual(flattenDistortionResponse({ k1: -0.1, k2: 0, p1: 0, p2: 0, k3: 0.02 }), {
    k1: -0.1,
    k2: 0,
    p1: 0,
    p2: 0,
    k3: 0.02,
  });
  const nulls = flattenDistortionResponse({ k1: null, k2: null, p1: null, p2: null, k3: null });
  assert.deepEqual(nulls, { k1: null, k2: null, p1: null, p2: null, k3: null });
});
