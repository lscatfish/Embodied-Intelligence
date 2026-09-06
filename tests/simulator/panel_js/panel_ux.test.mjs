// SPDX-License-Identifier: Apache-2.0
// 仿真 Web 面板点选/钳制/吸盘音效纯逻辑单测（issue #503）：node 内置 test runner。
//
// 覆盖 panel_logic.js 的 issue #503 新增纯逻辑：拖拽钳制前端镜像（clampToFence /
// dragHalfSize / clampDragPreview，与服务端 SimWorld.clamp_point_to_fence 同语义）、
// 点选对象按钮可用性矩阵（selectionActions）、rotate_yaw 载荷组装（rotateYawRequest）、
// 吸盘工作音播停判定（shouldRunSuctionPump，issue #508 起以泵态为唯一真源）。后端端点
// 行为由 tests/simulator/test_panel_ux.py（pytest）覆盖。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  clampDragPreview,
  clampToFence,
  dragHalfSize,
  rotateYawRequest,
  selectionActions,
  shouldRunSuctionPump,
} from "../../../src/simulator/web/static/panel_logic.js";

// ---------- 拖拽钳制前端镜像（issue #503，与服务端 clamp_point_to_fence 同语义） ----------

test("clampToFence：界内不动（各轴原值返回）", () => {
  assert.deepEqual(clampToFence(0.0, 0.0, 0.1, 0.1, 0.6), { x: 0.0, y: 0.0 });
  assert.deepEqual(clampToFence(0.3, -0.2, 0.1, 0.1, 0.6), { x: 0.3, y: -0.2 });
});

test("clampToFence：界外钳到围栏边 [−extent+half, extent−half]（与服务端一致）", () => {
  // 方块半边长 0.015（30mm 块；28mm 块为 0.014）、围栏半边长 0.6 → 边界 ±0.585
  assert.deepEqual(clampToFence(0.7, -0.7, 0.015, 0.015, 0.6), { x: 0.585, y: -0.585 });
  assert.deepEqual(clampToFence(-1.0, 0.5, 0.015, 0.015, 0.6), { x: -0.585, y: 0.5 });
});

test("clampToFence：half_x ≠ half_y 时各轴独立钳制（托盘板矩形半尺寸）", () => {
  // 托盘板 half_x=0.1485、half_y=0.105 → x 界 ±0.4515、y 界 ±0.495
  assert.deepEqual(clampToFence(0.9, 0.9, 0.1485, 0.105, 0.6), { x: 0.4515, y: 0.495 });
});

test("dragHalfSize：四类对象半尺寸（方块按块边长/托盘/任务卡取 geometry，工作台不钳制）", () => {
  const geometry = {
    plate_half_x: 0.1485,
    plate_half_y: 0.105,
    card_half_x: 0.074, // A5 148×210mm 短边沿 x（#1423）
    card_half_y: 0.105, // A5 长边沿 y（#1423）
  };
  // 方块半边长由调用方按被拖块从 view.blocks[].edge 传入（#1421 per-block）
  assert.deepEqual(dragHalfSize("block", geometry, 0.03), { x: 0.015, y: 0.015 }); // 30mm 块
  assert.deepEqual(dragHalfSize("block", geometry, 0.028), { x: 0.014, y: 0.014 }); // 28mm 块（青/粉/棕）
  assert.deepEqual(dragHalfSize("tray", geometry), { x: 0.1485, y: 0.105 });
  assert.deepEqual(dragHalfSize("card", geometry), { x: 0.074, y: 0.105 });
  assert.equal(dragHalfSize("workbench", geometry), null);
});

test("clampDragPreview：工作台 yaw=0 时钳制等价于局部系直接钳制（基系与局部系重合）", () => {
  const workbench = { x: 0.0, y: 0.0, yaw: 0.0 };
  const half = { x: 0.015, y: 0.015 };
  // 界内
  assert.deepEqual(clampDragPreview(workbench, { x: 0.1, y: -0.2 }, half, 0.6), { x: 0.1, y: -0.2 });
  // 界外钳到围栏边（围栏 = 以工作台为中心半边长 0.6 的正方形）
  assert.deepEqual(clampDragPreview(workbench, { x: 0.9, y: -0.9 }, half, 0.6), { x: 0.585, y: -0.585 });
});

