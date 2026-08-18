// 仿真 Web 面板前端（issue #407 / #482 / #487）：three.js 3D 观察窗 + 腕部相机 +
// 裁判模式。无构建原生 ES module；three.js 由 importmap 指向本地 vendor
// （见 web/README.md）。
//
// 数据源：sim 内部通道 GET /api/panel/view（ADR 0019 预留「内部信息走 sim 自有面板
// 内部通道」）。本前端是纯渲染 + 事件回传，不再自建平行世界模型：
// - 渲染：方块/托盘板直接用视图 pose3d（基系 x/y/z + 四元数，含真实 z 与翻倒姿态），
//   任务卡用基系坐标（base_x/base_y/base_yaw + z），几何尺寸读视图 geometry
//   （单一事实源在服务端实体/常量，前端不再复制几何常量表）；
// - 事件回传：拖拽提交仍用工作台局部系 x/y/yaw（POST 载荷不变），由服务端写引擎。
//
// 纯逻辑分层（issue #487）：拖拽交互中不依赖 three.js 的部分（抓取偏移/#443 z
// 保持/submitLocal/冻结 epoch 判定）抽到 ./panel_logic.js，由 node 单测覆盖行为；
// 本文件只做事件监听 → 调纯逻辑 → 摆 three 对象。three.js 对象操作留在本壳层。
//
// 坐标约定：视图位姿全部在机器人基坐标系（Z 向上，米）或工作台局部系；
// three.js 默认 Y 向上，这里用根组 rotation.x = -π/2 把基系 (x,y,z) 映射为
// three 世界 (x, z, -y)，组内一切坐标直接用基系数值，不另做换算。

import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import {
  canDrag,
  computeGrabOffset,
  createDragSession,
  dragMove,
  dragPreviewCenter,
  flattenMountResponse,
  gotoRequest,
  jogRequest,
  JOG_AXES,
  MOUNT_GROUPS,
  mountRequest,
  shouldApplyPoll,
  submitLocal,
} from "./panel_logic.js";

window.__panelReady = true;

// ---------- 与服务端对齐的常量（仅颜色与轮询节奏；几何尺寸读视图 geometry） ----------
const COLOR_RGB = {
  red: 0xff2a00,
  orange: 0xff9000,
  yellow: 0xffff00,
  green: 0x00ff00,
  blue: 0x0055ff,
  purple: 0xff00ff,
};
const TABLE_COLOR = 0x808080;
const TRAY_BOARD_COLOR = 0x786e64;
const FLANGE_COLOR = 0xcccccc;
const SUCTION_COLOR = 0x333333;
const CAMERA_BOX_COLOR = 0x2266aa;

// 轮询节奏：视图 10Hz，相机图 ~2Hz（V1 轮询即可，理由见 app.py 模块 docstring）
const VIEW_INTERVAL_MS = 100;
const FRAME_INTERVAL_MS = 500;

// ---------- 渲染骨架 ----------

const container = document.getElementById("view3d");
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x464646); // BACKGROUND_BGR (70,70,70)

const camera = new THREE.PerspectiveCamera(55, 1, 0.01, 10);
camera.position.set(-0.9, 0.9, 0.9); // three 世界系（Y 向上）
camera.lookAt(-0.4, 0, 0);

const glRenderer = new THREE.WebGLRenderer({ antialias: true });
container.appendChild(glRenderer.domElement);

const controls = new OrbitControls(camera, glRenderer.domElement);
controls.target.set(-0.4, 0, 0);
controls.update();

scene.add(new THREE.AmbientLight(0xffffff, 0.55)); // AMBIENT_LIGHT
const sun = new THREE.DirectionalLight(0xffffff, 0.9);
sun.position.set(-0.4, 1.0, 0.6); // LIGHT_DIRECTION (-0.4,-0.6,1) 基系 → three (x, z, -y)
scene.add(sun);

// 基坐标系根组：组内坐标 = 基系 (x, y, z)，Z 向上
const baseGroup = new THREE.Group();
baseGroup.rotation.x = -Math.PI / 2;
scene.add(baseGroup);
// 地面参考网格（three 世界 XZ 平面 = 基系 XY 平面）
const grid = new THREE.GridHelper(2, 20, 0x555555, 0x3a3a3a);
grid.position.y = -0.001;
scene.add(grid);

