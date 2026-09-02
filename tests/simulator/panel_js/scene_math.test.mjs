// SPDX-License-Identifier: Apache-2.0
// scene/camera_math.js 纯逻辑单测（issue #752）：相机矩阵组装数学。
//
// 渲染统一后 scene/ 纯逻辑部分（参数映射、矩阵组装）走 node 内置 test runner
// 单测（沿用 panel_logic 模式）——投影矩阵由 fx/fy/cx/cy/近远面组装，JS 不含
// 内参推导（#752 架构约束）。node 直接 import camera_math.js（不依赖 three/DOM）。
//
// 运行（仓库根目录）：
//   node --test "tests/simulator/panel_js/*.test.mjs"

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  FAR_PLANE_M,
  NEAR_PLANE_M,
  applyMatrix4,
  ndcToPixel,
  projectionMatrixFromIntrinsics,
} from "../../../src/simulator/web/static/scene/camera_math.js";

// 3072×2048、水平视场角 60°（与 render/camera.py CAMERA_* 同口径，独立 oracle）
const W = 3072;
const H = 2048;
const FX = W / 2 / Math.tan(Math.PI / 6);
const FY = FX;
const CX = W / 2;
const CY = H / 2;

function assertApprox(actual, expected, eps = 1e-6) {
  assert.ok(
    Math.abs(actual - expected) < eps,
    `期望 ${expected}，实际 ${actual}（容差 ${eps}）`
  );
}

test("投影矩阵把相机系点投成像素：与针孔公式一致", () => {
  const P = projectionMatrixFromIntrinsics({ fx: FX, fy: FY, cx: CX, cy: CY, width: W, height: H });
  // 相机系点：Z 为负（光轴朝 -Z）；three 相机系 y 向上 → 像素 v = cy - fy·y/(-z)
  // （NDC y 向上、图像 v 向下）。u = fx·x/(-z) + cx（x 向右）。
  const points = [
    [0, 0, -0.5],
    [0.3, -0.2, -0.5],
    [-0.4, 0.25, -0.7],
    [0.1, 0.05, -0.3],
    [0.2, -0.12, -0.4],
  ];
  for (const [X, Y, Z] of points) {
    const ndc = applyMatrix4(P, X, Y, Z);
    const [u, v] = ndcToPixel(ndc, W, H);
    assertApprox(u, (FX * X) / -Z + CX);
    assertApprox(v, CY - (FY * Y) / -Z);
  }
});

test("近/远裁剪面映射到 NDC z ∈ [-1, 1]（OpenGL 深度约定）", () => {
  const P = projectionMatrixFromIntrinsics({ fx: FX, fy: FY, cx: CX, cy: CY, width: W, height: H });
  // z = -near → z_ndc = -1；z = -far → z_ndc = +1
  assertApprox(applyMatrix4(P, 0, 0, -NEAR_PLANE_M)[2], -1);
  assertApprox(applyMatrix4(P, 0, 0, -FAR_PLANE_M)[2], 1);
  // 中间深度单调
  const mid = applyMatrix4(P, 0, 0, -(NEAR_PLANE_M + FAR_PLANE_M) / 2)[2];
  assert.ok(mid > -1 && mid < 1, `中间深度 z_ndc=${mid} 应在 (-1, 1)`);
});

test("视锥体边由内参反推：像素边界 u=0/W、v=0/H 对应 NDC ±1", () => {
  const P = projectionMatrixFromIntrinsics({ fx: FX, fy: FY, cx: CX, cy: CY, width: W, height: H });
  // 右边界像素 u=W → x_ndc = +1；左边界 u=0 → x_ndc = -1
  const xRight = ((W - CX) / FX) * NEAR_PLANE_M;
  const xLeft = -(CX / FX) * NEAR_PLANE_M;
  assertApprox(applyMatrix4(P, xRight, 0, -NEAR_PLANE_M)[0], 1);
  assertApprox(applyMatrix4(P, xLeft, 0, -NEAR_PLANE_M)[0], -1);
  // 下边界像素 v=H → y_ndc = -1；上边界 v=0 → y_ndc = +1（v 向下，NDC y 向上）
  const yBottom = -((H - CY) / FY) * NEAR_PLANE_M;
  const yTop = (CY / FY) * NEAR_PLANE_M;
  assertApprox(applyMatrix4(P, 0, yBottom, -NEAR_PLANE_M)[1], -1);
  assertApprox(applyMatrix4(P, 0, yTop, -NEAR_PLANE_M)[1], 1);
});

test("主点方向（光轴上的点）投在图像中心", () => {
  const P = projectionMatrixFromIntrinsics({ fx: FX, fy: FY, cx: CX, cy: CY, width: W, height: H });
  const [u, v] = ndcToPixel(applyMatrix4(P, 0, 0, -0.5), W, H);
  assertApprox(u, CX);
  assertApprox(v, CY);
});
