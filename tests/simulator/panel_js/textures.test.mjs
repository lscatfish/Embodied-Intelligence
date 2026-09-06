// SPDX-License-Identifier: Apache-2.0
// 程序纹理纯逻辑单测（拟真渲染 2026-08-24）：node 内置 test runner。
//
// 覆盖 scene/textures/ 的可测纯逻辑：prng.js（mulberry32 确定性/hash2i 坐标无关
// 确定性/valueNoise 值域/fbm 值域）与 tray_print.js 版式数学 trayRingLayout
// （槽位局部坐标提取 + 环矩形清单——与 scene/index.js applyView 槽色块摆位同一
// 变换，错位即渲染错位）。canvas 栅格化/贴图外观由主会话人眼把关（#743 口径）。

import { test } from "node:test";
import assert from "node:assert/strict";
import { fbm, hash2i, mulberry32, valueNoise } from "../../../src/simulator/web/static/scene/textures/prng.js";
import {
  RING_COUNT,
  RING_FIRST_OFFSET,
  RING_SPACING,
  trayRingLayout,
} from "../../../src/simulator/web/static/scene/textures/tray_print.js";

// ---------- prng.js ----------

test("mulberry32：同种子序列逐值一致（确定性红线）", () => {
  const a = mulberry32(42);
  const b = mulberry32(42);
  for (let i = 0; i < 100; i++) assert.equal(a(), b());
  const c = mulberry32(43);
  assert.notEqual(mulberry32(42)(), c());
});

test("hash2i：同坐标同值（与调用序无关）、异坐标大概率异值、值域 [0,1)", () => {
  assert.equal(hash2i(3, 5, 7), hash2i(3, 5, 7));
  assert.notEqual(hash2i(3, 5, 7), hash2i(3, 6, 7));
  for (let i = 0; i < 50; i++) {
    const v = hash2i(i * 17, i * 31, 0);
    assert.ok(v >= 0 && v < 1, `值域越界: ${v}`);
  }
});

test("valueNoise / fbm：值域 [0,1] 内、格点连续（相邻采样无跳变超界）", () => {
  for (let i = 0; i < 50; i++) {
    const v = valueNoise(i * 0.37, i * 0.11, 5);
    assert.ok(v >= 0 && v <= 1, `valueNoise 值域越界: ${v}`);
    const f = fbm(i * 0.37, i * 0.11, 5, 4);
    assert.ok(f >= 0 && f <= 1, `fbm 值域越界: ${f}`);
  }
  // 连续性：微小位移的函数值差有界（平滑插值，非白噪声跳变）
  const a = valueNoise(10.5, 3.2, 5);
  const b = valueNoise(10.5 + 1e-3, 3.2, 5);
  assert.ok(Math.abs(a - b) < 0.05, `不连续: ${a} vs ${b}`);
});

// ---------- tray_print.js 版式 ----------

// 视图桩：2×3 槽位（托盘局部网格），托盘 yaw=0 时局部 = 工作台局部平移
function makeView(trayYaw = 0) {
  const tray = { x: 0.18, y: 0.0, yaw: trayYaw };
  const slots = [];
  for (const [sx, sy] of [[-0.06, -0.05], [0.0, -0.05], [0.06, -0.05], [-0.06, 0.05], [0.0, 0.05], [0.06, 0.05]]) {
    // 槽位工作台局部系坐标 = 托盘中心 + 局部偏移经 yaw 旋转
    const c = Math.cos(trayYaw);
    const s = Math.sin(trayYaw);
    slots.push({ x: tray.x + c * sx - s * sy, y: tray.y + s * sx + c * sy });
  }
  return { tray: { ...tray, slots } };
}

const GEOMETRY = { plate_half_x: 0.1485, plate_half_y: 0.105, slot_patch_half: 0.02 };

test("trayRingLayout：yaw=0 时槽位局部坐标 = 纯平移（与 applyView 槽色块同变换）", () => {
  const layout = trayRingLayout(makeView(0), GEOMETRY);
  assert.equal(layout.slots.length, 6);
  assert.deepEqual(layout.slots[0], { x: -0.06, y: -0.05 });
  assert.deepEqual(layout.slots[5], { x: 0.06, y: 0.05 });
});

test("trayRingLayout：yaw=90° 时槽位局部坐标逆旋转回原网格", () => {
  const layout = trayRingLayout(makeView(Math.PI / 2), GEOMETRY);
  for (const [i, expect] of [[0, { x: -0.06, y: -0.05 }], [5, { x: 0.06, y: 0.05 }]]) {
    assert.ok(Math.abs(layout.slots[i].x - expect.x) < 1e-9, `slot ${i} x 偏差`);
    assert.ok(Math.abs(layout.slots[i].y - expect.y) < 1e-9, `slot ${i} y 偏差`);
  }
});

test("trayRingLayout：环半宽清单 = RING_COUNT 层、首线槽半宽+0.5mm、1mm 等距（任务书 1mm 间隔规格，#1347）", () => {
  const layout = trayRingLayout(makeView(0), GEOMETRY);
  assert.equal(layout.rings.length, RING_COUNT);
  assert.ok(Math.abs(layout.rings[0] - (GEOMETRY.slot_patch_half + RING_FIRST_OFFSET)) < 1e-12);
  const lastExpected = GEOMETRY.slot_patch_half + RING_FIRST_OFFSET + (RING_COUNT - 1) * RING_SPACING;
  assert.ok(Math.abs(layout.rings[RING_COUNT - 1] - lastExpected) < 1e-12);
  for (let i = 1; i < layout.rings.length; i++) {
    assert.ok(Math.abs(layout.rings[i] - layout.rings[i - 1] - RING_SPACING) < 1e-12, `环 ${i} 间距 ≠ 1mm`);
  }
});
