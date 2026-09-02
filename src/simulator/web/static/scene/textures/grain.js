// SPDX-License-Identifier: Apache-2.0
// scene/textures/grain.js —— 通用细颗粒纹理（方块白坯塑料/彩色贴纸的细微起伏）。
//
// 真机方块是 3D 打印/注塑白坯 + 顶面彩色贴面（参照图可见顶面细微丝纹与塑料
// 哑光颗粒）。纯色材质在高分辨率出图下太平滑是「一眼 CG」的主要来源之一——
// 本模块给方块本体/贴纸面提供近底色的细颗粒 albedo 扰动（幅度克制 ±1.5%，
// 不动检测色域）。

import { fbm } from "./prng.js";

/**
 * 细颗粒纹理（近白底 ±amount 乘性扰动，配合材质 color 相乘）。
 *
 * @param {object} THREE three 命名空间（宿主注入）
 * @param {{ size?: number, seed?: number, amount?: number, wavelengthPx?: number }} opts
 * @returns {THREE.CanvasTexture}
 */
export function createGrainTexture(THREE, { size = 512, seed = 41, amount = 0.03, wavelengthPx = 3 } = {}) {
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  const image = ctx.createImageData(size, size);
  const data = image.data;
  const scale = size / wavelengthPx;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const i = (y * size + x) * 4;
      const f = 1 + (fbm(x / scale, y / scale, seed, 2) - 0.5) * amount * 2;
      const v = Math.round(Math.min(1, Math.max(0, f)) * 255);
      data[i] = v;
      data[i + 1] = v;
      data[i + 2] = v;
      data[i + 3] = 255;
    }
  }
  ctx.putImageData(image, 0, 0);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.wrapS = THREE.RepeatWrapping;
  texture.wrapT = THREE.RepeatWrapping;
  return texture;
}
