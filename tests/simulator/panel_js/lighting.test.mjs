// SPDX-License-Identifier: Apache-2.0
// 环境光档前端纯逻辑单测（#795 双光源模型；原 #752 PR-2 / #747 整档光影模式拆分）：
// node 内置 test runner。
//
// 覆盖 panel_logic.js 的环境光档部分——预设下拉选项映射（选项集合由调用方从
// scene/lights.js LIGHTING_PRESETS 键传入，label 文案本表覆盖/缺省回落键名，
// 面板不硬编码第二份预设清单）与切换请求载荷组装。腕部光无下拉（DO_00 协议独占，
// 面板只读），不在本模块。后端端点行为由 tests/simulator/test_panel_lighting.py
// （pytest）覆盖；真实 WebGL 出图亮度语义由 tests/simulator/render/webgl/（skipif）覆盖。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  LIGHTING_LABELS,
  lightingOptions,
  lightingRequest,
} from "../../../src/simulator/web/static/panel_logic.js";

// ---------- 预设展示文案（唯一数据源 = lights.js LIGHTING_PRESETS 键） ----------

test("LIGHTING_LABELS：覆盖 default / dim / ambient_only 三档展示文案", () => {
  assert.equal(LIGHTING_LABELS.default, "标准顶光");
  assert.equal(LIGHTING_LABELS.dim, "压暗");
  assert.equal(LIGHTING_LABELS.ambient_only, "残余环境光");
});

// ---------- 下拉选项映射 ----------

test("lightingOptions：预设键 → {value, label}（value = lights.js 键，POST 载荷原样用）", () => {
  const options = lightingOptions(["default", "dim", "ambient_only"]);
  assert.deepEqual(options, [
    { value: "default", label: "标准顶光" },
    { value: "dim", label: "压暗" },
    { value: "ambient_only", label: "残余环境光" },
  ]);
});

test("lightingOptions：无 label 文案的预设回落键名（新增预设不写本表也能显示）", () => {
  const options = lightingOptions(["default", "morning"]);
  assert.equal(options[0].label, "标准顶光");
  assert.equal(options[1].label, "morning"); // 缺省回落键名，不硬编码第二份清单
});

test("lightingOptions：空数组 → 空选项（下拉无可选项）", () => {
  assert.deepEqual(lightingOptions([]), []);
});

// ---------- 切换请求载荷（POST /api/render/lighting 契约） ----------

test("lightingRequest：{preset: <lights.js 预设键>}", () => {
  assert.deepEqual(lightingRequest("ambient_only"), { preset: "ambient_only" });
  assert.deepEqual(lightingRequest("default"), { preset: "default" });
});
