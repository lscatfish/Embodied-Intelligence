// SPDX-License-Identifier: Apache-2.0
// scene/entities.js —— 场景实体构建（由 panel_view 视图建网格，现 app.js
// buildScene 逻辑迁入，issue #752）。面板页与出图页共用同一实体构建；方块九色
// RGB 常量在此为 JS 场景侧**单一颜色源**——原 renderer.py 六色 BGR 常量随 PinholeRenderer
// 删除后迁移至此（对齐 vision/opencv/detector.py DEFAULT_THRESHOLDS 各色域中段，
// 面板与出图从此共用，消灭「两份常量注释转 hex 对齐」）。九色色值统一为用户
// 2026-09-18 实测色卡标准（QQ 取色器逐色实测，替换 #1330 工程近似值/#1421 常见
// sRGB 近似值）；渲染帧实测 HSV 落检测色域中段由 e2e 九色锁色测试验证
// （六色检出锁在 tests/simulator/render/contract.py 渲染契约）。
//
// 坐标系：全部实体挂在基系根组（createScene 里 rotation.x = -π/2 把基系 (x,y,z)
// 映射为 three 世界 (x, z, -y)），组内坐标直接用基系数值，不另做换算。
// 方块按面着色（issue #503）：BoxGeometry 材质数组顺序 +x,-x,+y,-y,+z,-z——局部 +Z
// 面（index 4）用方块颜色（彩色面绑定物理面），其余五面白/浅灰哑光 BLOCK_SIDE_COLOR
// （PR-3 侧面白化，翻倒后侧面朝上可见且不入检测色域）。

import * as THREE from "three";
import { blockGrainMaps } from "./textures/index.js";
import { surfaceTexture } from "./surface_texture.js";

// 方块九色/槽色块 RGB 纯色（用户 2026-09-18 实测色卡标准；行尾 HSV 为该 RGB
// 的 OpenCV 口径标称值（H 0-179），渲染帧实测 HSV 落在检测管线各色域中段、
// 必检出——webgl 语义测试与 e2e 九色锁色测试双锁）
export const COLOR_RGB = {
  // 2026-09-27 实机档案对齐（用户赛前夜裁决）：反照率 = 当日九色实机中位 HSV
  // （source∪target 并集）经光照补偿（渲染实测增益 S≈0.75、V≈1.05）——渲染后
  // 观感应贴近当日实拍（旧表为 2026-09-18 色卡标准，亮饱和端与实机差异大）
  red: 0x7a190b, // (122,25,11) → 反照率H4/S233/V122（实机中位4/175/128）
  orange: 0xa7530a, // (167,83,10) → 反照率H14/S240/V167（实机14/180/175）
  yellow: 0xb9a021, // (185,160,33) → 反照率H25/S209/V185（实机25/157/194）
  green: 0x1d3623, // (29,54,35) → 反照率H67/S120/V54（实机67/90/57）
  blue: 0x162a60, // (22,42,96) → 反照率H112/S197/V96（实机112/148/101）
  purple: 0x351d3a, // (53,29,58) → 反照率H145/S127/V58（实机145/95/61）
  cyan: 0x618aa5, // (97,138,165) → 反照率H102/S105/V165（实机102/79/173）
  pink: 0x724461, // (114,68,97) → 反照率H161/S104/V114（实机161/78/120）
  brown: 0x4e3027, // (78,48,39) → 反照率H7/S128/V78（实机7/96/82）
};
// 台面：中性低饱和灰（TABLE_BGR (128,128,128) → hex，S=0 不入检测色域）
export const TABLE_COLOR = 0x808080;
// 打印斑驳调制图（issue #1417 槽色块/方块贴纸打印质感）：规范资源 id 与 Python
// render/textures.py BLOCK_PRINT_MOTTLE_TEXTURE_ID 逐一对应（test_params.py 跨
// 语言锁一致）——纹理字节经快照 surface_textures 通道下发（ADR 0027），贴纸/
// 槽色块共用同一调制图（material.map 单一调制通道，替换原 grain 在贴纸上的角色）
// v2（2026-09 渲染对齐真机）：贴纸另挂 roughness/normal 微表面图（覆膜半光
// 打印件——高光随视角/高度移动；槽色块是哑光打印件，只消费 albedo 不动）
export const PRINT_MOTTLE_TEXTURE_ID = "surface/print_mottle/v2/albedo";
export const PRINT_MOTTLE_ROUGHNESS_TEXTURE_ID = "surface/print_mottle/v2/roughness";
export const PRINT_MOTTLE_NORMAL_TEXTURE_ID = "surface/print_mottle/v2/normal";
// 槽色块打印斑驳（与 Python textures.SLOT_PRINT_MOTTLE_TEXTURE_ID 镜像，同锁）：
// 纸面哑光打印件保持 v1 低幅——v2 增强斑驳对槽色块过强（2026-09 渲染对齐真机）
export const SLOT_PRINT_MOTTLE_TEXTURE_ID = "surface/print_mottle/v1/albedo";
// 贴纸标量 roughness（与贴图相乘 = 有效粗糙度 ≈0.88×0.80≈0.70 哑光打印件；面板
// 观察窗无纹理链时退回纯标量观感）：与 Python render/optix/params.py
// _BLOCK_STICKER_ROUGHNESS 跨语言镜像（test_params.py 锁一致）。2026-09-28 由
// 0.70（缎面）上调：16mm 实测块高下 0.28m 归中精拍位姿的腕灯镜面高光糊满块顶
// （V230/S20，绿检零命中，e2e/rig 同族翻车 #1954）——哑光化塌掉镜面峰，站位距
// 离漫反射色不受影响（六色渲染契约复跑验证）；更早的调参红线（0.55 档绿 S=79
// 贴门、0.62 档紫 V=157 出中段）是光泽方向的边界，与本次反向
export const STICKER_ROUGHNESS = 0.88;
// 托盘板：暖灰（TRAY_BOARD_BGR (100,110,120) → hex，S≈42 低于全部色域 S 下限）
export const TRAY_BOARD_COLOR = 0x786e64;
// 方块侧面色（issue #742 / #752 PR-3）：按真机改白/浅灰哑光（旧中灰 0x646464 与
// 真机不符）——物理上方块会翻倒，翻倒后侧面朝上可见，不是"看不见的面"。白色
// 侧面 S=0 不入检测色域，保持「翻倒方块视觉检测不到」语义（#503：彩色只在局部
// +Z 贴纸面）。色值 0xf0f0f0 为占位，终值由主会话对照真机参照图定稿。
export const BLOCK_SIDE_COLOR = 0xf0f0f0;
// 背景（BACKGROUND_BGR (70,70,70) → hex，由 createScene 设 scene.background）
export const BACKGROUND_COLOR = 0x464646;
// 工具头部件色
export const FLANGE_COLOR = 0xcccccc;
export const SUCTION_COLOR = 0x333333;
export const CAMERA_BOX_COLOR = 0x2266aa;

