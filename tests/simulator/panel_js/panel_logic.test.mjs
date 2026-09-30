// SPDX-License-Identifier: Apache-2.0
// 仿真 Web 面板纯逻辑模块单测（issue #487）：node 内置 test runner（无需 npm）。
//
// 运行（仓库根目录）：
//   node --test "tests/simulator/panel_js/*.test.mjs"
//
// 被测模块 src/simulator/web/static/panel_logic.js 不依赖 three.js / DOM，node 直接
// import（static/package.json 声明 type:module，使 .js 按 ES module 解析）。行为防护
// 在 node 单测承担；pytest 侧只断言模块存在且被 app.js 消费（不测行为，见
// tests/simulator/test_panel_app.py）。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  BLOCK_HEIGHT_UI,
  blockHeightRequest,
  computeGrabOffset,
  createDragSession,
  dragMove,
  dragPreviewCenter,
  flattenBlockHeightsResponse,
  shouldApplyPoll,
  shouldFinalizeDrag,
  submitLocal,
  trayRiderOffsets,
} from "../../../src/simulator/web/static/panel_logic.js";

// 浮点容差断言（JS 浮点加法/偏移存在 1e-16 量级误差，语义断言用容差）
function assertApprox(actual, expected, eps = 1e-9) {
  assert.ok(
    Math.abs(actual - expected) < eps,
    `期望 ${expected}，实际 ${actual}（容差 ${eps}）`
  );
}

// ---------- 抓取偏移（issue #441） ----------

test("抓取偏移 = 对象中心 − 按下点，中心不吸附到鼠标", () => {
  const offset = computeGrabOffset(0.1, 0.2, 0.0, 0.0);
  assertApprox(offset.x, 0.1);
  assertApprox(offset.y, 0.2);
});

test("拖动全程中心不吸附鼠标：任意鼠标点预览中心 = 鼠标点 + 按下时偏移", () => {
  const session = createDragSession("block", 0.1, 0.2, -0.05, 0.07, 0.015);
  // 鼠标移到任意位置，对象中心都保持"鼠标 + 按下时偏移"，而非吸附到鼠标上
  for (const [px, py] of [
    [0.05, -0.03],
    [-0.3, 0.4],
    [0.22, 0.11],
  ]) {
    const center = dragMove(session, px, py);
    assertApprox(center.x, px + 0.15, 1e-9); // 0.1 − (−0.05)
    assertApprox(center.y, py + 0.13, 1e-9); // 0.2 − 0.07
  }
});

test("多次 pointermove 不累计漂移：始终按按下时偏移摆绝对位置（#441）", () => {
  const session = createDragSession("block", 0.0, 0.0, 0.0, 0.0, 0.015);
  let pointer = { x: 0.0, y: 0.0 };
  for (let i = 0; i < 5; i += 1) {
    pointer = { x: pointer.x + 0.05, y: pointer.y - 0.02 };
    const center = dragMove(session, pointer.x, pointer.y);
    // 无增量累加：预览中心只由"当前鼠标 + 初始偏移"决定，不随历史移动累积
    assert.equal(center.x, pointer.x);
    assert.equal(center.y, pointer.y);
  }
});

// ---------- 拖拽全程 z 保持（#443 回归核心） ----------

test("#443 回归：pointerdown→move×N→up 序列中 z 全程 = 初始 z，永不置 0", () => {
  const INITIAL_Z = 0.015; // 方块立在台面（30mm 块半边长），#443 下沉半个边长即 z 被置 0
  // pointerdown：记录抓取偏移 + 按下时的 z
  const session = createDragSession("block", 0.1, 0.2, 0.0, 0.0, INITIAL_Z);
  assert.equal(session.z, INITIAL_Z);
  // pointermove×N：每次预览位置 z 都保持初始值（回归核心：不得被置 0）
  const moves = [
    [0.02, 0.03],
    [-0.1, 0.25],
    [0.3, -0.15],
    [0.12, 0.33],
  ];
  for (const [px, py] of moves) {
    const center = dragMove(session, px, py);
    assert.equal(center.z, INITIAL_Z, `z 被改动: pointer=(${px}, ${py})`);
  }
  // pointerup：落点 = 松手点 + 偏移，z 仍为初始值（回传只消费 x/y）
  const up = dragPreviewCenter(moves.at(-1)[0], moves.at(-1)[1], session.offset);
  assert.equal(up.z, undefined); // 落点换算只关心 x/y，z 由视图重摆
  assertApprox(up.x, moves.at(-1)[0] + 0.1);
  assertApprox(up.y, moves.at(-1)[1] + 0.2);
});

