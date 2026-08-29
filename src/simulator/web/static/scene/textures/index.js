// SPDX-License-Identifier: Apache-2.0
// scene/textures/index.js —— 方块 grain 与托盘 decal 的纹理装配入口。
//
// paper/steel 表面纹理由 Python 规范资源生成器提供；本模块不再生成表面纹理。
// 方块本体/贴纸的细颗粒（grain）与托盘 decal 仍是 WebGL 专属视觉层。
//
// 模块纪律：不静态 import three（THREE 由宿主注入，同 materials.js 先例——
// node --test 可 import 本模块做注册表/纯逻辑单测，canvas 生成只在调用时发生）。

import { createGrainTexture } from "./grain.js";

// 视觉层纹理缓存（同一场景实体共享实例）。
const familyCache = new Map();

/**
 * 方块细颗粒贴图（本体白坯/彩色贴纸共用一份——扰动近白，材质 color 承载颜色）。
 * 模块级单例缓存（六个方块 × 两部件共享同一纹理对象）。
 *
 * @param {object} THREE three 命名空间
 * @returns {{ map: THREE.Texture }}
 */
export function blockGrainMaps(THREE) {
  if (!familyCache.has("__block_grain__")) {
    familyCache.set("__block_grain__", { map: createGrainTexture(THREE) });
  }
  return familyCache.get("__block_grain__");
}