/**
 * 构建场景实体并挂到基系根组。几何尺寸取 view.geometry（单一事实源在服务端
 * 实体/模块常量，前端不复制几何常量表）；方块按 view.blocks 逐块构建（边长取
 * blocks[].edge——六色 30mm、青/粉/棕 28mm，#1421；高度取 blocks[].height——
 * #1422 逐块可调，默认 = 边长；本体几何统一 BoxGeometry(edge, edge, 1) 经
 * scale.z = height 缩放免重建——高度运行时变化由 applyView 每帧推入，贴纸位置
 * z = height/2 + 0.1mm 同步），槽色块按 view.tray.slots
 * 构建（托盘六槽不变，青/粉/棕无槽位）。
 *
 * @param {object} view panel_view 视图载荷（geometry/tray/blocks）
 * @param {THREE.Group} baseGroup 基系根组（createScene 创建）
 * @returns {{
 *   tableMesh: THREE.Mesh, trayGroup: THREE.Group, trayBoard: THREE.Mesh,
 *   slotMeshes: Record<string, THREE.Mesh>, blockMeshes: Record<string, THREE.Group>,
 *   cardMeshes: Record<number, { mesh: THREE.Mesh, texture: THREE.Texture | null }>,
 *   toolheadGroup: THREE.Group,
 * }}
 *
 * blockMeshes 每项为方块组（拖拽/点选移动组）；组 userData 挂 blockBody /
 * blockSticker 引用供 applyView 每帧推入高度（scale.z 与贴纸 z，免重建几何）。
 */
