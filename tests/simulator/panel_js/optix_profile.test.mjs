// SPDX-License-Identifier: Apache-2.0
// OptiX 渲染档前端纯逻辑单测（#961 / ADR 0025 决策 8）：node 内置 test runner。
//
// 覆盖 panel_logic.js 的 OptiX 档位部分——档位下拉选项映射（选项集合由调用方从
// GET /api/render/optix-profile 的 profiles 字段传入，服务端白名单唯一数据源，
// 本表只是 label 文案覆盖/缺省回落键名，面板不硬编码第二份清单；full_resolution
// 固定显示「全分辨率」正式术语）、应用请求载荷组装、状态响应规整回显。后端端点
// 行为由 tests/simulator/test_panel_optix_profile.py（pytest）覆盖；真实 OptiX
// 出图语义由 tests/simulator/render/optix/（skipif）覆盖。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  OPTIX_PROFILE_LABELS,
  flattenOptixProfileResponse,
  optixProfileOptions,
  optixProfileRequest,
} from "../../../src/simulator/web/static/panel_logic.js";

// ---------- 档位展示文案 ----------

test("OPTIX_PROFILE_LABELS：四档展示文案，full_resolution 固定「全分辨率」", () => {
  assert.equal(OPTIX_PROFILE_LABELS.performance, "性能");
  assert.equal(OPTIX_PROFILE_LABELS.balanced, "均衡");
  assert.equal(OPTIX_PROFILE_LABELS.quality, "画质");
  assert.equal(OPTIX_PROFILE_LABELS.full_resolution, "全分辨率");
});

// ---------- 下拉选项映射 ----------

test("optixProfileOptions：档位 id → {value, label}（value = 命名档，POST 载荷原样用）", () => {
  const options = optixProfileOptions(["performance", "balanced", "quality", "full_resolution"]);
  assert.deepEqual(options, [
    { value: "performance", label: "性能" },
    { value: "balanced", label: "均衡" },
    { value: "quality", label: "画质" },
    { value: "full_resolution", label: "全分辨率" },
  ]);
});

test("optixProfileOptions：无 label 文案的档位回落键名（新增档不写本表也能显示）", () => {
  const options = optixProfileOptions(["quality", "future_tier"]);
  assert.equal(options[0].label, "画质");
  assert.equal(options[1].label, "future_tier"); // 缺省回落键名，不硬编码第二份清单
});

test("optixProfileOptions：空数组 → 空选项（下拉无可选项）", () => {
  assert.deepEqual(optixProfileOptions([]), []);
});

// ---------- 应用请求载荷（POST /api/render/optix-profile 契约） ----------

test("optixProfileRequest：{profile: <命名档>}", () => {
  assert.deepEqual(optixProfileRequest("balanced"), { profile: "balanced" });
  assert.deepEqual(optixProfileRequest("full_resolution"), { profile: "full_resolution" });
});

// ---------- 状态响应规整（GET/POST 回显） ----------

test("flattenOptixProfileResponse：完整响应原样规整（available/active/saved/switching 可判定）", () => {
  assert.deepEqual(
    flattenOptixProfileResponse({
      available: true,
      active: "balanced",
      saved: "quality",
      profiles: ["performance", "balanced", "quality", "full_resolution"],
      switching: false,
    }),
    {
      available: true,
      active: "balanced",
      saved: "quality",
      profiles: ["performance", "balanced", "quality", "full_resolution"],
      switching: false,
    },
  );
});

test("flattenOptixProfileResponse：非 OptiX 后端（available=false、active=null）完整回显档位清单", () => {
  const view = flattenOptixProfileResponse({
    available: false,
    active: null,
    saved: "full_resolution",
    profiles: ["performance", "balanced", "quality", "full_resolution"],
    switching: false,
  });
  assert.equal(view.available, false);
  assert.equal(view.active, null);
  assert.deepEqual(view.profiles, ["performance", "balanced", "quality", "full_resolution"]);
});

test("flattenOptixProfileResponse：缺失/畸变字段规整为安全缺省（不抛错、不误判可用）", () => {
  const view = flattenOptixProfileResponse({});
  assert.equal(view.available, false); // 缺 available 不误判为可用
  assert.equal(view.active, null);
  assert.equal(view.saved, null);
  assert.deepEqual(view.profiles, []); // 非数组 profiles 不进下拉
  assert.equal(view.switching, false);
});