function resize() {
  const w = container.clientWidth;
  const h = container.clientHeight;
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
  glRenderer.setSize(w, h);
}
window.addEventListener("resize", resize);
resize();

// ---------- 场景实体（几何尺寸来自视图 geometry，buildScene 首次视图到达时构建） ----------

let tableMesh = null;
let trayGroup = null;
let trayBoard = null;
let slotMeshes = {}; // color -> 槽色块（托盘局部系）
let blockMeshes = {}; // color -> 方块 mesh（直接挂 baseGroup，位置用基系 pose3d）
let cardMeshes = {}; // slot_index -> { mesh, texture }

function buildScene(geometry) {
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

  tableMesh = new THREE.Mesh(
    new THREE.PlaneGeometry(table_half_extent * 2, table_half_extent * 2),
    new THREE.MeshLambertMaterial({ color: TABLE_COLOR })
  );
  tableMesh.userData.drag = { kind: "workbench" };
  baseGroup.add(tableMesh);

  // 托盘组原点 = 板心（= 视图 tray.pose3d），板/槽色块画在组局部系
  trayGroup = new THREE.Group();
  trayGroup.userData.drag = { kind: "tray" };
  trayBoard = new THREE.Mesh(
    new THREE.BoxGeometry(plate_half_x * 2, plate_half_y * 2, plate_thickness),
    new THREE.MeshLambertMaterial({ color: TRAY_BOARD_COLOR })
  );
  trayGroup.add(trayBoard);
  baseGroup.add(trayGroup);

  slotMeshes = {};
  for (const [color, rgb] of Object.entries(COLOR_RGB)) {
    const patch = new THREE.Mesh(
      new THREE.PlaneGeometry(slot_patch_half * 2, slot_patch_half * 2),
      new THREE.MeshBasicMaterial({ color: rgb })
    );
    patch.position.z = plate_thickness / 2 + 0.0005; // 略高于板面
    trayGroup.add(patch);
    slotMeshes[color] = patch;
  }

  blockMeshes = {};
  for (const [color, rgb] of Object.entries(COLOR_RGB)) {
    const mesh = new THREE.Mesh(
      new THREE.BoxGeometry(block_edge, block_edge, block_edge),
      new THREE.MeshLambertMaterial({ color: rgb })
    );
    mesh.userData.drag = { kind: "block", color };
    baseGroup.add(mesh);
    blockMeshes[color] = mesh;
  }

  cardMeshes = {};
  for (const slot of [1, 2]) {
    const mesh = new THREE.Mesh(
      new THREE.PlaneGeometry(card_half_x * 2, card_half_y * 2),
      new THREE.MeshBasicMaterial({ color: 0xf5f5f5 })
    );
    mesh.userData.drag = { kind: "card", slot };
    baseGroup.add(mesh);
    cardMeshes[slot] = { mesh, texture: null };
  }
}

