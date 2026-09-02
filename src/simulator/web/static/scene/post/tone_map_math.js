// SPDX-License-Identifier: Apache-2.0
// scene/post/tone_map_math.js —— Neutral tone mapping 纯函数（#908/#923）。
//
// 与 tone_map.js 的 GLSL pass 同公式（three.js r170 NeutralToneMapping 逐行对照，
// MIT 许可）。刻意零依赖（不 import three，node --test 直接 import——固定向量测试
// tests/simulator/panel_js/tone_map.test.mjs 锁公式；PR-B/C 的 OptiX/CUDA 镜像同一
// 公式时以该测试向量为对拍基准）。**改公式必须纯函数与 GLSL 两处同改 + 更新固定
// 向量测试。**
//
// 输入输出均为线性域 RGB（输入可为 > 1 的 HDR 值；输出压到 ≤ 1 显示域）。

/**
 * Neutral tone mapping（three.js r170 逐行同构：亮部压缩 + 高光去饱和）。
 *
 * @param {number} r @param {number} g @param {number} b 线性 RGB 分量
 * @returns {[number, number, number]} tone mapped 线性 RGB
 */
export function neutralToneMap(r, g, b) {
  const START_COMPRESSION = 0.8 - 0.04;
  const DESATURATION = 0.15;
  let color = [r, g, b];
  const x = Math.min(r, g, b);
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
