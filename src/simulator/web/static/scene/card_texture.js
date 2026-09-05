// SPDX-License-Identifier: Apache-2.0
// scene/card_texture.js —— 任务卡贴图（#960 任务卡像素契约的 JS 侧消费端）。
//
// 两条职责严格分开：
// - CAPTURE 渲染路径：applyCardTextureUpdates 把 Python 随出图请求下发的
//   texture_updates（base64 RGB8 → THREE.DataTexture）写入页面持久纹理缓存
//   {slot: {fingerprint, texture}}，全量校验 payload refs（缓存缺失或指纹不匹配
//   → throw，绝不沿用旧卡面渲染），再把缓存纹理挂到卡网格——渲染真值唯一来源
//   是 Python CardTextureService 产出的规范化像素，出图页不再请求
//   /api/cards/{slot}/image（#960 删旁路）。
// - 面板 3D 观察窗路径：refreshPanelCardTexture 走 GET API 拉原始上传图（观感
//   路径，仅供面板观察窗/上传回显；无图回落 canvas 占位卡）。它不得被
//   renderCapture() 调用。
//
// three r137+ 已移除 RGBFormat（vendor 为 r185，只有 RGBAFormat）——RGB8 在此
// 展开 RGBA8（alpha=255）。DataTexture 的 flipY 不生效（WebGL 的
// UNPACK_FLIP_Y_WEBGL 只对 DOM 元素源有效），行序在填充时显式预翻转对齐
// TextureLoader 观感（数据首行 = 纹理顶部）；方向由 WebGL GPU 语义测试用
// VirtualCamera.project() oracle 锁定（#960）。

import * as THREE from "three";

// 页面持久纹理缓存：slot_index → {fingerprint, texture}（出图页生命周期内单例；
// applyCardTextureUpdates 是唯一写入口，renderCapture 经 applyCachedCardTextures 消费）
const cardTextureCache = new Map();

/**
 * 应用任务卡纹理增量 + 校验 refs + 挂网格（CAPTURE 出图前置步骤，#960）。
 *
 * @param {Record<number, {mesh: THREE.Mesh}> | null} cardMeshes 卡网格表
 *   （scene.entities.cardMeshes；首帧实体未建时传 null——只更新缓存与校验，
 *   renderCapture 在 applyView 建实体后经 applyCachedCardTextures 补挂）。
 * @param {Array<{slot_index: number, width: number, height: number, fingerprint: string, rgb_b64: string}>} updates
 *   Python 下发的纹理增量（fingerprint 变化的槽；内容不变时为空数组）。
 * @param {Array<{slot_index: number, width: number, height: number, fingerprint: string}> | null} refs
 *   payload.card_texture_refs——本帧渲染所需的全部纹理身份。
 * @param {object} THREE three 命名空间（依赖注入，node 单测传 fake）。
 * @throws {Error} refs 中任一槽在缓存缺失或 fingerprint 不匹配（不得沿用旧卡面）。
 */
export function applyCardTextureUpdates(cardMeshes, updates, refs, THREE) {
  for (const update of updates ?? []) {
    cacheCardTexture(update, THREE);
  }
  validateRefs(refs);
  if (cardMeshes) attachCachedCardTextures(cardMeshes, refs);
}

/**
 * 校验 refs 并把缓存纹理挂到卡网格（renderCapture 在 applyView 建好实体后调用，
 * 首帧/后续帧幂等——引用相同则零动作，不触发材质重编译）。
 *
 * @throws {Error} refs 校验失败（缓存缺失/指纹不匹配）。
 */
export function applyCachedCardTextures(cardMeshes, refs) {
  validateRefs(refs);
  attachCachedCardTextures(cardMeshes, refs ?? []);
}

function cacheCardTexture(update, THREE) {
  const previous = cardTextureCache.get(update.slot_index);
  if (previous && previous.fingerprint === update.fingerprint) {
    return; // 指纹未变（不应发生——renderer 只发增量），防御性幂等
  }
  const texture = dataTextureFromRgb8(update, THREE);
  cardTextureCache.set(update.slot_index, { fingerprint: update.fingerprint, texture });
  if (previous) previous.texture.dispose(); // 替换时释放旧纹理
}

function validateRefs(refs) {
  for (const ref of refs ?? []) {
    const cached = cardTextureCache.get(ref.slot_index);
    if (!cached) {
      throw new Error(`任务卡 ${ref.slot_index} 纹理缓存缺失（fingerprint ${ref.fingerprint}）`);
    }
    if (cached.fingerprint !== ref.fingerprint) {
      throw new Error(
        `任务卡 ${ref.slot_index} 纹理指纹不匹配：缓存 ${cached.fingerprint}，请求 ${ref.fingerprint}`
      );
    }
  }
}

