// SPDX-License-Identifier: Apache-2.0
// scene/textures/tray_print.js —— 托盘板打印纹（槽位同心方环 decal）。
//
// 真机托盘 = A4 打印纸（反伽马参照图 00_20260801114003343 / …114303647）：每个槽位
// 中心印彩色方块（仿真里由 slotMeshes 槽色块承担，不在本模块），外围一圈同心细方环
// （套准/对焦十字纹样的方形版，黑色油墨 ~8 层嵌套）。本模块生成「透明底 + 黑环」
// 的 decal 贴图平面，贴在托盘板顶面上方 0.3mm——
//
// - 透明底让材质档案切换（#752 PR-3，tray_board 档换纸）后纸面基底仍是档案材质，
//   打印纹独立于材质存续（印刷内容 ≠ 纸面参数）；
// - 版式数学（槽位局部坐标提取 + 环矩形清单）是纯函数 trayRingLayout，node 单测
//   覆盖；canvas 栅格化只做描边，零业务逻辑。
//
// 环组版式（对照真机照片目测定参）：8 层嵌套方环，自槽色块外缘 1.4× 起到 2.6× 槽
// 半宽止，线宽 ~0.4mm，等间距；油墨近黑微透明（alpha 0.85，打印墨迹不遮死纸纹）。

// 版式参数（唯一调参点；相对槽色块半宽 slot_patch_half 的倍数）
export const RING_COUNT = 10; // 嵌套层数（真机托盘打印件目数 ~10 层）
export const RING_INNER_RATIO = 1.4; // 最内环半宽 = 槽半宽 × 1.4（让开槽色块）
export const RING_OUTER_RATIO = 2.6; // 最外环半宽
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
  const tc = Math.cos(tray.yaw);
  const ts = Math.sin(tray.yaw);
  // 槽位工作台局部系坐标 → 托盘局部系（与 scene/index.js applyView 槽色块摆位同一
  // 变换：dx/dy 相对托盘中心，逆 yaw 旋转）
  const slots = tray.slots.map((slot) => {
    const dx = slot.x - tray.x;
    const dy = slot.y - tray.y;
    return { x: tc * dx + ts * dy, y: -ts * dx + tc * dy };
  });
  const inner = geometry.slot_patch_half * RING_INNER_RATIO;
  const outer = geometry.slot_patch_half * RING_OUTER_RATIO;
  const rings = Array.from(
    { length: RING_COUNT },
    (_, i) => inner + ((outer - inner) * i) / (RING_COUNT - 1)
  );
  return { slots, rings, plateHalfX: geometry.plate_half_x, plateHalfY: geometry.plate_half_y };
}

/**
 * 构建打印纹 decal 网格（透明底 canvas + 同心方环描边），挂入托盘组。
 * 线宽按像素密度折算：画布 2048 边对应板宽 2×plateHalfX（297mm ≈ 6.9px/mm，
 * 0.4mm 线宽 ≈ 2.8px）。
 *
 * @param {object} THREE three 命名空间
 * @param {object} view world.panel_view()
 * @param {object} geometry panel_view.geometry
 * @param {THREE.Group} trayGroup 托盘组（decal 挂为其子对象，随托盘位姿）
 * @returns {THREE.Mesh}
 */
export function buildTrayPrintDecal(THREE, view, geometry, trayGroup) {
  const layout = trayRingLayout(view, geometry);
  // 画布按板面长宽比开（297×210mm A4），避免方形画布被非方形板面拉伸变形
  const sizeX = 2048;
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
  const lineWidthPx = Math.max(2, Math.round(0.0004 * pxPerM)); // 0.4mm 油墨线宽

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
