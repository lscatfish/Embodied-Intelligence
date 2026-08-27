// SPDX-License-Identifier: Apache-2.0
// scene/card_texture.js —— 任务卡贴图（现 app.js placeholderCardTexture /
// refreshCardTexture 逻辑迁入，issue #752）。面板页与出图页共用：占位卡观感对齐
// 原 renderer.py，图片源 = 面板 API /api/cards/{slot}/image（出图页与面板同源，
// capture.html 由面板静态托管）。读图失败/无图用占位卡，不抛错（渲染观感路径）。

import * as THREE from "three";

// 占位卡贴图：白底黑框 + TASK n（对齐 renderer.py 的占位卡观感）
export function placeholderCardTexture(slot) {
  const canvas = document.createElement("canvas");
  canvas.width = 240;
  canvas.height = 180;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#f5f5f5";
  ctx.fillRect(0, 0, 240, 180);
  ctx.strokeStyle = "#000";
  ctx.lineWidth = 4;
  ctx.strokeRect(4, 4, 232, 172);
  ctx.fillStyle = "#000";
  ctx.font = "bold 44px sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(`TASK ${slot}`, 120, 90);
  return new THREE.CanvasTexture(canvas);
}

// 单卡贴图刷新：拉面板 API 最新图（带时间戳防浏览器缓存，与面板轮询同款做法），
// 失败/无图回落占位卡。出图页每次渲染前调用保证拍到最新上传的任务卡内容。
export async function refreshCardTexture(slot, mesh) {
  const apply = (texture) => {
    mesh.material.map = texture;
    mesh.material.color.set(0xffffff);
    mesh.material.needsUpdate = true;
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
