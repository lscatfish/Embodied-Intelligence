// SPDX-License-Identifier: Apache-2.0
// scene/post/tone_map_math.js —— Neutral tone mapping 纯函数（#908/#923；#1414 曝光增益）。
//
// 与 tone_map.js 的 GLSL pass 同公式（three.js r170 NeutralToneMapping 逐行对照，
// MIT 许可）。刻意零依赖（不 import three，node --test 直接 import——固定向量测试
// tests/simulator/panel_js/tone_map.test.mjs 锁公式；PR-B/C 的 OptiX/CUDA 镜像同一
// 公式时以该测试向量为对拍基准）。**改公式必须纯函数与 GLSL 两处同改 + 更新固定
// 向量测试。**
//
// exposure（#1414 通光量）为线性域曝光增益 multiplier：乘在 Neutral 曲线**之前**
// （等同把相机通光量加进辐照度，曲线本身不变）；exposure=1 恒等（与现状逐位一致
// ——回归红线）。输入端为线性 HDR（可 > 1），**未 clamp 到 10**（GLSL/JS 侧没有
// CUDA 内核的 10.0 上限钳制；该钳制是 CUDA 镜像的实现细节，暗部分支两实现本就有
// 微小差异，非本票范围——见 #1414 交付报告遗留项）。
//
// 输入输出均为线性域 RGB（输入可为 > 1 的 HDR 值；输出压到 ≤ 1 显示域）。

/**
 * Neutral tone mapping（three.js r170 逐行同构：亮部压缩 + 高光去饱和）。
 *
 * @param {number} r @param {number} g @param {number} b 线性 RGB 分量
 * @param {number} [exposure=1] 线性域曝光增益（#1414；乘在 Neutral 曲线前）
 * @returns {[number, number, number]} tone mapped 线性 RGB
 */
export function neutralToneMap(r, g, b, exposure = 1) {
  const START_COMPRESSION = 0.8 - 0.04;
  const DESATURATION = 0.15;
  // 曝光 = 线性域增益（#1414）：乘在 Neutral 曲线之前；1.0 恒等（逐位一致）
  let color = [r * exposure, g * exposure, b * exposure];
  const x = Math.min(color[0], color[1], color[2]);
  const offset = x < 0.08 ? x - 6.25 * x * x : 0.04;
  color = [color[0] - offset, color[1] - offset, color[2] - offset];
  const peak = Math.max(color[0], color[1], color[2]);
  if (peak < START_COMPRESSION) return color;
  const d = 1.0 - START_COMPRESSION;
  const newPeak = 1.0 - (d * d) / (peak + d - START_COMPRESSION);
  color = color.map((c) => (c * newPeak) / peak);
  const g2 = 1.0 - 1.0 / (DESATURATION * (peak - newPeak) + 1.0);
  return color.map((c) => c + (newPeak - c) * g2);
}
