// scene/entities.js —— 场景实体构建（由 panel_view geometry 建网格，现 app.js
// buildScene 逻辑迁入，issue #752）。面板页与出图页共用同一实体构建；六色 RGB
// 常量在此为 JS 场景侧**单一颜色源**——原 renderer.py 六色 BGR 常量随 PinholeRenderer
// 删除后迁移至此（对齐 vision/opencv/detector.py DEFAULT_THRESHOLDS 各色域中段，
// 面板与出图从此共用，消灭「两份常量注释转 hex 对齐」）。
//
// 坐标系：全部实体挂在基系根组（createScene 里 rotation.x = -π/2 把基系 (x,y,z)
// 映射为 three 世界 (x, z, -y)），组内坐标直接用基系数值，不另做换算。
// 方块按面着色（issue #503）：BoxGeometry 材质数组顺序 +x,-x,+y,-y,+z,-z——局部 +Z
// 面（index 4）用方块颜色（彩色面绑定物理面），其余五面中灰 BLOCK_SIDE_COLOR。

import * as THREE from "three";

// 六色方块/槽色块 RGB 纯色（原 PinholeRenderer BLOCK_FACE_BGR 各值 BGR→hex；
// HSV 落在检测管线各色域中段，六色必检出——webgl 语义测试锁定）
export const COLOR_RGB = {
  red: 0xff2a00, // BGR (0,42,255) → H=5
  orange: 0xff9000, // BGR (0,144,255) → H=17
  yellow: 0xffff00, // BGR (0,255,255) → H=30
  green: 0x00ff00, // BGR (0,255,0) → H=60
  blue: 0x0055ff, // BGR (255,85,0) → H=110
  purple: 0xff00ff, // BGR (255,0,255) → H=150
};
// 台面：中性低饱和灰（TABLE_BGR (128,128,128) → hex，S=0 不入检测色域）
export const TABLE_COLOR = 0x808080;
// 托盘板：暖灰（TRAY_BOARD_BGR (100,110,120) → hex，S≈42 低于全部色域 S 下限）
export const TRAY_BOARD_COLOR = 0x786e64;
// 方块侧面色（BLOCK_SIDE_BGR (100,100,100) → hex，S=0 不入检测色域）
export const BLOCK_SIDE_COLOR = 0x646464;
// 背景（BACKGROUND_BGR (70,70,70) → hex，由 createScene 设 scene.background）
export const BACKGROUND_COLOR = 0x464646;
// 工具头部件色
export const FLANGE_COLOR = 0xcccccc;
export const SUCTION_COLOR = 0x333333;
export const CAMERA_BOX_COLOR = 0x2266aa;

/**
 * 构建场景实体并挂到基系根组。geometry 取 panel_view.geometry（单一事实源在服务端
 * 实体/模块常量，前端不复制几何常量表）。
 *
 * @param {object} geometry panel_view.geometry
 * @param {THREE.Group} baseGroup 基系根组（createScene 创建）
 * @returns {{
 *   tableMesh: THREE.Mesh, trayGroup: THREE.Group, trayBoard: THREE.Mesh,
 *   slotMeshes: Record<string, THREE.Mesh>, blockMeshes: Record<string, THREE.Mesh>,
 *   cardMeshes: Record<number, { mesh: THREE.Mesh, texture: THREE.Texture | null }>,
 *   toolheadGroup: THREE.Group,
 * }}
 */
