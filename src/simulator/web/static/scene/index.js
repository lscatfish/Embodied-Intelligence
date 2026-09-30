// SPDX-License-Identifier: Apache-2.0
// scene/index.js —— 面板页与出图页共用的 three.js 场景模块（issue #752）。
//
// 渲染唯一实现收敛到这里：面板页（index.html/app.js）与出图页（capture.html/
// capture.js）共用同一场景骨架与摆位逻辑；出图页由常驻 headless Edge 加载，
// 经 window.__capture 接收 Python 出图请求（CapturePayload），renderCapture 离屏
// 渲染并回传 JPEG。
//
// 投影数学单一来源留在 Python render/camera.py（issue #752 架构约束）：JS 不重新
// 推导内参/外参——fx/fy/cx/cy 从出图请求直传（camera_math.js 只做矩阵组装），
// view_matrix 由 CameraView 在 Python 组装后随请求上传，JS 直设相机矩阵。
// 光照参数唯一数据源在 lights.js（#795 双光源模型：环境光预设 × 腕部光）；实体材质为
// MeshStandardMaterial（PBR，entities.js），材质档案切换属 PR-3。
//
// 坐标系（docs/design/coordinate-system.md）：视图位姿全部在机器人基坐标系
// （Z 向上，米）或工作台局部系；baseGroup rotation.x = -π/2 把基系 (x,y,z)
// 映射为 three 世界 (x, z, -y)，组内坐标直接用基系数值。

import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { BACKGROUND_COLOR, buildEntities } from "./entities.js";
import { applyCachedCardTextures } from "./card_texture.js";
import { cameraBoxQuaternion } from "./camera_box.js";
import { FAR_PLANE_M, NEAR_PLANE_M, projectionMatrixFromIntrinsics } from "./camera_math.js";
import { trayLocalPoint } from "./coords.js";
import { createDistortionPass, isZeroDistortion } from "./distortion.js";
import { applyLighting, applyWristLight, attachWristLight, createLights } from "./lights.js";
import { applyMaterials } from "./materials.js";
import { createFinishPass, FINISH_DEFAULTS } from "./post/finish.js";
import { createToneMapPass } from "./post/tone_map.js";
import { DEFAULT_RING_LINE_WIDTH, buildTrayPrintDecal } from "./textures/tray_print.js";

/**
 * 创建场景骨架（渲染器 + 场景 + 灯光 + 基系根组 + 交互相机/轨道控制）。
 *
 * @param {HTMLElement | null} container 挂载 canvas 的 DOM 元素；null = 离屏
 *   （出图页传隐藏容器，不改变布局）。
 * @param {{ width: number, height: number, interactive: boolean }} opts
 *   interactive=true 创建 OrbitControls 与透视观察相机（面板页）；false 为出图页，
 *   相机由 renderCapture 按 payload 直设，无交互。
 * @returns {{
 *   renderer: THREE.WebGLRenderer, scene: THREE.Scene, camera: THREE.PerspectiveCamera,
 *   controls: OrbitControls | null, baseGroup: THREE.Group, camRig: THREE.Group,
 *   entities: object | null,   // 首次 applyView 填充（buildEntities 产物）
 * }}
 */
