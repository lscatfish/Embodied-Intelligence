// SPDX-License-Identifier: Apache-2.0
// scene/textures/prng.js —— 确定性伪随机与值噪声基元（全部程序纹理共用）。
//
// 纪律：仿真纹理必须确定性可复现（同种子同图，对齐 randomize_layout 的种子哲学）；
// 本模块不依赖 DOM/three，node --test 可直接单测（tests/simulator/panel_js/）。
//
// 值噪声实现 = 网格哈希 + 双线性平滑插值（smoothstep），fbm = 多倍频叠加。
// 不搞 Perlin 梯度噪声——纸张纤维/钢板橘皮这类「颗粒/斑驳」纹理用值噪声足够，
// 少一半哈希计算（2048² 画布逐像素求值，性能敏感）。

/** mulberry32 种子 PRNG：返回 [0,1) 均匀分布函数（确定性）。 */
export function mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** 整数格点哈希 → [0,1)（确定性，与调用序无关——逐像素噪声用哈希不用 PRNG 流）。 */
export function hash2i(x, y, seed) {
  let h = (x * 374761393 + y * 668265263 + seed * 2147483647) | 0;
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}

function smoothstep(t) {
  return t * t * (3 - 2 * t);
}

/** 值噪声：坐标 (x, y)（单位 = 格）→ [0,1] 平滑噪声。 */
export function valueNoise(x, y, seed) {
  const xi = Math.floor(x);
  const yi = Math.floor(y);
  const xf = x - xi;
  const yf = y - yi;
  const tl = hash2i(xi, yi, seed);
  const tr = hash2i(xi + 1, yi, seed);
  const bl = hash2i(xi, yi + 1, seed);
  const br = hash2i(xi + 1, yi + 1, seed);
  const u = smoothstep(xf);
  const v = smoothstep(yf);
  return tl + (tr - tl) * u + (bl - tl) * v + (tl - tr - bl + br) * u * v;
}

/** fbm 分形叠加：octaves 层倍频值噪声（每层频率 ×2、振幅 ×0.5），输出约 [0,1]。 */
export function fbm(x, y, seed, octaves) {
  let sum = 0;
  let amp = 0.5;
  let norm = 0;
  for (let i = 0; i < octaves; i++) {
    sum += amp * valueNoise(x, y, seed + i * 101);
    norm += amp;
    x *= 2;
    y *= 2;
    amp *= 0.5;
  }
  return sum / norm;
}
