// SPDX-License-Identifier: Apache-2.0
// scene/textures/steel.js —— 喷漆钢板程序纹理（桌面 painted_steel 档）。
//
// 真机工作台是灰绿色喷漆钢板（反伽马参照图边缘可见）：漆面特征 = 橘皮纹
// （喷涂固化形成的微米级起伏，迎光呈细密麻点高光）+ 轻微喷点不均。
// 建模：fbm 高场 → Sobel 梯度转法线图（normalMap，橘皮立体质感全部来自法线扰动，
// albedo 保持干净）+ albedo 细斑点（±2%）。
//
// 确定性：prng.js 种子驱动。

import { fbm } from "./prng.js";

/**
 * 喷漆钢板 albedo 纹理（近底色细斑点）。
 * @param {object} THREE three 命名空间（宿主注入）
 * @param {{ size?: number, seed?: number }} opts
 */
export function createSteelTexture(THREE, { size = 1024, seed = 21 } = {}) {
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  const image = ctx.createImageData(size, size);
  const data = image.data;
  const scale = size / 48; // 喷点波长 ~48px
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const i = (y * size + x) * 4;
      const f = 1 + (fbm(x / scale, y / scale, seed, 3) - 0.5) * 0.04;
      const v = Math.round(255 * f);
      data[i] = v;
      data[i + 1] = v;
      data[i + 2] = v;
      data[i + 3] = 255;
    }
  }
  ctx.putImageData(image, 0, 0);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 4;
  return texture;
}

/**
 * 橘皮纹法线图（normalMap）：fbm 高场 → 中心差分梯度 → 切空间法线。
 * 强度 strength 控制起伏感（喷漆橘皮是微起伏，法线扰动宁小勿大）。
 */
export function createSteelNormalMap(THREE, { size = 1024, seed = 22, strength = 0.18 } = {}) {
  // 先算高场（橘皮泡点：高频 fbm——1024 画布覆盖 0.9m 台面，2.5px 波长 ≈ 2.2mm
  // 泡径，喷漆橘皮的真实量级；泡大了会像锤纹钣金）
  const height = new Float32Array(size * size);
  const scale = size / 2.5;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      height[y * size + x] = fbm(x / scale, y / scale, seed, 3);
    }
  }
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  const image = ctx.createImageData(size, size);
  const data = image.data;
  const at = (x, y) => height[((y + size) % size) * size + ((x + size) % size)];
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const i = (y * size + x) * 4;
      const dx = (at(x + 1, y) - at(x - 1, y)) * strength;
      const dy = (at(x, y + 1) - at(x, y - 1)) * strength;
      const invLen = 1 / Math.hypot(dx, dy, 1);
      data[i] = Math.round(((-dx * invLen) * 0.5 + 0.5) * 255); // 切空间 X
      data[i + 1] = Math.round(((dy * invLen) * 0.5 + 0.5) * 255); // 切空间 Y（three 默认 +Y 向上）
      data[i + 2] = Math.round((invLen * 0.5 + 0.5) * 255); // Z
      data[i + 3] = 255;
    }
  }
  ctx.putImageData(image, 0, 0);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.NoColorSpace;
  texture.wrapS = THREE.RepeatWrapping;
  texture.wrapT = THREE.RepeatWrapping;
  return texture;
}