export function createScene(container, { width, height, interactive }) {
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(BACKGROUND_COLOR);

  const camera = new THREE.PerspectiveCamera(55, width / height, NEAR_PLANE_M, FAR_PLANE_M);
  camera.position.set(-0.9, 0.9, 0.9); // three 世界系（Y 向上）
  camera.lookAt(-0.4, 0, 0);

  // 相机位姿容器：camera 作为 camRig 子对象（局部 identity）。面板页 camRig 保持
  // 自动更新（跟随 camera position/quaternion）；出图页 renderCapture 把相机位姿
  // 写入 camRig.matrixWorld 并置 matrixWorldAutoUpdate=false——绕过 three 用相机
  // 默认 position 重算 matrixWorld 覆盖视图矩阵的问题（渲染时 scene.updateMatrixWorld
  // 级联算出 camera.matrixWorld = camRig.matrixWorld、matrixWorldInverse = viewMatrix）。
  const camRig = new THREE.Group();
  camRig.add(camera);
  scene.add(camRig);

  const glRenderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
  if (container) container.appendChild(glRenderer.domElement);
  glRenderer.setSize(width, height, false); // updateStyle=false：离屏不改 DOM 样式
  // 阴影（#752 PR-2）：软阴影贴图常驻启用，是否投影随光影模式预设（lights.js）
  glRenderer.shadowMap.enabled = true;
  glRenderer.shadowMap.type = THREE.PCFSoftShadowMap;
  // #1348：Neutral tone mapping 防近距腕部光下高光硬削顶（橙块 R 先削顶漂黄）。
  // 只对面板页直渲画布生效——three 仅在渲染目标为画布时应用材质级 tone mapping；
  // 出图页场景渲进 HDR 中间目标，tone map 由显式 pass（post/tone_map.js）承担
  glRenderer.toneMapping = THREE.NeutralToneMapping;

  let controls = null;
  if (interactive) {
    controls = new OrbitControls(camera, glRenderer.domElement);
    controls.target.set(-0.4, 0, 0);
    controls.update();
  }

  // 基坐标系根组：组内坐标 = 基系 (x, y, z)，Z 向上。
  // 面板页 rotation.x=-π/2 把基系映射为 three 世界 (x, z, -y)（观察视角 Y 向上）；
  // 出图页保持 identity（three 世界 = 基系）——viewMatrix 由 CameraView 在基系
  // 组装（Python 侧），直接作用于基系坐标才能与 camera.py 投影对齐。
  const baseGroup = new THREE.Group();
  if (!interactive) {
    baseGroup.rotation.x = 0;
  } else {
    baseGroup.rotation.x = -Math.PI / 2;
    // 地面参考网格（three 世界 XZ 平面 = 基系 XY 平面，面板观察辅助；出图页不需要）
    const grid = new THREE.GridHelper(2, 20, 0x555555, 0x3a3a3a);
    grid.position.y = -0.001;
    scene.add(grid);
  }
  scene.add(baseGroup);

  // 光照骨架（#795 双光源模型 + #923 参数推入）：环境光层挂基系根组、基系坐标，
  // 两宿主同一组定义；参数（预设/阴影）经 applyLighting 由载荷/视图推入（不再有
  // JS 常量表）。腕部光层在实体首帧构建后挂工具头相机盒（applyView 内
  // attachWristLight，参数同样由载荷推入——scene.wristLightDef 由调用方在首帧
  // applyView 之前设置）
  const lights = createLights(baseGroup);

  return { renderer: glRenderer, scene, camera, controls, baseGroup, camRig, entities: null, lights };
}

/**
 * 托盘框线线宽运行值推入（#1350 面板可调）：值变化时置脏标记，下一次 applyView
 * 重建打印纹 decal（懒重建——applyView 持有重建所需的首帧 view/geometry，本函数
 * 不复制副本）。面板页 10Hz 轮询即时生效；出图页 renderCapture 在 applyView 前
 * 调用本函数推入 payload.tray_line_width。
 *
 * @param {ReturnType<typeof createScene>} scene
 * @param {number | undefined} lineWidthM 线宽（米；undefined/缺失 → 默认 0.2mm）
 */
export function applyTrayLineWidth(scene, lineWidthM) {
  const width = lineWidthM ?? DEFAULT_RING_LINE_WIDTH;
  if (scene.trayLineWidth === width) return;
  scene.trayLineWidth = width;
  scene.trayPrintDirty = true;
}

/** 重建托盘打印纹 decal（线宽变化）：拆旧网格（释放 canvas 纹理/材质/几何）→ 按当前线宽重建。 */
function rebuildTrayPrintDecal(scene, view) {
  const old = scene.entities.trayPrintDecal;
  scene.entities.trayGroup.remove(old);
  old.material.map.dispose();
  old.material.dispose();
  old.geometry.dispose();
  scene.entities.trayPrintDecal = buildTrayPrintDecal(
    THREE,
    view,
    view.geometry,
    scene.entities.trayGroup,
    scene.trayLineWidth ?? DEFAULT_RING_LINE_WIDTH
  );
}

/**
 * 视图 → 场景摆位（现 app.js applyView 迁入，issue #752）：实体首帧按
 * view.geometry 构建（几何单一事实源 = 服务端实体/模块常量），此后每帧只摆位。
 * 面板页与出图页共用同一实现，面板 UI（状态栏/泵音/按钮）不在此模块。
 *
 * @param {ReturnType<typeof createScene>} scene
 * @param {object} view world.panel_view()（含 geometry/pose3d/工具头段）
 */