test("托盘/任务卡 z 语义不因抽层改变：拖拽会话 z 原样透传", () => {
  // 托盘组按下时 z（trayBoard 局部系）= 0、任务卡 CARD_Z=0.001 语义与 #443 修复合入前一致
  for (const [kind, z] of [
    ["tray", 0.0],
    ["card", 0.001],
  ]) {
    const session = createDragSession(kind, 0.0, 0.0, 0.0, 0.0, z);
    assert.equal(dragMove(session, 0.2, 0.1).z, z);
  }
});

// ---------- 松手提交换算（#441，submitLocal） ----------

test("submitLocal：工作台 yaw = 0 时为纯平移", () => {
  const workbench = { x: 0.3, y: -0.2, yaw: 0.0 };
  const local = submitLocal(workbench, { x: 0.5, y: 0.1 });
  // 浮点容差（0.5 − 0.2 = 0.30000000000000004 属正常浮点行为）
  assert.ok(Math.abs(local.x - 0.2) < 1e-12);
  assert.ok(Math.abs(local.y - 0.3) < 1e-12);
});

test("submitLocal：工作台 yaw ≠ 0 做 yaw 平面刚体变换（与 SimWorld.base_to_table 一致）", () => {
  const yaw = Math.PI / 4;
  const workbench = { x: 0.3, y: -0.2, yaw };
  const basePoint = { x: 0.5, y: 0.1 };
  const local = submitLocal(workbench, basePoint);
  // 手推：dx = 0.2, dy = 0.3；yaw=π/4 时 c=s=√2/2
  const c = Math.cos(yaw);
  const s = Math.sin(yaw);
  const dx = basePoint.x - workbench.x;
  const dy = basePoint.y - workbench.y;
  assert.ok(Math.abs(local.x - (c * dx + s * dy)) < 1e-12);
  assert.ok(Math.abs(local.y - (-s * dx + c * dy)) < 1e-12);
  assert.ok(Math.abs(local.x - 0.3535533905932738) < 1e-9);
  assert.ok(Math.abs(local.y - 0.07071067811865475) < 1e-9);
});

test("submitLocal：只换算 x/y，对象 yaw 由调用方原样保留（不进入换算）", () => {
  const workbench = { x: 0.1, y: 0.1, yaw: 0.5 };
  const local = submitLocal(workbench, { x: 0.2, y: 0.2 });
  // 返回体只有 x/y 两个字段，yaw 保留是调用方（app.js）透传 block.yaw 的职责
  assert.deepEqual(Object.keys(local).sort(), ["x", "y"]);
});

// ---------- 冻结/epoch 作废语义（issue #437） ----------

test("shouldApplyPoll：force 强制应用（写回后拉最新视图）", () => {
  assert.equal(shouldApplyPoll({ epoch: 1, currentEpoch: 2, frozen: true, force: true }), true);
  assert.equal(shouldApplyPoll({ epoch: 2, currentEpoch: 2, frozen: true, force: true }), true);
});

test("shouldApplyPoll：冻结期间不应用（防闪动）", () => {
  assert.equal(shouldApplyPoll({ epoch: 2, currentEpoch: 2, frozen: true }), false);
});

test("shouldApplyPoll：解冻后 epoch 不一致的在途轮询作废（防旧视图覆盖新状态）", () => {
  assert.equal(shouldApplyPoll({ epoch: 1, currentEpoch: 2, frozen: false }), false);
});

test("shouldApplyPoll：解冻后 epoch 一致才应用（正常轮询）", () => {
  assert.equal(shouldApplyPoll({ epoch: 2, currentEpoch: 2, frozen: false }), true);
});

test("shouldFinalizeDrag：单拖拽路径 epoch 未变，提交收尾照常（issue #1107 回归）", () => {
  // 提交 A 全程无嵌套拖拽插入：tail 恢复时 epoch 仍等于提交起点值 → 强制应用 + 解冻
  assert.equal(shouldFinalizeDrag({ epochAtSubmit: 2, currentEpoch: 2 }), true);
});

test("shouldFinalizeDrag：提交 await 期间插入新拖拽（epoch 已变），旧提交不得收尾（issue #1107）", () => {
  // 提交 A 的 await 窗口内 B 的 pointerdown 已递增 epoch（2 → 3），B 冻结保护在生效：
  // A 的 tail 若照旧 force 应用/解冻会作废 B 的保护（#437 闪动回归），应判定不收尾
  const epochAtSubmit = 2; // A 提交开始时记下
  const currentEpoch = 3; // B 已插入，epoch 已变
  assert.equal(shouldFinalizeDrag({ epochAtSubmit, currentEpoch }), false);
  // 对比：B 冻结期间普通轮询被 shouldApplyPoll 拦下，但 force 会绕过——
  // 故必须在调用侧用 shouldFinalizeDrag 把 force 应用一并拦住
  assert.equal(shouldApplyPoll({ epoch: currentEpoch, currentEpoch, frozen: true }), false);
  assert.equal(shouldApplyPoll({ epoch: currentEpoch, currentEpoch, frozen: true, force: true }), true);
});