export function buildEntities(view, baseGroup) {
  const { geometry, blocks } = view;
  const {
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
    // PBR 哑光（#752 PR-2）：喷漆钢板漆面有轻微光泽带（真机参照图），roughness
    // 给 0.65 保留一点高光；完整材质档案（喷漆/白纸/反光三档切换）属 PR-3
    new THREE.MeshStandardMaterial({ color: TABLE_COLOR, roughness: 0.65, metalness: 0.0 })
  );
  tableMesh.receiveShadow = true;
  tableMesh.userData.drag = { kind: "workbench" };
  baseGroup.add(tableMesh);

  // 托盘组原点 = 板心（= 视图 tray.pose3d），板/槽色块画在组局部系
  const trayGroup = new THREE.Group();
  trayGroup.userData.drag = { kind: "tray" };
  const trayBoard = new THREE.Mesh(
    new THREE.BoxGeometry(plate_half_x * 2, plate_half_y * 2, plate_thickness),
    new THREE.MeshStandardMaterial({ color: TRAY_BOARD_COLOR, roughness: 0.8, metalness: 0.0 })
  );
  trayBoard.castShadow = true;
  trayBoard.receiveShadow = true;
  trayGroup.add(trayBoard);
  baseGroup.add(trayGroup);

  // 打印斑驳（issue #1417）：贴纸/槽色块共用一份调制图（实拍基准槽位色块是
  // 打印色——轻微斑驳 + 纸纹；乘性低幅 ≤±3%，色相/饱和度数学不变）。纹理字节
  // 来自 Python 规范资源（快照 surface_textures 通道下发，出图页缓存先于实体
  // 构建就绪）；面板观察窗无 Python 纹理链 → null 平涂（与 table/托盘板同
  // 口径，#990）；白坯本体保留 grain（塑料颗粒，不在本票范围）
  const printMottle = surfaceTexture(PRINT_MOTTLE_TEXTURE_ID);
  const printMottleRoughness = surfaceTexture(PRINT_MOTTLE_ROUGHNESS_TEXTURE_ID);
  const printMottleNormal = surfaceTexture(PRINT_MOTTLE_NORMAL_TEXTURE_ID);
  const slotPrintMottle = surfaceTexture(SLOT_PRINT_MOTTLE_TEXTURE_ID);

  const slotMeshes = {};
  for (const slot of view.tray.slots) {
    const color = slot.color;
    const rgb = COLOR_RGB[color];
    const patch = new THREE.Mesh(
      new THREE.PlaneGeometry(slot_patch_half * 2, slot_patch_half * 2),
      // 受光材质（PR-2 前为 MeshBasicMaterial 恒亮）：光影模式下槽色块随光照变化
      // 才真实；高粗糙度保持色感接近原恒亮观感（六色可检由 webgl 语义测试锁定）
      new THREE.MeshStandardMaterial({ color: rgb, roughness: 0.9, metalness: 0.0, map: slotPrintMottle })
    );
    patch.receiveShadow = true;
    patch.position.z = plate_thickness / 2 + 0.0005; // 略高于板面
    trayGroup.add(patch);
    slotMeshes[color] = patch;
  }

  const blockMeshes = {};
  // 方块细颗粒（拟真渲染）：白坯本体专用近白噪声贴图（块与块同纹不同位——
  // UV 各自独立平铺，同图不显眼；确定性种子生成）。扰动 ±1.5%，不动检测色域；
  // 自 #1417 起贴纸侧改用打印斑驳调制图（printMottle），本 grain 只留本体
  const grain = blockGrainMaps(THREE);
  for (const block of blocks) {
    const color = block.color;
    const rgb = COLOR_RGB[color];
    const edge = block.edge; // 边长按块取（六色 0.03、青/粉/棕 0.028，#1421）
    // 方块 = 组：白色哑光本体（Box 六面同色）+ 局部 +Z 彩色贴纸面片（issue #503
    // 彩色面绑定物理面——贴纸挂在本体局部 +Z，方块翻倒后彩色面随体转向、朝上为
    // 白色本体，「翻了 = 检测不到」语义不变；位姿写在组上，applyView 摆组）。
    //
    // 高度（#1422）：本体几何 BoxGeometry(edge, edge, 1)，经 scale.z = height
    // 免重建缩放——高度变化不重建几何（PT 引擎 setScene 逐帧烘焙 matrixWorld，
    // 非均匀 scale 与光栅同语义）；贴纸/本体引用挂组 userData 供 applyView 每帧
    // 推入（scale.z 与贴纸 z = height/2 + 0.1mm）。
    //
    // 为什么不用 BoxGeometry 六材质数组：路径追踪引擎（scene/pathtrace/）的场景
    // 合并把多材质网格压成单一材质索引（mergeGeometries 每网格一组 × getMaterials
    // 摊平材质数组），多材质网格会让全场材质索引错位——拆成单材质网格是渲染两
    // 引擎（光栅/路径追踪）共用的唯一正确形态。
    const group = new THREE.Group();
    group.name = `block_${color}`;
    group.userData.drag = { kind: "block", color }; // 拖拽语义挂组（面板射线命中子网格后向上归一到组）
    const body = new THREE.Mesh(
      new THREE.BoxGeometry(edge, edge, 1),
      new THREE.MeshStandardMaterial({ color: BLOCK_SIDE_COLOR, roughness: 0.7, metalness: 0.0, map: grain.map })
    );
    body.scale.z = block.height; // 高度按块取（#1422；首帧值，applyView 每帧推入）
    body.castShadow = true;
    body.receiveShadow = true;
    group.add(body);
    // 贴纸面片：与本体贴面同尺寸、抬 0.1mm 防 z-fighting（真机方块即白坯 + 顶面
    // 彩色贴面形态）；覆膜半光打印件——roughnessMap/normalMap 微表面（print_mottle
    // v2，2026-09 渲染对齐真机：高光随视角/高度移动），标量 roughness 与贴图相乘
    // （面板观察窗无纹理链时 map=null 平涂哑光，COLOR_RGB 基准与标量观感不变）。
    // 不投影（贴面薄板投影只会给本体阴影添痤疮），接收阴影保持落影正确
    const sticker = new THREE.Mesh(
      new THREE.PlaneGeometry(edge, edge),
      new THREE.MeshStandardMaterial({
        color: rgb,
        roughness: STICKER_ROUGHNESS,
        metalness: 0.0,
        map: printMottle,
        roughnessMap: printMottleRoughness,
        normalMap: printMottleNormal,
      })
    );
    sticker.position.z = block.height / 2 + 0.0001; // PlaneGeometry 原生面朝 +Z；顶面 = 半高
    sticker.receiveShadow = true;
    group.add(sticker);
    group.userData.blockBody = body;
    group.userData.blockSticker = sticker;
    baseGroup.add(group);
    blockMeshes[color] = group;
  }

  const cardMeshes = {};
  for (const slot of [1, 2]) {
    const mesh = new THREE.Mesh(
      new THREE.PlaneGeometry(card_half_x * 2, card_half_y * 2),
      // 受光材质（PR-2 前为 MeshBasicMaterial 恒亮）：纸卡随光照变化才真实；
      // 贴图由 card_texture.js 挂 material.map——CAPTURE 消费快照纹理缓存
      // （applyCachedCardTextures，#960），面板观察窗走 refreshPanelCardTexture
      // （GET API 观感路径）；Standard 材质同样消费贴图
      new THREE.MeshStandardMaterial({ color: 0xf5f5f5, roughness: 0.85, metalness: 0.0 })
    );
    mesh.receiveShadow = true;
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
  const flangeDisc = new THREE.Mesh(
    flangeDiscGeom,
    new THREE.MeshStandardMaterial({ color: FLANGE_COLOR, roughness: 0.4, metalness: 0.6 })
  );
  flangeDisc.castShadow = true;
  toolheadGroup.add(flangeDisc);
  // 吸盘柱：单位长度几何（轴已烘焙到局部 +Z），每帧按视图轴向/长度缩放重摆
  const suctionColumnGeom = new THREE.CylinderGeometry(0.006, 0.006, 1, 12);
  suctionColumnGeom.rotateX(Math.PI / 2);
  const suctionColumn = new THREE.Mesh(
    suctionColumnGeom,
    new THREE.MeshStandardMaterial({ color: SUCTION_COLOR, roughness: 0.6, metalness: 0.2 })
  );
  suctionColumn.castShadow = true;
  toolheadGroup.add(suctionColumn);
  // 吸嘴：单位半径圆盘（轴烘焙到局部 +Z），半径按视图 tip_radius 缩放
  const suctionTipGeom = new THREE.CylinderGeometry(1, 1, 0.006, 16);
  suctionTipGeom.rotateX(Math.PI / 2);
  const suctionTip = new THREE.Mesh(
    suctionTipGeom,
    new THREE.MeshStandardMaterial({ color: SUCTION_COLOR, roughness: 0.6, metalness: 0.2 })
  );
  suctionTip.castShadow = true;
  toolheadGroup.add(suctionTip);
  const cameraBox = new THREE.Mesh(
    new THREE.BoxGeometry(0.03, 0.02, 0.025),
    new THREE.MeshStandardMaterial({ color: CAMERA_BOX_COLOR, roughness: 0.5, metalness: 0.2 })
  );
  cameraBox.castShadow = true;
  toolheadGroup.add(cameraBox);
  baseGroup.add(toolheadGroup);

  return { tableMesh, trayGroup, trayBoard, slotMeshes, blockMeshes, cardMeshes, toolheadGroup, suctionColumn, suctionTip, cameraBox };
}