export function applyView(scene, view) {
  if (!scene.entities) {
    scene.entities = buildEntities(view, scene.baseGroup);
    // 腕部光（#795 + #923 参数推入）：挂工具头相机盒（随法兰动、沿光轴朝下）——
    // 相机盒首帧才存在，故挂载在实体构建点；腕部光参数定义由调用方在首帧前写入
    // scene.wristLightDef（出图页 = payload.wrist，面板页 = 视图载荷 lighting.wrist）
    attachWristLight(scene.lights, scene.entities.cameraBox, scene.wristLight);
    // 托盘打印纹 decal（拟真渲染）：槽位同心方环，版式由首帧视图的槽位局部坐标
    // 定格（槽位相对托盘几何固定，世界模型里槽偏不可变）；线宽取运行值（#1350
    // applyTrayLineWidth 推入，缺省 = 默认 0.2mm）
    scene.entities.trayPrintDecal = buildTrayPrintDecal(
      THREE,
      view,
      view.geometry,
      scene.entities.trayGroup,
      scene.trayLineWidth ?? DEFAULT_RING_LINE_WIDTH
    );
    scene.trayPrintDirty = false; // 首建已消费当前线宽（否则次帧会冗余重建一次）
  } else if (scene.trayPrintDirty) {
    // 线宽运行值变化（#1350）：懒重建 decal（旧网格释放，新版式不变只变线宽）
    rebuildTrayPrintDecal(scene, view);
    scene.trayPrintDirty = false;
  }
  const { tableMesh, trayGroup, slotMeshes, blockMeshes, cardMeshes, toolheadGroup, suctionColumn, suctionTip, cameraBox } =
    scene.entities;
  const wb = view.workbench;

  // 台面（基系位姿）
  tableMesh.position.set(wb.x, wb.y, 0);
  tableMesh.rotation.z = wb.yaw;

  // 托盘：pose3d 直接摆基系位姿（含板心高度与姿态）；槽色块在托盘局部系
  trayGroup.position.set(view.tray.pose3d.x, view.tray.pose3d.y, view.tray.pose3d.z);
  trayGroup.quaternion.set(view.tray.pose3d.qx, view.tray.pose3d.qy, view.tray.pose3d.qz, view.tray.pose3d.qw);
  for (const slot of view.tray.slots) {
    // 槽心（工作台局部系）→ 托盘局部系（trayGroup 已带托盘位姿）
    const local = trayLocalPoint(view.tray, slot.x, slot.y);
    slotMeshes[slot.color].position.x = local.x;
    slotMeshes[slot.color].position.y = local.y;
  }

  // 任务卡：基系坐标 + 基系 yaw（含卡面高度 z）
  for (const card of view.task_cards) {
    const entry = cardMeshes[card.slot_index];
    entry.mesh.position.set(card.base_x, card.base_y, card.z);
    entry.mesh.rotation.z = card.base_yaw;
  }

  // 方块：基系 3D 位姿（含真实 z 与翻倒姿态，四元数直接可用，three.js 序 x/y/z/w）；
  // 高度（#1422）随视图每帧推入本体 scale.z 与贴纸 z（几何免重建——首帧 buildEntities
  // 已建 BoxGeometry(edge, edge, 1)，此后只摆位/缩放，面板调高即时生效）
  for (const block of view.blocks) {
    const mesh = blockMeshes[block.color];
    mesh.position.set(block.pose3d.x, block.pose3d.y, block.pose3d.z);
    mesh.quaternion.set(block.pose3d.qx, block.pose3d.qy, block.pose3d.qz, block.pose3d.qw);
    mesh.userData.blockBody.scale.z = block.height;
    mesh.userData.blockSticker.position.z = block.height / 2 + 0.0001;
  }

  // 工具头位姿
  const flange = view.toolhead.flange;
  toolheadGroup.position.set(flange.x, flange.y, flange.z);
  toolheadGroup.quaternion.set(flange.qx, flange.qy, flange.qz, flange.qw);

  // 吸盘：按视图安装几何（法兰局部系）摆放——安装点 + 单位轴 × 长度
  const suction = view.toolhead.suction;
  const axis = new THREE.Vector3(suction.axis[0], suction.axis[1], suction.axis[2]);
  const mount = new THREE.Vector3(suction.mount[0], suction.mount[1], suction.mount[2]);
  const axisQuat = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 0, 1), axis);
  suctionColumn.quaternion.copy(axisQuat);
  suctionColumn.scale.set(1, 1, suction.rest_length);
  suctionColumn.position.copy(mount).addScaledVector(axis, suction.rest_length / 2);
  suctionTip.quaternion.copy(axisQuat);
  suctionTip.scale.set(suction.tip_radius, suction.tip_radius, 1);
  suctionTip.position.copy(mount).addScaledVector(axis, suction.rest_length);

  // 相机盒：安装偏移位置 + 安装姿态（camera_box.js 与 Python rpy_to_quaternion
  // 的 Z-Y-X 序对齐；rz 为绕法兰安装轴的全角物理安装转角，issue #533）
  const cam = view.toolhead.camera;
  cameraBox.position.set(cam.dx, cam.dy, cam.dz);
  cameraBox.quaternion.copy(cameraBoxQuaternion(cam.rx, cam.ry, cam.rz));
  // ?toolhead=off（出图页专用）：隐藏工具头网格——TCP 口径挂装下工具网格侵入
  // 近距视锥遮死画面（2026-09-29 rig 归中段实测）；真机相机看不到自己的工具头，
  // 出图语义本就不该包含它。腕灯挂相机盒上，隐藏仅作用于网格渲染不影响光照。
  // typeof 守卫：location 是浏览器全局，node 单测（panel_js 经 fakeScene 直调
  // applyView）无此对象——跳过 URL 开关不影响几何/光照断言面。
  if (typeof location !== "undefined" && new URLSearchParams(location.search).get("toolhead") === "off") {
    toolheadGroup.visible = false;
  }
}