function attachCachedCardTextures(cardMeshes, refs) {
  for (const ref of refs ?? []) {
    const entry = cardMeshes[ref.slot_index];
    const cached = cardTextureCache.get(ref.slot_index);
    if (!entry || !cached) continue;
    const material = entry.mesh.material;
    if (material.map === cached.texture) continue; // 幂等：已挂载零动作
    material.map = cached.texture;
    material.color.set(0xffffff); // 贴图承载颜色，材质底色让位
    material.needsUpdate = true;
  }
}

// RGB8（逐行紧密、数据首行 = 图像顶部）→ THREE.DataTexture（RGBA8、sRGB、
// 线性过滤、边缘 clamp；行序预翻转对齐 TextureLoader 的 flipY 语义）
function dataTextureFromRgb8(update, THREE) {
  const { width, height } = update;
  const rgb = base64ToBytes(update.rgb_b64);
  if (rgb.length !== width * height * 3) {
    throw new Error(`任务卡 ${update.slot_index} 像素长度不匹配：${rgb.length} ≠ ${width * height * 3}`);
  }
  const rgba = new Uint8Array(width * height * 4);
  for (let y = 0; y < height; y++) {
    const srcRow = height - 1 - y; // 预翻转：数据首行（顶部）落到 v=1
    for (let x = 0; x < width; x++) {
      const src = (srcRow * width + x) * 3;
      const dst = (y * width + x) * 4;
      rgba[dst] = rgb[src];
      rgba[dst + 1] = rgb[src + 1];
      rgba[dst + 2] = rgb[src + 2];
      rgba[dst + 3] = 255; // three r137+ 无 RGBFormat，RGB8 展开 RGBA8
    }
  }
  const texture = new THREE.DataTexture(rgba, width, height);
  texture.colorSpace = THREE.SRGBColorSpace; // 像素按 sRGB 样本解释（#960 契约）
  texture.format = THREE.RGBAFormat;
  texture.type = THREE.UnsignedByteType;
  texture.magFilter = THREE.LinearFilter;
  texture.minFilter = THREE.LinearFilter;
  texture.wrapS = THREE.ClampToEdgeWrapping;
  texture.wrapT = THREE.ClampToEdgeWrapping;
  texture.needsUpdate = true;
  return texture;
}

function base64ToBytes(b64) {
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

// ---------- 面板 3D 观察窗（观感路径，非渲染真值） ----------

// 占位卡贴图：白底黑框 + TASK n（面板观察窗无图时的显示；渲染真值路径的占位卡
// 在 Python CardTextureService 生成并随快照下发，与此互不复用）。
// 画布取 A5 竖版比例 212×300（与 Python 占位卡同口径，#1423）：卡网格按
// geometry.card_half_x/y 已是 A5 竖版，横版画布会在网格上拉伸变形。
export function placeholderCardTexture(slot) {
  const canvas = document.createElement("canvas");
  canvas.width = 212;
  canvas.height = 300;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#f5f5f5";
  ctx.fillRect(0, 0, 212, 300);
  ctx.strokeStyle = "#000";
  ctx.lineWidth = 4;
  ctx.strokeRect(4, 4, 204, 292);
  ctx.fillStyle = "#000";
  ctx.font = "bold 44px sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(`TASK ${slot}`, 106, 150);
  return new THREE.CanvasTexture(canvas);
}

// 面板观察窗单卡贴图刷新：拉面板 API 原始上传图（带时间戳防浏览器缓存），
// 失败/无图回落占位卡。仅供 controllers/drag_select.js（随机/重置/载入布局后
// 刷新观察窗），不得被 renderCapture() 调用（#960：CAPTURE 不走网络旁路）。
export async function refreshPanelCardTexture(slot, mesh) {
  const apply = (texture) => {
    const previous = mesh.material.map;
    mesh.material.map = texture;
    mesh.material.color.set(0xffffff);
    mesh.material.needsUpdate = true;
    if (previous && previous.dispose) previous.dispose();
  };
  try {
    const texture = await loadCardImage(`/api/cards/${slot}/image?t=${Date.now()}`);
    apply(texture);
  } catch {
    apply(placeholderCardTexture(slot));
  }
}

function loadCardImage(url) {
  return new Promise((resolve, reject) => {
    new THREE.TextureLoader().load(url, resolve, undefined, reject);
  });
}
