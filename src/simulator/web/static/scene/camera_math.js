// SPDX-License-Identifier: Apache-2.0
// scene/camera_math.js —— 相机矩阵纯逻辑（不依赖 three.js / DOM，node 单测覆盖）。
//
// 仿真渲染统一（issue #752）：WebGL 路径的相机矩阵由 Python 侧给出，JS 只做组装，
// 不含任何内参推导（fx/fy/cx/cy 从出图请求直传，view_matrix 由 CameraView 在
// Python 组装，见 render/webgl/protocol.py）。本模块是「参数 → three 矩阵元素」的
// 映射，承载投影矩阵组装数学（OpenGL 惯例，列主序 16 元数组，与 three.Matrix4
// elements 布局一致）。
//
// 坐标约定（docs/design/coordinate-system.md）：three 相机右手系、光轴朝 -Z；
// 像素 (u, v) 原点左上、u 右 v 下；NDC z ∈ [-1, 1]。近/远裁剪面是渲染参数，
// 不在 Python↔JS 契约里（#752 CapturePayload 无此字段），固定在本模块。

// 近裁剪面（米）：对齐 render/camera.py 的 NEAR_PLANE_M
export const NEAR_PLANE_M = 0.01;
// 远裁剪面（米）：工作半径 0.8865m 内全部场景远小于此值，取宽松余量
export const FAR_PLANE_M = 10.0;

/**
 * 由针孔内参组装 OpenGL 投影矩阵（列主序 elements，可直接 `Matrix4.fromArray`）。
 *
 * 视锥体边由内参反推：left/right = ∓cx/fx·near，top/bottom = ±cy/fy·near——
 * 这是「组装」而非「推导」：焦距/主点全部来自出图请求，JS 不重新求解。
 *
 * @param {{fx: number, fy: number, cx: number, cy: number, width: number,
 *          height: number, near?: number, far?: number}} params
 * @returns {number[]} 16 元列主序投影矩阵
 */
export function projectionMatrixFromIntrinsics({ fx, fy, cx, cy, width, height, near = NEAR_PLANE_M, far = FAR_PLANE_M }) {
  const left = -(cx / fx) * near;
  const right = ((width - cx) / fx) * near;
  const top = (cy / fy) * near;
  const bottom = -((height - cy) / fy) * near;
  // 标准 OpenGL 透视投影（three.Matrix4.makePerspective 同一布局，列主序）：
  //   [ 2n/(r-l)   0         (r+l)/(r-l)  0      ]
  //   [ 0          2n/(t-b)   (t+b)/(t-b)  0      ]
  //   [ 0          0          -(f+n)/(f-n) -2fn/(f-n) ]
  //   [ 0          0          -1           0      ]
  const n = near;
  const f = far;
  return [
    (2 * n) / (right - left), 0, 0, 0,
    0, (2 * n) / (top - bottom), 0, 0,
    (right + left) / (right - left), (top + bottom) / (top - bottom), -(f + n) / (f - n), -1,
    0, 0, (-2 * f * n) / (f - n), 0,
  ];
}

/**
 * 应用 4×4 列主序矩阵到齐次点（纯数学，供测试/矩阵验证用；渲染路径用 three）。
 *
 * @param {number[]} elements 16 元列主序矩阵
 * @param {number} x
 * @param {number} y
 * @param {number} z
 * @returns {[number, number, number]} 齐次除法后的 NDC 坐标
 */
export function applyMatrix4(elements, x, y, z) {
  const clipX = elements[0] * x + elements[4] * y + elements[8] * z + elements[12];
  const clipY = elements[1] * x + elements[5] * y + elements[9] * z + elements[13];
  const clipZ = elements[2] * x + elements[6] * y + elements[10] * z + elements[14];
  const clipW = elements[3] * x + elements[7] * y + elements[11] * z + elements[15];
  return [clipX / clipW, clipY / clipW, clipZ / clipW];
}

/**
 * NDC → 像素（u 右 v 下；NDC y 向上，像素 v 向下故取反）。
 *
 * @param {[number, number, number]} ndc
 * @param {number} width
 * @param {number} height
 * @returns {[number, number]} 像素 (u, v)
 */
export function ndcToPixel([ndcX, ndcY], width, height) {
  return [((ndcX + 1) / 2) * width, ((1 - ndcY) / 2) * height];
}