// ---------- 托盘拖拽"骑板方块"随动预览（issue #549） ----------

// 构造面板视图 mock：托盘局部位姿（工作台局部系）+ 工作台/托盘 yaw 已知，托盘 pose3d
// 由局部位姿经 yaw 平面刚体变换换算到基系（与 SimWorld.table_to_base 同型）。几何尺寸
// 与实体常量一致（Plate 297×210×2.6mm → 半宽 0.1485/半高 0.105/厚 0.0026，
// 方块顶面边 30mm × 高 16mm，2026-09-27 实测口径）。
function mockTrayView(trayLocal, { wbYaw = 0, trayYaw = 0, wb = { x: 0, y: 0 } } = {}) {
  const c = Math.cos(wbYaw);
  const s = Math.sin(wbYaw);
  const yawBase = trayYaw + wbYaw; // table_yaw_to_base：基系朝向 = 局部 yaw + 工作台 yaw
  return {
    workbench: { x: wb.x, y: wb.y, yaw: wbYaw, locked: true },
    tray: {
      x: trayLocal.x,
      y: trayLocal.y,
      yaw: trayYaw,
      pose3d: {
        x: wb.x + c * trayLocal.x - s * trayLocal.y,
        y: wb.y + s * trayLocal.x + c * trayLocal.y,
        z: 0.0013,
        qw: Math.cos(yawBase / 2),
        qx: 0,
        qy: 0,
        qz: Math.sin(yawBase / 2),
      },
    },
    blocks: [],
    geometry: {
      plate_half_x: 0.1485,
      plate_half_y: 0.105,
      plate_thickness: 0.0026,
    },
  };
}

test("骑板判定：板上直立方块算骑板，偏移 = 中心相对托盘中心的基系偏移", () => {
  const view = mockTrayView({ x: 0.2, y: 0.1 });
  view.blocks = [
    // 板上直立方块：中心 z = 板厚 0.0026 + 半高 0.008 = 0.0106（③ 满足），
    // 托盘局部 (0.05, 0.03)（② 满足），state on_table（① 满足）
    { color: "red", state: "on_table", pose3d: { x: 0.25, y: 0.13, z: 0.0106 }, edge: 0.03, height: 0.016 },
  ];
  const riders = trayRiderOffsets(view);
  assert.deepEqual(Object.keys(riders), ["red"]);
  assertApprox(riders.red.dx, 0.05);
  assertApprox(riders.red.dy, 0.03);
});

test("骑板判定：板面躺倒方块（中心 z 与直立同高）同样算骑板", () => {
  const view = mockTrayView({ x: 0.2, y: 0.1 });
  view.blocks = [
    // 中心 z 与直立同高的方块（mock 只检 z 贴板面；翻倒块为预览近似，服务端
    // 权威）；托盘局部 (-0.06, 0.04)（② 满足）
    { color: "blue", state: "on_table", pose3d: { x: 0.14, y: 0.14, z: 0.0106 }, edge: 0.03, height: 0.016 },
  ];
  const riders = trayRiderOffsets(view);
  assert.deepEqual(Object.keys(riders), ["blue"]);
  assertApprox(riders.blue.dx, -0.06);
  assertApprox(riders.blue.dy, 0.04);
});

test("骑板判定：台面上方块（中心 z 贴台面非贴板面）不算骑板", () => {
  const view = mockTrayView({ x: 0.2, y: 0.1 });
  view.blocks = [
    // XY 在板矩形内，但中心 z = 0.008 = 半高（贴台面，比板面 restZ 低板厚 0.0026），
    // ③ 不满足（板厚 2.6mm ≫ 1e-3 容差——「别误收台面方块」的边界约束）
    { color: "red", state: "on_table", pose3d: { x: 0.25, y: 0.13, z: 0.008 }, edge: 0.03, height: 0.016 },
  ];
  assert.deepEqual(trayRiderOffsets(view), {});
});

test("骑板判定：z 容差 1e-3 内仍算骑板（镜像后端 TRAY_RIDE_Z_TOL=1e-3）", () => {
  const view = mockTrayView({ x: 0.2, y: 0.1 });
  view.blocks = [
    // restZ = 0.0026 + 0.008 = 0.0106；yellow 中心 z 离板 0.6mm ≤ 1e-3 判骑板；
    // orange 中心 z 离板 1.5mm > 1e-3，不判骑板
    { color: "yellow", state: "on_table", pose3d: { x: 0.25, y: 0.13, z: 0.0106 + 0.0006 }, edge: 0.03, height: 0.016 },
    { color: "orange", state: "on_table", pose3d: { x: 0.2, y: 0.13, z: 0.0106 + 0.0015 }, edge: 0.03, height: 0.016 },
  ];
  const riders = trayRiderOffsets(view);
  assert.deepEqual(Object.keys(riders).sort(), ["yellow"]);
});

