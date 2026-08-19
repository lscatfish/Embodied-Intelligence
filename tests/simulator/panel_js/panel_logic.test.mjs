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
  computeGrabOffset,
  createDragSession,
  dragMove,
  dragPreviewCenter,
  submitLocal,
  shouldApplyPoll,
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
  const INITIAL_Z = 0.015; // 方块立在台面（BLOCK_EDGE/2），#443 下沉半个边长即 z 被置 0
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