// 占位卡贴图：白底黑框 + TASK n（对齐 renderer.py 的占位卡观感）
function placeholderCardTexture(slot) {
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

function refreshCardTexture(slot) {
  const entry = cardMeshes[slot];
  cardTextureLoader.load(
    `/api/cards/${slot}/image?t=${Date.now()}`,
    (texture) => {
      entry.texture = texture;
      entry.mesh.material.map = texture;
      entry.mesh.material.color.set(0xffffff);
      entry.mesh.material.needsUpdate = true;
    },
    undefined,
    () => {
      entry.texture = placeholderCardTexture(slot);
      entry.mesh.material.map = entry.texture;
      entry.mesh.material.color.set(0xffffff);
      entry.mesh.material.needsUpdate = true;
    }
  );
}

// 工具头：法兰盘 + 吸盘柱 + 吸嘴 + 相机盒（组合体，随视图法兰位姿移动）
// 方向约定（issue #456 / ADR 0018）：法兰朝下工作姿态 (0,1,0,0) 的旋转矩阵为
// diag(1,-1,-1)，即法兰局部 +Z = 基系下方（工作方向）。吸盘柱/吸嘴画在局部 +Z 侧
// （朝下）；相机盒按视图安装偏移 (dx,dy,dz) 摆放。吸盘安装几何（安装点/轴向量/
// 静止长度/唇边半径）由服务端视图逐帧给出（view.toolhead.suction），前端不重复解算。
const cardTextureLoader = new THREE.TextureLoader();
const toolheadGroup = new THREE.Group();
const flangeDiscGeom = new THREE.CylinderGeometry(0.025, 0.025, 0.012, 24);
flangeDiscGeom.rotateX(Math.PI / 2); // 圆柱轴 Y → 局部 Z
const flangeDisc = new THREE.Mesh(
  flangeDiscGeom,
  new THREE.MeshLambertMaterial({ color: FLANGE_COLOR })
);
toolheadGroup.add(flangeDisc);
// 吸盘柱：单位长度几何（轴已烘焙到局部 +Z），每帧按视图轴向/长度缩放重摆
const suctionColumnGeom = new THREE.CylinderGeometry(0.006, 0.006, 1, 12);
suctionColumnGeom.rotateX(Math.PI / 2);
const suctionColumn = new THREE.Mesh(
  suctionColumnGeom,
  new THREE.MeshLambertMaterial({ color: SUCTION_COLOR })
);
toolheadGroup.add(suctionColumn);
// 吸嘴：单位半径圆盘（轴烘焙到局部 +Z），半径按视图 tip_radius 缩放
const suctionTipGeom = new THREE.CylinderGeometry(1, 1, 0.006, 16);
suctionTipGeom.rotateX(Math.PI / 2);
const suctionTip = new THREE.Mesh(
  suctionTipGeom,
  new THREE.MeshLambertMaterial({ color: SUCTION_COLOR })
);
toolheadGroup.add(suctionTip);
const cameraBox = new THREE.Mesh(
  new THREE.BoxGeometry(0.03, 0.02, 0.025),
  new THREE.MeshLambertMaterial({ color: CAMERA_BOX_COLOR })
);
toolheadGroup.add(cameraBox);
baseGroup.add(toolheadGroup);

// ---------- 视图 → 场景（纯渲染：直接消费视图 pose3d / 基系坐标） ----------

let latestView = null;

// RPY 显示：复用 three.js 四元数→欧拉角（'ZYX' 序 = 标准 RPY 语义，与旧手写公式
// 逐位一致——issue #482 删除手写四元数换算，改用库内实现），前端不再重复旋转数学。
function flangeRpyDeg(qw, qx, qy, qz) {
  const e = new THREE.Euler().setFromQuaternion(new THREE.Quaternion(qx, qy, qz, qw), "ZYX");
  return [
    THREE.MathUtils.radToDeg(e.x).toFixed(1),
    THREE.MathUtils.radToDeg(e.y).toFixed(1),
    THREE.MathUtils.radToDeg(e.z).toFixed(1),
  ];
}

function applyView(view) {
  latestView = view;
  const wb = view.workbench;

  // 台面（基系位姿）
  tableMesh.position.set(wb.x, wb.y, 0);
  tableMesh.rotation.z = wb.yaw;

  // 托盘：pose3d 直接摆基系位姿（含板心高度与姿态）；槽色块在托盘局部系
  trayGroup.position.set(view.tray.pose3d.x, view.tray.pose3d.y, view.tray.pose3d.z);
  trayGroup.quaternion.set(view.tray.pose3d.qx, view.tray.pose3d.qy, view.tray.pose3d.qz, view.tray.pose3d.qw);
  for (const slot of view.tray.slots) {
    // 槽心（工作台局部系）→ 托盘局部系（trayGroup 已带托盘位姿）
    const dx = slot.x - view.tray.x;
    const dy = slot.y - view.tray.y;
    const tc = Math.cos(view.tray.yaw);
    const ts = Math.sin(view.tray.yaw);
    slotMeshes[slot.color].position.x = tc * dx + ts * dy;
    slotMeshes[slot.color].position.y = -ts * dx + tc * dy;
  }

  // 任务卡：基系坐标 + 基系 yaw（含卡面高度 z）
  for (const card of view.task_cards) {
    const entry = cardMeshes[card.slot_index];
    entry.mesh.position.set(card.base_x, card.base_y, card.z);
    entry.mesh.rotation.z = card.base_yaw;
  }

  // 方块：基系 3D 位姿（含真实 z 与翻倒姿态，四元数直接可用，three.js 序 x/y/z/w）
  for (const block of view.blocks) {
    const mesh = blockMeshes[block.color];
    mesh.position.set(block.pose3d.x, block.pose3d.y, block.pose3d.z);
    mesh.quaternion.set(block.pose3d.qx, block.pose3d.qy, block.pose3d.qz, block.pose3d.qw);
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

  // 相机盒：安装偏移位置 + 光轴倾角（RPY Z-Y-X 序 yaw=0 → q = qy⊗qx）
  const cam = view.toolhead.camera;
  cameraBox.position.set(cam.dx, cam.dy, cam.dz);
  cameraBox.quaternion
    .setFromAxisAngle(new THREE.Vector3(0, 1, 0), cam.ry)
    .multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), cam.rx));

  // 状态栏
  const [rx, ry, rz] = flangeRpyDeg(flange.qw, flange.qx, flange.qy, flange.qz);
  document.getElementById("status").textContent =
    `法兰 x=${flange.x.toFixed(3)} y=${flange.y.toFixed(3)} z=${flange.z.toFixed(3)}\n` +
    `RPY = ${rx}° / ${ry}° / ${rz}°\n` +
    `吸盘持有: ${view.toolhead.holding ?? "无"}\n` +
    `灯光: ${view.toolhead.light_on ? "开" : "关"}\n` +
    `工作台: (${wb.x.toFixed(3)}, ${wb.y.toFixed(3)}) yaw=${((wb.yaw * 180) / Math.PI).toFixed(1)}° ` +
    `${wb.locked ? "已锁定" : "已解锁"}\n` +
    `场景: ${view.scene_locked ? "已锁定（拖拽禁用）" : "未锁定"}`;

  const lockToggle = document.getElementById("lockToggle");
  if (document.activeElement !== lockToggle) lockToggle.checked = wb.locked;

  // 场景锁（issue #457，视图载荷由 app 层附加）：回写开关 + 观察窗禁拖视觉
  const sceneLockToggle = document.getElementById("sceneLockToggle");
  if (document.activeElement !== sceneLockToggle) sceneLockToggle.checked = !!view.scene_locked;
  container.classList.toggle("scene-locked", !!view.scene_locked);
}

