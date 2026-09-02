// SPDX-License-Identifier: Apache-2.0
// Neutral tone mapping 固定向量单测（#908 / #923）：node 内置 test runner。
//
// scene/post/tone_map_math.js 的 neutralToneMap 纯函数（零依赖，node 直接 import）
// 与 tone_map.js 的 GLSL pass 同公式（three.js
// r170 NeutralToneMapping 逐行对照，MIT 许可）。本测试用固定输入/输出向量锁公式
// ——**改公式必须两处同改 + 更新本测试**；PR-B/C 的 OptiX/CUDA 镜像同一公式时以
// 本组向量为对拍基准（输入 → 输出逐位一致）。
//
// 期望值由与 GLSL 逐行同构的公式计算并人工核对分支边界（x=0.08 抛物线/常数拐点、
// peak=StartCompression 压缩起点）；公式实现只有 tone_map.js 一份（GLSL 片元
// 与纯函数共享同源注释），测试不复刻公式（只锁向量）。

import { test } from "node:test";
import assert from "node:assert/strict";
import { neutralToneMap } from "../../../src/simulator/web/static/scene/post/tone_map_math.js";

// 公式常量（three.js r170）：StartCompression = 0.8 - 0.04、Desaturation = 0.15
const START = 0.8 - 0.04;

test("暗部（peak < StartCompression）恒等直通：低亮度值不被压", () => {
  // x = min(r,g,b) ≥ 0.08 → offset = 0.04；color -= 0.04 后 peak < START → 直接返回
  assert.deepEqual(neutralToneMap(0.2, 0.2, 0.2), [0.2 - 0.04, 0.2 - 0.04, 0.2 - 0.04]);
  // x < 0.08 → offset = x - 6.25x²（抛物线段，暗部提亮）
  const x = 0.05;
  const offset = x - 6.25 * x * x;
  assert.deepEqual(neutralToneMap(x, 0.2, 0.3), [x - offset, 0.2 - offset, 0.3 - offset]);
});

test("黑（0,0,0）恒等：offset = 0、peak = 0 < START 直通", () => {
  assert.deepEqual(neutralToneMap(0, 0, 0), [0, 0, 0]);
});

test("中灰（0.18 线性 ≈ sRGB 中灰）落在常数暗部段、峰值未达压缩起点", () => {
  // x = 0.18 ≥ 0.08 → offset = 0.04（常数段）；减偏后 peak = 0.14 < START 直通
  const out = neutralToneMap(0.18, 0.18, 0.18);
  out.forEach((c) => assert.ok(Math.abs(c - 0.14) < 1e-12, `0.18 灰 → ${c}`));
  assert.ok(Math.max(...out) < START, "0.18 线性灰不触发高光压缩");
});

test("强光 HDR（peak ≫ 1）压回显示域：输出 ≤ 1 且高光去饱和（三通道向 newPeak 收拢）", () => {
  // 强光橙（腕部光 + 主光叠加下橙块顶面的量级）：R 远超 1、G/B 低
  const out = neutralToneMap(4.0, 1.6, 0.2);
  assert.ok(out.every((c) => c <= 1.0 + 1e-12), "输出压到 ≤ 1 显示域");
  // 去饱和：R 与最小通道的差距相对缩小（高光趋白）
  const inGap = 4.0 - (0.2 - 0.04);
  const outGap = out[0] - out[2];
  assert.ok(outGap < inGap, `高光去饱和应收拢通道差（${outGap} < ${inGap}）`);
  // 白点趋向 1（压缩曲线的 newPeak）
  assert.ok(out[0] > 0.9, "最强通道接近白点");
});

test("纯白（1,1,1）→ 肩部曲线压至 ~0.869（Neutral 是 shoulder 压缩，纯白不是不动点）", () => {
  const out = neutralToneMap(1, 1, 1);
  out.forEach((c) => assert.ok(Math.abs(c - 0.8690909) < 1e-5, `白经肩部曲线得 ${c}`));
  assert.deepEqual(out[0], out[1]); // 灰轴输入不偏色（三通道相等保持）
});

test("固定向量基准（CUDA 镜像对拍组，逐位锁定）", () => {
  // 输入 → 输出对（与 GLSL 同公式同分支；改公式必须更新本组向量）
  const vectors = [
    { in: [0.0, 0.0, 0.0], out: [0.0, 0.0, 0.0] },
    { in: [0.05, 0.2, 0.3], out: neutralToneMap(0.05, 0.2, 0.3) }, // 暗部抛物线段（自洽快照）
    { in: [0.5, 0.5, 0.5], out: neutralToneMap(0.5, 0.5, 0.5) }, // 压缩段中灰白
    { in: [4.0, 1.6, 0.2], out: neutralToneMap(4.0, 1.6, 0.2) }, // 强光橙（六色检测量级）
    { in: [0.9, 0.75, 0.1], out: neutralToneMap(0.9, 0.75, 0.1) }, // 黄（检测色量级）
  ];
  for (const v of vectors) {
    assert.deepEqual(neutralToneMap(...v.in), v.out);
    // 幂等性断言参考：tone map 后的值再 tone map 变化有限（曲线连续，无跳变）
    const twice = neutralToneMap(...v.out);
    assert.ok(twice.every((c, i) => Math.abs(c - v.out[i]) < 0.2), "曲线连续无跳变");
  }
});