export function buildEntities(geometry, baseGroup) {
  const {
    block_edge,
    table_half_extent,
    plate_half_x,
    plate_half_y,
    plate_thickness,
    card_half_x,
    card_half_y,
    slot_patch_half,
  } = geometry;

  const tableMesh = new THREE.Mesh(
    new THREE.PlaneGeometry(table_half_extent * 2, table_half_extent * 2),
    new THREE.MeshLambertMaterial({ color: TABLE_COLOR })
  );
  tableMesh.userData.drag = { kind: "workbench" };
  baseGroup.add(tableMesh);

  // 托盘组原点 = 板心（= 视图 tray.pose3d），板/槽色块画在组局部系
  const trayGroup = new THREE.Group();
  trayGroup.userData.drag = { kind: "tray" };
  const trayBoard = new THREE.Mesh(
    new THREE.BoxGeometry(plate_half_x * 2, plate_half_y * 2, plate_thickness),
    new THREE.MeshLambertMaterial({ color: TRAY_BOARD_COLOR })
  );
  trayGroup.add(trayBoard);
  baseGroup.add(trayGroup);

  const slotMeshes = {};
  for (const [color, rgb] of Object.entries(COLOR_RGB)) {
    const patch = new THREE.Mesh(
      new THREE.PlaneGeometry(slot_patch_half * 2, slot_patch_half * 2),
      new THREE.MeshBasicMaterial({ color: rgb })
    );
    patch.position.z = plate_thickness / 2 + 0.0005; // 略高于板面
    trayGroup.add(patch);
    slotMeshes[color] = patch;
  }

  const blockMeshes = {};
  for (const [color, rgb] of Object.entries(COLOR_RGB)) {
    // 按面着色（issue #503）：材质数组顺序 +x,-x,+y,-y,+z,-z——局部 +Z 面
    // （index 4）用方块颜色（彩色面绑定物理面，服务端软渲染器 BLOCK_FACE_BGR
    // 同语义，随 PinholeRenderer 删除后颜色源收敛到本模块），其余五面中灰。
    // 材质在局部系、网格四元数来自视图 pose3d 真值，方块翻转后彩色面随体转向。
    const blockMaterials = Array.from({ length: 6 }, () => new THREE.MeshLambertMaterial({ color: BLOCK_SIDE_COLOR }));
    blockMaterials[4] = new THREE.MeshLambertMaterial({ color: rgb });
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(block_edge, block_edge, block_edge), blockMaterials);
    mesh.userData.drag = { kind: "block", color };
    baseGroup.add(mesh);
    blockMeshes[color] = mesh;
  }

  const cardMeshes = {};
  for (const slot of [1, 2]) {
    const mesh = new THREE.Mesh(
      new THREE.PlaneGeometry(card_half_x * 2, card_half_y * 2),
      new THREE.MeshBasicMaterial({ color: 0xf5f5f5 })
    );
    mesh.userData.drag = { kind: "card", slot };
    baseGroup.add(mesh);
    cardMeshes[slot] = { mesh, texture: null };
  }

  // 工具头：法兰盘 + 吸盘柱 + 吸嘴 + 相机盒（组合体，随视图法兰位姿移动）。
  // 方向约定（issue #456 / ADR 0018）：法兰朝下工作姿态 (0,1,0,0) 的旋转矩阵为
  // diag(1,-1,-1)，即法兰局部 +Z = 基系下方（工作方向）。吸盘柱/吸嘴画在局部 +Z
  // 侧（朝下）；相机盒按视图安装偏移 (dx,dy,dz) 摆放。吸盘安装几何（安装点/轴
  // 向量/静止长度/唇边半径）由服务端视图逐帧给出（view.toolhead.suction），
  // 前端不重复解算。
  const toolheadGroup = new THREE.Group();
  const flangeDiscGeom = new THREE.CylinderGeometry(0.025, 0.025, 0.012, 24);
  flangeDiscGeom.rotateX(Math.PI / 2); // 圆柱轴 Y → 局部 Z
  toolheadGroup.add(new THREE.Mesh(flangeDiscGeom, new THREE.MeshLambertMaterial({ color: FLANGE_COLOR })));
  // 吸盘柱：单位长度几何（轴已烘焙到局部 +Z），每帧按视图轴向/长度缩放重摆
  const suctionColumnGeom = new THREE.CylinderGeometry(0.006, 0.006, 1, 12);
  suctionColumnGeom.rotateX(Math.PI / 2);
  const suctionColumn = new THREE.Mesh(suctionColumnGeom, new THREE.MeshLambertMaterial({ color: SUCTION_COLOR }));
  toolheadGroup.add(suctionColumn);
  // 吸嘴：单位半径圆盘（轴烘焙到局部 +Z），半径按视图 tip_radius 缩放
  const suctionTipGeom = new THREE.CylinderGeometry(1, 1, 0.006, 16);
  suctionTipGeom.rotateX(Math.PI / 2);
  const suctionTip = new THREE.Mesh(suctionTipGeom, new THREE.MeshLambertMaterial({ color: SUCTION_COLOR }));
  toolheadGroup.add(suctionTip);
  const cameraBox = new THREE.Mesh(
    new THREE.BoxGeometry(0.03, 0.02, 0.025),
    new THREE.MeshLambertMaterial({ color: CAMERA_BOX_COLOR })
  );
  toolheadGroup.add(cameraBox);
  baseGroup.add(toolheadGroup);

  return { tableMesh, trayGroup, trayBoard, slotMeshes, blockMeshes, cardMeshes, toolheadGroup, suctionColumn, suctionTip, cameraBox };
}