// ---------- 裁判模式：拖拽 ----------

const raycaster = new THREE.Raycaster();
const pointerNdc = new THREE.Vector2();
// 拖拽平面 = 基系 z=0（即 three 世界 y=0 平面）
const dragPlane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
let dragging = null; // { kind, color?, slot?, mesh, offset, z }
// 拖拽与提交回写期间冻结视图应用（issue #437）：10Hz 轮询照常应用会把被拖对象
// 反复拉回服务端旧位置，与 pointermove 的本地预览互相覆盖形成闪动。
let viewFrozen = false;
let viewEpoch = 0; // 开始/结束拖拽时递增，作废拖拽期间发出的在途轮询

function pickDraggable(event) {
  const rect = glRenderer.domElement.getBoundingClientRect();
  pointerNdc.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
  pointerNdc.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
  raycaster.setFromCamera(pointerNdc, camera);
  const candidates = [tableMesh, trayBoard, ...Object.values(blockMeshes), ...Object.values(cardMeshes).map((e) => e.mesh)];
  const hits = raycaster.intersectObjects(candidates, false);
  for (const hit of hits) {
    let obj = hit.object;
    const drag = obj.userData.drag ?? obj.parent?.userData.drag;
    if (!drag) continue;
    // 拖拽允许判定（issue #457，纯逻辑 canDrag）：场景锁 = 总闸（锁全部拖拽）；
    // workbench.locked 只锁工作台；服务端对拖拽端点另有 409 兜底
    if (!canDrag(drag.kind, { sceneLocked: !!latestView?.scene_locked, workbenchLocked: !!latestView?.workbench.locked })) {
      return null;
    }
    if (drag.kind === "block" && latestView?.toolhead.holding === drag.color) return null;
    return { ...drag, mesh: obj };
  }
  return null;
}

function dragPointToBase(event) {
  // 拖拽平面交点（基系 x/y）：three 世界 (X,Y,Z) → 基系 (X, -Z, Y)
  const rect = glRenderer.domElement.getBoundingClientRect();
  pointerNdc.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
  pointerNdc.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
  raycaster.setFromCamera(pointerNdc, camera);
  const point = new THREE.Vector3();
  if (!raycaster.ray.intersectPlane(dragPlane, point)) return null;
  return { bx: point.x, by: -point.z };
}

