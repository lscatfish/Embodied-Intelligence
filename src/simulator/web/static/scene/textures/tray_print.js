// SPDX-License-Identifier: Apache-2.0
// scene/textures/tray_print.js —— 托盘板打印纹（槽位同心方环 decal）。
//
// 真机托盘 = A4 打印纸（反伽马参照图 00_20260801114003343 / …114303647）：每个槽位
// 中心印彩色方块（仿真里由 slotMeshes 槽色块承担，不在本模块），外围一圈同心细方环
// （套准/对焦十字纹样的方形版，黑色油墨 20 层嵌套）。本模块生成「透明底 + 黑环」
// 的 decal 贴图平面，贴在托盘板顶面上方 0.8mm——
//
// - 透明底让材质档案切换（#752 PR-3，tray_board 档换纸）后纸面基底仍是档案材质，
//   打印纹独立于材质存续（印刷内容 ≠ 纸面参数）；
// - 版式数学（槽位局部坐标提取经 scene/coords.js 唯一实现 + 环矩形清单）是纯函数
//   trayRingLayout，node 单测覆盖；canvas 栅格化只做描边，零业务逻辑。
//
// 环组版式（#1347，任务书「每条线间隔为 1mm」+ 真机打印件实测定参，参照图
// tests/embodied_agent/data/pack4_task2/photos/00_20260801113939064.jpg，标尺
// 9.57px/mm）：20 条细线、线中心距色块外缘 0.5mm 起每 1mm 一条（最外线距外缘
// 19.5mm）、环与色块同为严格正方形；油墨近黑微透明（alpha 0.7，打印墨迹不遮死
// 纸纹）。线宽自 #1350 起为**面板可调运行值**（默认 0.2mm、范围 0.1~0.6mm，
// 权威值 = 服务端 RenderState，经 CapturePayload / 面板 API 下发），本模块只保留
// 缺省常量。OptiX 出图路径的几何镜像在 render/optix/params.py（固定版式常量由
// test_params.py 锁同步——改本文件版式参数必须同步改它）。

import { trayLocalPoint } from "../coords.js";

// 版式参数（唯一调参点；绝对量纲，米——任务书 1mm 间隔是物理规格，不随槽尺寸缩放）
export const RING_COUNT = 20; // 嵌套层数（真机打印件实测 20 条）
export const RING_FIRST_OFFSET = 0.0005; // 首线中心距槽色块外缘（0.5mm）
export const RING_SPACING = 0.001; // 线间隔 1mm（任务书规格）
// 默认油墨线宽 0.2mm（#1350 面板可调，owner 裁决 2026-09-05；旧默认 0.4mm 来自
// 真机实测半峰宽 0.31~0.52mm，实拍清晰度有限口径有误差）。与服务端
// config/mount.py DEFAULT_TRAY_LINE_WIDTH_M 同源（test_params.py 锁一致）
export const DEFAULT_RING_LINE_WIDTH = 0.0002;
export const RING_LINE_ALPHA = 0.7; // 油墨不透明度（打印墨迹是灰黑不是死黑）

/**
 * 环组版式（纯函数）：视图托盘段 → 托盘局部系环矩形清单。
 *
 * @param {object} view world.panel_view()（tray.slots 工作台局部系坐标 + tray 位姿）
 * @param {object} geometry panel_view.geometry（plate_half_x/y、slot_patch_half）
 * @returns {{ slots: Array<{x: number, y: number}>, rings: number[], plateHalfX: number,
 *   plateHalfY: number }} slots/环半宽清单（托盘局部系，米）
 */
export function trayRingLayout(view, geometry) {
  const { tray } = view;
  // 槽位工作台局部系坐标 → 托盘局部系（coords.js 唯一实现，applyView 槽色块同调）
  const slots = tray.slots.map((slot) => trayLocalPoint(tray, slot.x, slot.y));
  // 环中心半宽清单：槽色块外缘（slot_patch_half）+ 首线偏移 + i×线间隔
  const rings = Array.from(
    { length: RING_COUNT },
    (_, i) => geometry.slot_patch_half + RING_FIRST_OFFSET + i * RING_SPACING
  );
  return { slots, rings, plateHalfX: geometry.plate_half_x, plateHalfY: geometry.plate_half_y };
}

/**
 * 构建打印纹 decal 网格（透明底 canvas + 同心方环描边），挂入托盘组。
 * 线宽按像素密度折算：画布 4096 边对应板宽 2×plateHalfX（297mm ≈ 13.8px/mm，
 * 默认 0.2mm 线宽 ≈ 2.8px 正常栅格化；#1350 前画布 2048（6.9px/mm），0.2mm
 * 折算仅 1.4px 会触发 2px 保底、实际渲染成 ~0.29mm 等效线宽，规格失真）。
 *
 * @param {object} THREE three 命名空间
 * @param {object} view world.panel_view()
 * @param {object} geometry panel_view.geometry
 * @param {THREE.Group} trayGroup 托盘组（decal 挂为其子对象，随托盘位姿）
 * @param {number} [lineWidthM] 油墨线宽（米；缺省 = DEFAULT_RING_LINE_WIDTH）
 * @returns {THREE.Mesh}
 */
export function buildTrayPrintDecal(THREE, view, geometry, trayGroup, lineWidthM = DEFAULT_RING_LINE_WIDTH) {
  const layout = trayRingLayout(view, geometry);
  // 画布按板面长宽比开（297×210mm A4），避免方形画布被非方形板面拉伸变形
  const sizeX = 4096;
  const sizeY = Math.round((sizeX * layout.plateHalfY) / layout.plateHalfX);
  const canvas = document.createElement("canvas");
  canvas.width = sizeX;
  canvas.height = sizeY;
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, sizeX, sizeY);

  // 托盘局部系（米）→ 画布像素。PlaneGeometry UV：u 随局部 x 增、v 随局部 y 增；
  // CanvasTexture flipY=true 使 canvas 行 0（顶）对 v=1（局部 +y 顶）——
  // 局部 y 轴须翻转映射（canvas 行向下 = 局部 y 向下，否则版式上下颠倒）
  const pxPerM = sizeX / (layout.plateHalfX * 2);
  const toCanvas = (x, y) => [(x + layout.plateHalfX) * pxPerM, (layout.plateHalfY - y) * pxPerM];
  const lineWidthPx = Math.max(2, Math.round(lineWidthM * pxPerM)); // 油墨线宽（米 → 像素）

  ctx.strokeStyle = `rgba(20, 20, 20, ${RING_LINE_ALPHA})`;
  ctx.lineWidth = lineWidthPx;
  for (const slot of layout.slots) {
    for (const half of layout.rings) {
      const [cx, cy] = toCanvas(slot.x, slot.y);
      const h = half * pxPerM;
      ctx.strokeRect(cx - h, cy - h, h * 2, h * 2);
    }
  }

  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 8;
  const mesh = new THREE.Mesh(
    new THREE.PlaneGeometry(layout.plateHalfX * 2, layout.plateHalfY * 2),
    new THREE.MeshStandardMaterial({
      map: texture,
      transparent: true,
      roughness: 0.85,
      metalness: 0.0,
      // 打印油墨面不吸收阴影投射（薄印刷层），接收阴影保持方块落影正确
      depthWrite: false,
    })
  );
  mesh.receiveShadow = true;
  // 槽色块在板面 +0.0005，decal 在其上 +0.0003（环与槽色块几何上不交叠，
  // 高层级只防与板面 z-fighting）
  mesh.position.z = geometry.plate_thickness / 2 + 0.0008;
  trayGroup.add(mesh);
  return mesh;
}
