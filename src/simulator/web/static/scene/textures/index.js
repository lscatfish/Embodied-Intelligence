// SPDX-License-Identifier: Apache-2.0
// scene/textures/index.js —— 程序纹理装配入口（纹理族注册表 + 共享缓存）。
//
// 分工：纹理族（paper 纸张 / steel 喷漆钢板）由材质档案的可选 `texture` 键声明
// （simulator_materials/*.json 仍是参数唯一数据源——档案说「我是纸」，本模块
// 负责「纸长什么样」）；纹理生成全部程序化、种子确定（prng.js），不入库位图
// 资产。方块本体/贴纸的细颗粒（grain）不经档案——固定内容在 entities.js 直挂。
//
// 模块纪律：不静态 import three（THREE 由宿主注入，同 materials.js 先例——
// node --test 可 import 本模块做注册表/纯逻辑单测，canvas 生成只在调用时发生）。

import { createGrainTexture } from "./grain.js";
import { createPaperRoughnessMap, createPaperTexture } from "./paper.js";
import { createSteelNormalMap, createSteelTexture } from "./steel.js";

// 纹理族注册表（唯一数据源）：族名 → 贴图集工厂（产 { map, roughnessMap?/normalMap? }，
// 键名即 three 材质槽位）。新增材质族 = 加一行注册 + 对应生成模块
const FAMILY_FACTORIES = {
  paper: (THREE) => ({ map: createPaperTexture(THREE), roughnessMap: createPaperRoughnessMap(THREE) }),
  steel: (THREE) => ({ map: createSteelTexture(THREE), normalMap: createSteelNormalMap(THREE) }),
};

/** 纹理族名清单（材质档案 `texture` 键的合法值，错误信息/测试共用）。 */
export const TEXTURE_FAMILIES = Object.keys(FAMILY_FACTORIES);

// 族纹理集缓存（生成一次性成本——2048² 逐像素噪声秒级——同族切换复用）
const familyCache = new Map();

/**
 * 按族名取贴图集（懒生成 + 缓存）。未知族名抛错（注册表唯一数据源，不静默
// 回落，与 materials.js/lighting 同纪律）。
 *
 * @param {string} family 纹理族名（TEXTURE_FAMILIES 键）
 * @param {object} THREE three 命名空间（宿主注入）
 * @returns {{ map: THREE.Texture, roughnessMap?: THREE.Texture, normalMap?: THREE.Texture }}
 */
export function surfaceMaps(family, THREE) {
  const factory = FAMILY_FACTORIES[family];
  if (!factory) {
    throw new Error(`未知纹理族: ${family}（可选：${TEXTURE_FAMILIES.join(" / ")}）`);
  }
  if (!familyCache.has(family)) {
    familyCache.set(family, factory(THREE));
  }
  return familyCache.get(family);
}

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