// 拖拽提交专用换算：基系点 → 工作台局部系（仅松手回传用，POST 载荷不变 = 局部系
// x/y/yaw）。换算本体在 panel_logic.submitLocal（node 单测覆盖）；渲染路径已无任何
// 换算（纯消费视图 pose3d/基系坐标），这是唯一保留的基系↔局部系变换，用于把
// 拖拽落点转成 POST 载荷。

glRenderer.domElement.addEventListener("pointerdown", (event) => {
  if (event.button !== 0) return;
  const picked = pickDraggable(event);
  if (!picked) return;
  const base = dragPointToBase(event);
  if (!base) return;
  const wb = latestView.workbench;
  // 对象中心（基系）→ 建立拖拽会话（纯逻辑）：记录抓取偏移（中心跟随鼠标不吸附，
  // #441）+ 当前渲染 z。z 拖拽全程保持（#443：pointermove 不得把 z 置 0，方块立台
  // 不沉；托盘/任务卡/工作台 z 语义不变）
  let center;
  if (picked.kind === "workbench") {
    center = { x: wb.x, y: wb.y };
    // 记录跟随对象（托盘/方块/任务卡）相对工作台中心的基系偏移：拖拽期间按偏移
    // 直接摆绝对位置，不累计增量——增量累加会随每次 pointermove 漂移（issue #441）
    picked.rel = {
      tray: { x: trayGroup.position.x - wb.x, y: trayGroup.position.y - wb.y },
      blocks: Object.fromEntries(
        Object.entries(blockMeshes).map(([color, mesh]) => [
          color,
          { x: mesh.position.x - wb.x, y: mesh.position.y - wb.y },
        ])
      ),
      cards: Object.fromEntries(
        Object.entries(cardMeshes).map(([slot, entry]) => [
          slot,
          { x: entry.mesh.position.x - wb.x, y: entry.mesh.position.y - wb.y },
        ])
      ),
    };
  } else if (picked.kind === "tray") {
    center = { x: latestView.tray.pose3d.x, y: latestView.tray.pose3d.y };
  } else if (picked.kind === "block") {
    const block = latestView.blocks.find((b) => b.color === picked.color);
    center = { x: block.pose3d.x, y: block.pose3d.y };
  } else if (picked.kind === "card") {
    const card = latestView.task_cards.find((k) => k.slot_index === picked.slot);
    center = { x: card.base_x, y: card.base_y };
  }
  const session = createDragSession(picked.kind, center.x, center.y, base.bx, base.by, picked.mesh.position.z);
  dragging = { ...picked, ...session };
  viewFrozen = true;
  viewEpoch += 1;
  controls.enabled = false;
  // 指针捕获：拖出画布也能收到 pointermove/pointerup，避免松手事件丢失卡住冻结态
  glRenderer.domElement.setPointerCapture(event.pointerId);
});

glRenderer.domElement.addEventListener("pointermove", (event) => {
  if (!dragging) return;
  const base = dragPointToBase(event);
  if (!base) return;
  // 本地即时预览（纯逻辑 dragMove）：对象中心（基系）= 鼠标点 + 按下时的抓取偏移，
  // z 全程保持按下值（#443 回归：不得把 z 置 0）；正式写世界在 pointerup。工作台
  // 刚体平移时托盘/方块/任务卡按按下时记录的相对偏移直接摆绝对位置（不累计增量，
  // 避免漂移，issue #441）
  const center = dragMove(dragging, base.bx, base.by);
  if (dragging.kind === "workbench") {
    const rel = dragging.rel;
    tableMesh.position.set(center.x, center.y, 0);
    trayGroup.position.set(center.x + rel.tray.x, center.y + rel.tray.y, trayGroup.position.z);
    for (const [color, mesh] of Object.entries(blockMeshes)) {
      const r = rel.blocks[color];
      mesh.position.set(center.x + r.x, center.y + r.y, mesh.position.z);
    }
    for (const [slot, entry] of Object.entries(cardMeshes)) {
      const r = rel.cards[slot];
      entry.mesh.position.set(center.x + r.x, center.y + r.y, entry.mesh.position.z);
    }
  } else {
    // 托盘板挂 trayGroup（拖组原点）；方块/任务卡直挂 baseGroup（拖自身）
    const mesh = dragging.mesh.parent === trayGroup ? trayGroup : dragging.mesh;
    mesh.position.set(center.x, center.y, center.z);
  }
});

