// SPDX-License-Identifier: Apache-2.0
// 仿真 Web 面板机械臂控制纯逻辑单测（issue #457）：node 内置 test runner（无需 npm）。
//
// 运行（仓库根目录）：
//   node --test "tests/simulator/panel_js/*.test.mjs"
//
// 覆盖 panel_logic.js 的机械臂控制与场景锁纯逻辑：步长选择（平移 mm / 旋转 °）、
// 点动/直达请求载荷组装（服务端 REST 契约）、场景锁拖拽允许判定。后端端点行为由
// tests/simulator/test_panel_arm.py（pytest）覆盖，行为防护双轨各自承担。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  canDrag,
  DEFAULT_GEAR,
  GEARS,
  gotoRequest,
  jogRequest,
  jogStepFor,
  JOG_AXES,
  ROT_STEP_PRESETS,
  TRANS_AXES,
  TRANS_STEP_PRESETS,
} from "../../../src/simulator/web/static/panel_logic.js";

// ---------- 步长纯逻辑（issue #457） ----------

test("jogStepFor：平移轴用平移步长、旋转轴用旋转步长", () => {
  for (const axis of TRANS_AXES) {
    assert.equal(jogStepFor(axis, 2, 5), 2, `平移轴 ${axis} 应用平移步长`);
  }
  for (const axis of ["rx", "ry", "rz"]) {
    assert.equal(jogStepFor(axis, 2, 5), 5, `旋转轴 ${axis} 应用旋转步长`);
  }
});

test("步长预设与挡位默认值：默认 0.5 / MEDIUM，对齐 CONTEXT.md 人工六自由度点动", () => {
  assert.deepEqual(TRANS_STEP_PRESETS, [0.1, 0.5, 1, 2, 5, 10]);
  assert.deepEqual(ROT_STEP_PRESETS, [0.1, 0.5, 1, 2, 5]);
  assert.equal(DEFAULT_GEAR, "MEDIUM");
  assert.deepEqual(GEARS, ["VERY_SLOW", "SLOW", "MEDIUM", "FAST", "VERY_FAST"]);
  assert.deepEqual(JOG_AXES, ["x", "y", "z", "rx", "ry", "rz"]);
});

// ---------- 请求载荷组装（服务端 REST 契约） ----------

test("jogRequest：载荷含 axis/dir/step/gear，step 随轴类型切换（平移 mm / 旋转 °）", () => {
  assert.deepEqual(jogRequest("x", 1, 10, 0.5, "FAST"), { axis: "x", dir: 1, step: 10, gear: "FAST" });
  assert.deepEqual(jogRequest("rz", -1, 10, 0.5), { axis: "rz", dir: -1, step: 0.5, gear: DEFAULT_GEAR });
});

test("gotoRequest：mm→米换算、角度原样透传（与真机 GUI manualPose 口径一致）", () => {
  const payload = gotoRequest({ x: 250, y: -100, z: 588, rx: 180, ry: 0, rz: 90 });
  assert.equal(payload.x, 0.25);
  assert.equal(payload.y, -0.1);
  assert.equal(payload.z, 0.588);
  assert.equal(payload.rx, 180);
  assert.equal(payload.rz, 90);
});

// ---------- 场景锁拖拽允许判定（issue #457） ----------

test("canDrag：场景锁 = 总闸，锁全部拖拽", () => {
  for (const kind of ["block", "tray", "card", "workbench"]) {
    assert.equal(canDrag(kind, { sceneLocked: true, workbenchLocked: false }), false, `场景锁应禁用 ${kind}`);
  }
});

test("canDrag：workbench.locked 只锁工作台，不影响其它拖拽", () => {
  assert.equal(canDrag("workbench", { sceneLocked: false, workbenchLocked: true }), false);
  for (const kind of ["block", "tray", "card"]) {
    assert.equal(canDrag(kind, { sceneLocked: false, workbenchLocked: true }), true);
  }
});

test("canDrag：两级都未锁定时全部允许", () => {
  for (const kind of ["block", "tray", "card", "workbench"]) {
    assert.equal(canDrag(kind, { sceneLocked: false, workbenchLocked: false }), true);
  }
});