test("骑板判定：gripped 方块不算骑板（即使位置与高度都满足）", () => {
  const view = mockTrayView({ x: 0.2, y: 0.1 });
  view.blocks = [
    // 位置/高度满足 ②③，但 state = gripped（① 不满足：被吸着不应跟拖）
    { color: "red", state: "gripped", pose3d: { x: 0.25, y: 0.13, z: 0.0106 }, edge: 0.03, height: 0.016 },
  ];
  assert.deepEqual(trayRiderOffsets(view), {});
});

test("骑板判定：中心在板矩形外的方块不算骑板（|tx| 超半宽）", () => {
  const view = mockTrayView({ x: 0.2, y: 0.1 });
  view.blocks = [
    // 托盘局部 (0.16, 0)：0.16 > plate_half_x 0.1485，② 不满足
    { color: "green", state: "on_table", pose3d: { x: 0.36, y: 0.1, z: 0.0106 }, edge: 0.03, height: 0.016 },
  ];
  assert.deepEqual(trayRiderOffsets(view), {});
});

test("骑板判定：托盘带 yaw 时偏移 = 托盘局部差经 yaw 旋转换算到基系", () => {
  const wbYaw = 0.3;
  const trayYaw = 0.4;
  const view = mockTrayView({ x: 0.2, y: 0.1 }, { wbYaw, trayYaw });
  const yawBase = wbYaw + trayYaw; // 托盘基系朝向（tray.yaw + workbench.yaw）
  const c = Math.cos(yawBase);
  const s = Math.sin(yawBase);
  // 骑板方块放托盘局部 (0.05, 0.03)：基系位置 = 托盘基系 + R(yawBase)·(0.05, 0.03)
  const lx = 0.05;
  const ly = 0.03;
  view.blocks = [
    {
      color: "purple",
      state: "on_table",
      edge: 0.03,
      height: 0.016,
      pose3d: {
        x: view.tray.pose3d.x + c * lx - s * ly,
        y: view.tray.pose3d.y + s * lx + c * ly,
        z: 0.0106,
      },
    },
  ];
  const riders = trayRiderOffsets(view);
  assert.deepEqual(Object.keys(riders), ["purple"]);
  // 期望偏移 = R(yawBase)·(lx, ly)（由托盘局部差经 yaw 旋转得到基系偏移）
  assertApprox(riders.purple.dx, c * lx - s * ly, 1e-9);
  assertApprox(riders.purple.dy, s * lx + c * ly, 1e-9);
});

// ---------- 方块高度调参纯逻辑（#1422：逐块高度可调） ----------

test("高度调参载荷：毫米 → 米（契约 POST /api/blocks/height）", () => {
  assert.deepEqual(blockHeightRequest("red", 45), { color: "red", height: 0.045 });
  assert.deepEqual(blockHeightRequest("cyan", 24.5), { color: "cyan", height: 0.0245 });
});

test("高度回显铺平：响应（米）→ 每色毫米（键序 = 世界块序原样透传）", () => {
  const flat = flattenBlockHeightsResponse({
    heights: { red: 0.026, orange: 0.027, cyan: 0.024, brown: 0.032 },
  });
  assert.deepEqual(flat, { red: 26, orange: 27, cyan: 24, brown: 32 });
});

test("高度 UI 约束与服务端量程同口径（10~60mm，步进 1mm）", () => {
  assert.equal(BLOCK_HEIGHT_UI.minMm, 10);
  assert.equal(BLOCK_HEIGHT_UI.maxMm, 60);
  assert.equal(BLOCK_HEIGHT_UI.stepMm, 1);
});

test("骑板判定：自定义高度块 restZ = 板厚 + 半高（#1422），直立时按 height 判", () => {
  const view = mockTrayView({ x: 0.2, y: 0.1 });
  view.blocks = [
    // 自定义高度 0.04 的板上直立方块：中心 z = 板厚 0.0026 + 半高 0.02 = 0.0226（③ 满足）
    { color: "red", state: "on_table", pose3d: { x: 0.25, y: 0.13, z: 0.0226 }, edge: 0.03, height: 0.04 },
  ];
  const riders = trayRiderOffsets(view);
  assert.deepEqual(Object.keys(riders), ["red"]);
  assertApprox(riders.red.dx, 0.05);
  assertApprox(riders.red.dy, 0.03);
});