async function postJson(url, body) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const detail = (await response.json().catch(() => null))?.detail ?? response.statusText;
    throw new Error(`${url} 失败: ${detail}`);
  }
  return response.json();
}

// 裁判 POST 返回体 = 面板视图载荷（唯一消费者是本前端，sim 内部通道）：直接应用
// 响应省一次轮询往返；失败抛给调用方（上层 try/catch 或按钮 handler 各自处理）。
async function postView(url, body) {
  const view = await postJson(url, body);
  applyView(view);
  return view;
}

glRenderer.domElement.addEventListener("pointerup", async (event) => {
  if (!dragging) return;
  const target = dragging;
  dragging = null;
  controls.enabled = true;
  viewEpoch += 1; // 作废拖拽期间发出的在途轮询，防止旧视图在解冻后覆盖新状态
  const base = dragPointToBase(event);
  if (!base || !latestView) {
    viewEpoch += 1;
    viewFrozen = false;
    await pollView();
    return;
  }
  const wb = latestView.workbench;
  // 落点与预览一致：对象中心（基系）= 松手点 + 按下时的抓取偏移（#441，
  // 纯逻辑 dragPreviewCenter）
  const center = dragPreviewCenter(base.bx, base.by, target.offset);
  try {
    if (target.kind === "workbench") {
      await postView("/api/workbench/move", { x: center.x, y: center.y, yaw: wb.yaw });
    } else if (target.kind === "block") {
      const block = latestView.blocks.find((b) => b.color === target.color);
      const local = submitLocal(wb, center);
      await postView(`/api/blocks/${target.color}/move`, { x: local.x, y: local.y, yaw: block.yaw });
    } else if (target.kind === "tray") {
      const local = submitLocal(wb, center);
      await postView("/api/tray/move", { x: local.x, y: local.y, yaw: latestView.tray.yaw });
    } else if (target.kind === "card") {
      const card = latestView.task_cards.find((k) => k.slot_index === target.slot);
      const local = submitLocal(wb, center);
      await postView(`/api/cards/${target.slot}/move`, { x: local.x, y: local.y, yaw: card.yaw });
    }
  } catch (error) {
    console.error(error);
  }
  // 写回后强制应用一次最新视图（POST 失败时也由此从服务端恢复），再解除冻结；
  // 解冻前再递增 epoch，作废冻结期间发出的在途轮询，防旧视图延后到达覆盖新状态
  await pollView({ force: true });
  viewEpoch += 1;
  viewFrozen = false;
});

glRenderer.domElement.addEventListener("pointercancel", () => {
  if (!dragging) return;
  dragging = null;
  controls.enabled = true;
  viewEpoch += 1;
  viewFrozen = false;
  pollView();
});

// ---------- 裁判模式：按钮与表单 ----------

document.getElementById("lockToggle").addEventListener("change", async (event) => {
  await postView("/api/workbench/lock", { locked: event.target.checked });
});

// 场景锁定键（issue #457）：会话态场景锁 = 拖拽总闸（机械臂控制不受限）
document.getElementById("sceneLockToggle").addEventListener("change", async (event) => {
  await postView("/api/scene/lock", { locked: event.target.checked });
});

// ---------- 机械臂控制（issue #457） ----------

function readNum(id) {
  return Number(document.getElementById(id).value);
}

// 点动按钮盘（12 个）：每行 = 减 / 轴名 / 加；一次点击走一步（POST /api/arm/jog，
// 运动中再发命令经服务端执行器锁排队，与 TCP 同语义）。步长/挡位由 panel_logic
// 纯逻辑 jogRequest 组装（平移 mm / 旋转 °，node 单测覆盖）。
function makeJogButton(axis, dir, glyph) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "jog-btn";
  btn.textContent = glyph;
  btn.title = `${axis.toUpperCase()}${dir > 0 ? "+" : "-"}`;
  btn.addEventListener("click", () => jogAxis(axis, dir));
  return btn;
}

