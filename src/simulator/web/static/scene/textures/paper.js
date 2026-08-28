// SPDX-License-Identifier: Apache-2.0
// scene/textures/paper.js —— 纸张程序纹理（白纸铺面 / 托盘 A4 纸共用族）。
//
// 对照真机反伽马参照图（data/benchmark_photos/degamma/ 00_20260801114212066）的
// 纸面特征建模：
// - 纤维颗粒：高频细噪声（纸纤维/扫描颗粒感），幅度 ±2% 灰度；
// - 低频斑驳：大字距 fbm（纸浆厚薄不均/环境反光不均），幅度 ±4%；
// - 零星浅渍：少量低透明度椭圆斑（参照图上的浅灰渍/使用痕迹），alpha ≤ 0.05，
//   刻意克制——默认场景「好识别」红线优先（六色检测色域不受纸面纹理影响量级）。
//
// 产出为 CanvasTexture（sRGB albedo 用途）；粗糙度微扰图（roughnessMap）让纸面
// 在面积光下出现参照图那种「局部缎面反光」的不均匀高光。
//
// 确定性：全部噪声/撒点由 prng.js 种子驱动，同种子同图。

import { fbm, mulberry32 } from "./prng.js";

/**
 * 纸面 albedo 扰动纹理（近白底 + 颗粒 + 斑驳 + 浅渍）。
 *
 * @param {object} THREE three 命名空间（宿主注入，本族模块不静态 import three）
 * @param {{ size?: number, seed?: number, base?: string }} opts
 *   size 画布边长（默认 2048，台面 0.9m ≈ 0.44mm/px）；seed 噪声种子；
 *   base 底色（材质 baseColor 会再乘上来——本纹理只做近白扰动，不承载颜色）
 * @returns {THREE.CanvasTexture}
 */
export function createPaperTexture(THREE, { size = 2048, seed = 7, base = "#ffffff" } = {}) {
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = base;
  ctx.fillRect(0, 0, size, size);

  // 颗粒 + 斑驳：逐像素 fbm 合成（ImageData 直写）
  const image = ctx.getImageData(0, 0, size, size);
  const data = image.data;
  const grainScale = size / 3; // 高频纤维颗粒：~3px 波长
  const mottleScale = size / 28; // 低频斑驳：~28px 波长（2048 画布 ≈ 12mm 斑驳团，真机纸面量级）
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const i = (y * size + x) * 4;
      const grain = fbm(x / grainScale, y / grainScale, seed, 2) - 0.5; // ±0.5
      const mottle = fbm(x / mottleScale, y / mottleScale, seed + 31, 4) - 0.5;
      // 颗粒 ±2%、斑驳 ±2.5%（亮度乘性扰动，克制——参照图纸面起伏很浅）
      const f = 1 + grain * 0.04 + mottle * 0.05;
      data[i] = Math.min(255, data[i] * f);
      data[i + 1] = Math.min(255, data[i + 1] * f);
      data[i + 2] = Math.min(255, data[i + 2] * f);
    }
  }
  ctx.putImageData(image, 0, 0);

  // 零星浅渍（低透明度椭圆，数量随面积定）
  const rand = mulberry32(seed + 77);
  const stains = Math.round(size / 128);
  for (let s = 0; s < stains; s++) {
    const cx = rand() * size;
    const cy = rand() * size;
    const rx = (0.01 + rand() * 0.05) * size;
    const ry = rx * (0.4 + rand() * 0.6);
    const alpha = 0.02 + rand() * 0.03;
    const grad = ctx.createRadialGradient(cx, cy, 0, cx, cy, Math.max(rx, ry));
    grad.addColorStop(0, `rgba(120, 118, 112, ${alpha})`);
    grad.addColorStop(1, "rgba(120, 118, 112, 0)");
    ctx.save();
    ctx.translate(cx, cy);
    ctx.scale(1, ry / rx);
    ctx.translate(-cx, -cy);
    ctx.fillStyle = grad;
    ctx.fillRect(cx - rx * 2, cy - rx * 2, rx * 4, rx * 4);
    ctx.restore();
  }

  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 4;
  return texture;
}

/**
 * 纸面粗糙度扰动图（roughnessMap）：基准 0.7（半哑光——真机白纸在腕部灯下有成
 * 片缎面反光，参照图方块周围的光晕即此）± 0.12 低频扰动——斑驳区略低粗糙度
 * （纸面压实处更滑），高光是「不均匀的一片」而非均匀镜面。线性数据纹理（非 sRGB）。
 */
export function createPaperRoughnessMap(THREE, { size = 1024, seed = 8, base = 0.7 } = {}) {
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  const image = ctx.createImageData(size, size);
  const data = image.data;
  const scale = size / 64;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const i = (y * size + x) * 4;
      const r = base + (fbm(x / scale, y / scale, seed, 3) - 0.5) * 0.24;
      const v = Math.round(Math.min(1, Math.max(0, r)) * 255);
      data[i] = v;
      data[i + 1] = v;
      data[i + 2] = v;
      data[i + 3] = 255;
    }
  }
  ctx.putImageData(image, 0, 0);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.NoColorSpace;
  return texture;
}