/**
 * 出图页离屏渲染一帧：设相机矩阵（投影 = fx/fy/cx/cy 组装，视图 = Python 直传
 * view_matrix）→ 摆位 → 渲染 → JPEG Blob。不出现在载荷里的渲染参数（近/远裁剪面）
 * 取 camera_math.js 常量（render/camera.py NEAR_PLANE_M 对齐）。
 *
 * @param {ReturnType<typeof createScene>} scene
 * @param {object} payload CapturePayload（view/width/height/fx/fy/cx/cy/view_matrix/
 *   card_texture_refs——任务卡纹理须已由 window.__capture 的 applyCardTextureUpdates
 *   同步入页面缓存，本函数经 applyCachedCardTextures 消费缓存，#960）
 * @returns {Promise<Blob>} image/jpeg（quality 0.95）
 */
export async function renderCapture(scene, payload) {
  const { renderer, camera, camRig } = scene;
  renderer.setSize(payload.width, payload.height, false);
  // 投影矩阵：fx/fy/cx/cy/近远面组装（JS 不做内参推导，issue #752）。
  // 逆矩阵必须同步——光栅渲染只读 projectionMatrix，路径追踪引擎（pathtrace）
  // 用 projectionMatrixInverse 反推每像素视线方向；不更新逆矩阵则 PT 停留在
  // createScene 初始 55° 视场的旧逆矩阵上（画面整体缩向中心，实测偏移 27%）
  camera.projectionMatrix.fromArray(projectionMatrixFromIntrinsics(payload));
  camera.projectionMatrixInverse.copy(camera.projectionMatrix).invert();
  // 视图矩阵：Python 组装好的 4×4 列主序 world→camera。相机位姿（camera→world）
  // 写入 camRig.matrixWorld 并关闭自动更新（防 three 用相机默认 position 重算
  // matrixWorld 覆盖）；camera 作为 camRig 子对象保持 identity——渲染时
  // scene.updateMatrixWorld 级联算出 camera.matrixWorld = camRig.matrixWorld、
  // matrixWorldInverse = viewMatrix（three 渲染用 matrixWorldInverse 作视图矩阵）。
  const viewMatrix = new THREE.Matrix4().fromArray(payload.view_matrix);
  camRig.matrixWorld.copy(viewMatrix).invert();
  camRig.matrixWorldAutoUpdate = false;
  camRig.matrixWorldNeedsUpdate = false;
  // camera 局部矩阵必须重置为 identity：createScene 时 position/lookAt 留下的矩阵
  // 会让 camera.matrixWorld = camRig.matrixWorld × camera.matrix，导致
  // matrixWorldInverse ≠ viewMatrix（相机朝向错误）
  camera.matrix.identity();
  camera.matrixAutoUpdate = false;
  camera.matrixWorldNeedsUpdate = true; // 强制级联重算 matrixWorld / matrixWorldInverse

  // 摆位（首次同时按 view.geometry 建实体；腕部光参数定义须先入 scene，首帧
  // attachWristLight 消费）；框线线宽须在 applyView 前推入（首帧建 decal 或
  // 线宽变化懒重建都消费它，#1350）
  scene.wristLight = payload.wrist;
  applyTrayLineWidth(scene, payload.tray_line_width);
  applyView(scene, payload.view);

  // 任务卡纹理（#960：内容只来自快照纹理链）：纹理增量已由 window.__capture 的
  // applyCardTextureUpdates 原子同步进页面缓存——这里把缓存纹理挂上卡网格（首帧
  // 实体刚建，后续帧幂等零动作）；refs 校验失败即抛错（不渲染旧卡面）。光栅/
  // 路径追踪分支共用同一 mesh material map
  applyCachedCardTextures(scene.entities.cardMeshes, payload.card_texture_refs);

  // 光照（#923：载荷恒带完整定义，幂等全量应用）：环境光层 = active 预设 + 阴影
  // 贴图参数（applyLighting）；腕部光层开关 = payload.wrist_light（DO_00 协议为
  // 源，真值 world.toolhead.light_on），须在 applyView 之后（首帧才挂上相机盒）
  applyLighting(scene.lights, payload.lighting);
  applyWristLight(scene.lights, payload.wrist_light);

  // 表面材质（#923：载荷带 {surface: 完整档案}，Python 已校验并推入完整定义，
  // 无运行时 fetch）；坏通道（归属错配等防御性拒绝）抛错（不静默回落）。
  // 须在 applyView 之后——实体首帧才构建
  if (payload.materials)
    await applyMaterials(
      scene.entities,
      payload.materials,
      THREE,
      payload.surface_texture_bindings,
      payload.surface_texture_refs
    );

  // 统一出图链（拟真渲染）：场景 →（光栅链先经 HDR 中间目标 + Neutral tone map，
  // #1348）→ 镜头收尾（暗角+颗粒，post/finish.js）→（非零畸变时）GLSL 全屏
  // warp（scene/distortion.js，与 project_camera 同一数学模型）→ 画布。
  // 光栅零畸变原本直渲画布——为接入收尾 pass 改经离屏目标（MSAA 4× 对齐抗锯齿
  // 口径，多一次全屏 pass 开销可忽略）
  if (payload.engine === "pathtrace") {
    // 路径追踪出图引擎（scene/pathtrace/）：懒建（首次 PT 载荷才加载库模块——
    // 动态 import 让光栅单引擎页面不背负路径追踪依赖链）；引擎内部完成累积、
    // 降噪、收尾与畸变 warp，结果已上屏
    if (!scene.ptEngine) {
      const { createPathTraceEngine } = await import("./pathtrace/index.js");
      scene.ptEngine = createPathTraceEngine(scene);
    }
    await scene.ptEngine.render(payload);
  } else {
    // 光栅出图链（#1348）：场景 → HDR 中间目标（HalfFloat——近距腕部光下辐照
    // 可 > 1，UnsignedByte 会硬裁，橙块 R 先削顶漂黄）→ Neutral tone map（显式
    // pass，与 PT 链同一模块；渲染目标非画布时 three 不做材质级 tone mapping）
    // → 镜头收尾 →（畸变 warp）→ 画布
    if (!scene.finishPass) scene.finishPass = createFinishPass();
    if (!scene.toneMapPass) scene.toneMapPass = createToneMapPass();
    const finishTarget = scene.finishPass.ensureTarget(payload.width, payload.height, THREE.HalfFloatType);
    renderer.setRenderTarget(finishTarget);
    renderer.render(scene.scene, camera);
    renderer.setRenderTarget(null);
    const toneTarget = scene.toneMapPass.ensureTarget(payload.width, payload.height);
    scene.toneMapPass.render(renderer, finishTarget.texture, toneTarget, payload.exposure ?? 1.0);
    if (!isZeroDistortion(payload.distortion)) {
      // 畸变路径：收尾 → 畸变 pass 离屏目标（保持线性）→ warp 上屏
      if (!scene.distortionPass) scene.distortionPass = createDistortionPass();
      scene.finishPass.render(renderer, toneTarget.texture, scene.distortionPass.ensureTarget(payload.width, payload.height), payload.width, payload.height, payload.grain ?? FINISH_DEFAULTS.grain);
      scene.distortionPass.warpToCanvas(renderer, payload);
    } else {
      scene.finishPass.render(renderer, toneTarget.texture, null, payload.width, payload.height, payload.grain ?? FINISH_DEFAULTS.grain);
    }
  }
  return new Promise((resolve) => renderer.domElement.toBlob(resolve, "image/jpeg", 0.95));
}