const jogPad = document.getElementById("jogPad");
for (const axis of JOG_AXES) {
  const row = document.createElement("div");
  row.className = "jog-row";
  const minus = makeJogButton(axis, -1, "−");
  const label = document.createElement("span");
  label.className = "jog-axis";
  label.textContent = axis.toUpperCase();
  const plus = makeJogButton(axis, 1, "+");
  row.append(minus, label, plus);
  jogPad.appendChild(row);
}

async function jogAxis(axis, dir) {
  try {
    await postView(
      "/api/arm/jog",
      jogRequest(axis, dir, readNum("transStepSelect"), readNum("rotStepSelect"), document.getElementById("gearSelect").value)
    );
  } catch (error) {
    console.error(error);
  }
}

// 直达：读取当前法兰位姿填入输入框（mm / °，与真机 GUI ArmMovePanel readCurrent 同口径）
document.getElementById("readPoseBtn").addEventListener("click", () => {
  const flange = latestView?.toolhead.flange;
  if (!flange) return;
  document.getElementById("gotoX").value = (flange.x * 1000).toFixed(1);
  document.getElementById("gotoY").value = (flange.y * 1000).toFixed(1);
  document.getElementById("gotoZ").value = (flange.z * 1000).toFixed(1);
  const [rx, ry, rz] = flangeRpyDeg(flange.qw, flange.qx, flange.qy, flange.qz);
  document.getElementById("gotoRX").value = rx;
  document.getElementById("gotoRY").value = ry;
  document.getElementById("gotoRZ").value = rz;
});

// 直达执行（固定 FAST 挡，服务端决定）：前端 UI 用 mm/°，换算交给 panel_logic.gotoRequest
document.getElementById("gotoBtn").addEventListener("click", async () => {
  try {
    await postView(
      "/api/arm/goto",
      gotoRequest({
        x: readNum("gotoX"), y: readNum("gotoY"), z: readNum("gotoZ"),
        rx: readNum("gotoRX"), ry: readNum("gotoRY"), rz: readNum("gotoRZ"),
      })
    );
  } catch (error) {
    console.error(error);
  }
});

// ---------- 工具头安装参数调参（issue #469） ----------

// 滑块 + 数值输入双控：数值输入是权威值（不预设硬边界，可超出滑块宽松范围），
// 滑块拖动本地即时同步数值、松手才发 POST（吸盘 rematerialize 重建引擎场景较重，
// 拖动过程不刷屏）。载荷组装/参数分组在 panel_logic 纯逻辑（node 单测覆盖）。
const mountValues = {}; // 平铺键 `camera.dx` → 数值（权威值，数值输入为准）
const mountParamByKey = {}; // 平铺键 → 参数定义（滑块范围/步长，panel_logic MOUNT_GROUPS）
const mountSliders = {}; // 平铺键 → range 元素
const mountNumbers = {}; // 平铺键 → number 元素

function mountStatus(text) {
  document.getElementById("mountStatus").textContent = text ?? "";
}

function buildMountPanel() {
  const panel = document.getElementById("mountPanel");
  for (const group of MOUNT_GROUPS) {
    const title = document.createElement("div");
    title.className = "mount-group-title";
    title.textContent = group.title;
    panel.appendChild(title);
    for (const p of group.params) {
      const key = `${group.key}.${p.key}`;
      mountParamByKey[key] = p;
      const row = document.createElement("div");
      row.className = "mount-row";
      const label = document.createElement("span");
      label.className = "mount-label";
      label.textContent = p.label;
      const slider = document.createElement("input");
      slider.type = "range";
      slider.min = String(p.min);
      slider.max = String(p.max);
      slider.step = String(p.step);
      const number = document.createElement("input");
      number.type = "number";
      number.step = String(p.step);
      number.value = "0";
      mountSliders[key] = slider;
      mountNumbers[key] = number;
      slider.addEventListener("input", () => {
        number.value = slider.value;
        mountValues[key] = Number(slider.value);
      });
      slider.addEventListener("change", () => {
        number.value = slider.value;
        mountValues[key] = Number(slider.value);
        submitMountChange();
      });
      number.addEventListener("change", () => {
        const value = Number(number.value);
        slider.value = String(Math.min(p.max, Math.max(p.min, value)));
        mountValues[key] = value;
        submitMountChange();
      });
      row.append(label, slider, number);
      panel.appendChild(row);
    }
  }
}