test("clampDragPreview：工作台 yaw≠0 时经局部系钳制换回基系（旋转后仍钳到围栏边）", () => {
  // yaw=π/4 时基系围栏边为旋转 45° 正方形：局部系 (±0.585, ±0.585) 换回基系。
  // 取基系点 (1.5, -0.2)（y 与工作台同高）：局部系两轴均出界 → 钳到 (±0.585)
  const yaw = Math.PI / 4;
  const c = Math.cos(yaw);
  const s = Math.sin(yaw);
  const workbench = { x: 0.3, y: -0.2, yaw };
  const half = { x: 0.015, y: 0.015 };
  const clamped = clampDragPreview(workbench, { x: 1.5, y: -0.2 }, half, 0.6);
  const ex = workbench.x + c * 0.585 - s * (-0.585);
  const ey = workbench.y + s * 0.585 + c * (-0.585);
  assert.ok(Math.abs(clamped.x - ex) < 1e-9);
  assert.ok(Math.abs(clamped.y - ey) < 1e-9);
});

test("clampDragPreview：工作台自身不钳制（half=null 原值返回，z 保持）", () => {
  const workbench = { x: 0.3, y: -0.2, yaw: 0.5 };
  assert.deepEqual(clampDragPreview(workbench, { x: 5.0, y: 5.0 }, null, 0.6), { x: 5.0, y: 5.0 });
  // 带 z 的拖拽预览点：z 原样透传（钳制只处理 x/y，#443 z 保持语义不回归）
  // yaw=0 时基系与局部系重合：界外点 (0.9, 0.9) 直接钳到围栏边 (0.585, 0.585)
  assert.deepEqual(clampDragPreview({ x: 0.0, y: 0.0, yaw: 0.0 }, { x: 0.9, y: 0.9, z: 0.015 }, { x: 0.015, y: 0.015 }, 0.6), {
    x: 0.585,
    y: 0.585,
    z: 0.015,
  });
});

// ---------- 点选对象按钮可用性矩阵（issue #503） ----------

test("selectionActions：方块选中 → 扶正 + 全部扶正 + yaw 全可用", () => {
  const actions = selectionActions({ kind: "block", color: "red" }, { sceneLocked: false });
  assert.deepEqual(actions, { rightBlock: true, rightAllBlocks: true, rotateYaw: true });
});

test("selectionActions：托盘/任务卡选中 → 仅 yaw（单块扶正禁用）", () => {
  const tray = selectionActions({ kind: "tray" }, { sceneLocked: false });
  assert.deepEqual(tray, { rightBlock: false, rightAllBlocks: true, rotateYaw: true });
  const card = selectionActions({ kind: "card", slot: 1 }, { sceneLocked: false });
  assert.deepEqual(card, { rightBlock: false, rightAllBlocks: true, rotateYaw: true });
});

test("selectionActions：无选中 → 仅全部扶正可用（一键立正不依赖选中态，issue #503 US 18）；场景锁定 → 全禁", () => {
  assert.deepEqual(selectionActions(null, { sceneLocked: false }), {
    rightBlock: false,
    rightAllBlocks: true,
    rotateYaw: false,
  });
  // 场景锁定时无论是否选中，扶正与 yaw 全部禁用（与拖拽禁用同一锁定态）
  assert.deepEqual(selectionActions({ kind: "block", color: "red" }, { sceneLocked: true }), {
    rightBlock: false,
    rightAllBlocks: false,
    rotateYaw: false,
  });
  assert.deepEqual(selectionActions(null, { sceneLocked: true }), {
    rightBlock: false,
    rightAllBlocks: false,
    rotateYaw: false,
  });
});

// ---------- rotate_yaw 载荷组装（issue #503） ----------

test("rotateYawRequest：方块/托盘/任务卡 → { target, delta_deg }（服务端契约）", () => {
  assert.deepEqual(rotateYawRequest({ kind: "block", color: "red" }, -45), { target: "block:red", delta_deg: -45 });
  assert.deepEqual(rotateYawRequest({ kind: "tray" }, 5), { target: "tray", delta_deg: 5 });
  assert.deepEqual(rotateYawRequest({ kind: "card", slot: 2 }, 45), { target: "card:2", delta_deg: 45 });
});

test("rotateYawRequest：未知点选对象类型抛错（不静默产出非法 target）", () => {
  assert.throws(() => rotateYawRequest({ kind: "workbench" }, 5));
});

// ---------- 吸盘工作音播停判定（issue #503/#508） ----------

test("shouldRunSuctionPump：泵态为唯一真源——泵开即响、泵关即停，与是否已持有无关", () => {
  // 判定只看泵态（pumpOn），与 holding 无关：泵开着即使未持有也抽气
  assert.equal(shouldRunSuctionPump(true), true);
  assert.equal(shouldRunSuctionPump(false), false);
  assert.equal(shouldRunSuctionPump(undefined), false);
});