// 回读当前运行态参数（GET /api/toolhead/mount）填充滑块/数值输入：初始化与调参失败
// 复位共用（服务端拒绝后回读权威值，清除被拒的非法输入）。
async function fetchMount() {
  const data = await fetch("/api/toolhead/mount").then((r) => r.json());
  for (const [key, value] of Object.entries(flattenMountResponse(data))) {
    mountValues[key] = value;
    const p = mountParamByKey[key];
    mountSliders[key].value = String(Math.min(p.max, Math.max(p.min, value)));
    mountNumbers[key].value = String(value);
  }
}

// 调参提交：吸盘参数经 rematerialize 重建引擎场景、相机参数字段直写，即时生效不
// 落盘（保存是独立按钮）。返回体 = 面板视图载荷（3D 工具头几何随新参数重画）。
// 运动中拒调/非法值由服务端 409/422 透出，失败后回读权威值复位。
async function submitMountChange() {
  try {
    mountStatus("");
    applyView(await postJson("/api/toolhead/mount", mountRequest(mountValues)));
  } catch (error) {
    mountStatus(error.message);
    await fetchMount();
  }
}

document.getElementById("mountSaveBtn").addEventListener("click", async () => {
  try {
    mountStatus("");
    applyView(await postJson("/api/toolhead/mount/save", {}));
    mountStatus("已保存到 simulator.yaml");
  } catch (error) {
    mountStatus(error.message);
  }
});

document.getElementById("mountReloadBtn").addEventListener("click", async () => {
  try {
    mountStatus("");
    applyView(await postJson("/api/toolhead/mount/reload", {}));
    await fetchMount(); // 滑块回读文件值
    mountStatus("已重置为文件值");
  } catch (error) {
    mountStatus(error.message);
  }
});

document.getElementById("randomizeBtn").addEventListener("click", async () => {
  const raw = document.getElementById("seedInput").value.trim();
  await postView("/api/randomize", { seed: raw === "" ? null : Number(raw) });
});

document.getElementById("resetBtn").addEventListener("click", async () => {
  await postView("/api/reset", {});
  refreshCardTexture(1);
  refreshCardTexture(2);
});

for (const slot of [1, 2]) {
  document.getElementById(`card${slot}File`).addEventListener("change", async (event) => {
    const file = event.target.files[0];
    if (!file) return;
    // 裸字节体上传（服务端 python-multipart 不可用，约定见 app.py docstring）
    const response = await fetch(`/api/cards/${slot}/image`, { method: "POST", body: file });
    if (!response.ok) {
      console.error(`任务卡 ${slot} 图片上传失败: ${response.statusText}`);
    } else {
      applyView(await response.json()); // 上传返回体 = 视图载荷
    }
    refreshCardTexture(slot);
  });
}

// ---------- 轮询 ----------

async function pollView({ force = false } = {}) {
  const epoch = viewEpoch;
  try {
    const response = await fetch("/api/panel/view");
    // 冻结期间不应用；epoch 不一致说明请求在拖拽期间发出，解冻后也不得覆盖新状态
    // （issue #437，判定本体在 panel_logic.shouldApplyPoll，node 单测覆盖）
    if (response.ok && shouldApplyPoll({ epoch, currentEpoch: viewEpoch, frozen: viewFrozen, force })) {
      applyView(await response.json());
    }
  } catch (error) {
    console.error("面板视图轮询失败", error);
  }
}

function refreshCameraFrame() {
  document.getElementById("camera").src = `/api/frame.jpeg?t=${Date.now()}`;
}

// 启动：先取首帧视图（含 geometry）建场景，再起轮询
async function initPanel() {
  try {
    const initial = await fetch("/api/panel/view").then((r) => r.json());
    buildScene(initial.geometry);
    applyView(initial);
  } catch (error) {
    console.error("面板视图初始化失败", error);
  }
  buildMountPanel();
  fetchMount().catch((error) => console.error("工具头安装参数回读失败", error));
  setInterval(pollView, VIEW_INTERVAL_MS);
  setInterval(refreshCameraFrame, FRAME_INTERVAL_MS);
  refreshCardTexture(1);
  refreshCardTexture(2);
  pollView();
  refreshCameraFrame();
}
initPanel();

function animate() {
  requestAnimationFrame(animate);
  controls.update();
  glRenderer.render(scene, camera);
}
animate();
