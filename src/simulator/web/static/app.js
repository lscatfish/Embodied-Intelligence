// 仿真 Web 面板前端（issue #407）：three.js 3D 观察窗 + 腕部相机 + 裁判模式。
// 无构建原生 ES module；three.js 由 importmap 指向本地 vendor（见 web/README.md）。
//
// 坐标约定：快照中的位姿全部在机器人基坐标系（Z 向上，米）或工作台局部系；
// three.js 默认 Y 向上，这里用根组 rotation.x = -π/2 把基系 (x,y,z) 映射为
// three 世界 (x, z, -y)，组内一切坐标直接用基系数值，不另做换算。
//
// 几何/颜色常量与服务端 renderer.py 对齐（台面/托盘板/任务卡尺寸、六色 BGR
// 转 RGB）；前端只是观察窗，不改服务端渲染语义。

import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

window.__panelReady = true;

// ---------- 与服务端对齐的常量（renderer.py / world.py / spring.py） ----------
const BLOCK_EDGE = 0.03;
const TABLE_HALF_EXTENT = 0.6;
// 托盘板近似 A4（210×297mm，长边沿 x），槽色块 30mm 与方块同尺寸（issue #441）
const TRAY_BOARD_HALF_X = 0.1485;
const TRAY_BOARD_HALF_Y = 0.105;
const TRAY_BOARD_THICKNESS = 0.006;
const CARD_HALF_X = 0.06;
const CARD_HALF_Y = 0.045;
const CARD_Z = 0.001;
const SLOT_PATCH_HALF = 0.015;

// 六色（renderer.py BLOCK_FACE_BGR 的 BGR → RGB）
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

// 轮询节奏：快照 10Hz，相机图 ~2Hz（V1 轮询即可，理由见 app.py 模块 docstring）
const SNAPSHOT_INTERVAL_MS = 100;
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

// ---------- 场景实体 ----------

const tableMesh = new THREE.Mesh(
  new THREE.PlaneGeometry(TABLE_HALF_EXTENT * 2, TABLE_HALF_EXTENT * 2),
  new THREE.MeshLambertMaterial({ color: TABLE_COLOR })
);
tableMesh.userData.drag = { kind: "workbench" };
baseGroup.add(tableMesh);

const trayGroup = new THREE.Group();
trayGroup.userData.drag = { kind: "tray" };
const trayBoard = new THREE.Mesh(
  new THREE.BoxGeometry(TRAY_BOARD_HALF_X * 2, TRAY_BOARD_HALF_Y * 2, TRAY_BOARD_THICKNESS),
  new THREE.MeshLambertMaterial({ color: TRAY_BOARD_COLOR })
);
trayBoard.position.z = TRAY_BOARD_THICKNESS / 2;
trayGroup.add(trayBoard);
baseGroup.add(trayGroup);

const slotMeshes = {}; // color -> 槽色块（托盘局部系槽心，由快照 slots 换算）
for (const [color, rgb] of Object.entries(COLOR_RGB)) {
  const patch = new THREE.Mesh(
    new THREE.PlaneGeometry(SLOT_PATCH_HALF * 2, SLOT_PATCH_HALF * 2),
    new THREE.MeshBasicMaterial({ color: rgb })
  );
  patch.position.z = TRAY_BOARD_THICKNESS + 0.0005;
  trayGroup.add(patch);
  slotMeshes[color] = patch;
}

const blockMeshes = {}; // color -> 方块 mesh（直接挂 baseGroup，位置用基系）
for (const [color, rgb] of Object.entries(COLOR_RGB)) {
  const mesh = new THREE.Mesh(
    new THREE.BoxGeometry(BLOCK_EDGE, BLOCK_EDGE, BLOCK_EDGE),
    new THREE.MeshLambertMaterial({ color: rgb })
  );
  mesh.userData.drag = { kind: "block", color };
  baseGroup.add(mesh);
  blockMeshes[color] = mesh;
}

const cardMeshes = {}; // slot_index -> { mesh, texture }
const cardTextureLoader = new THREE.TextureLoader();
for (const slot of [1, 2]) {
  const mesh = new THREE.Mesh(
    new THREE.PlaneGeometry(CARD_HALF_X * 2, CARD_HALF_Y * 2),
    new THREE.MeshBasicMaterial({ color: 0xf5f5f5 })
  );
  mesh.userData.drag = { kind: "card", slot };
  baseGroup.add(mesh);
  cardMeshes[slot] = { mesh, texture: null };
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

// 工具头：法兰盘 + 吸盘柱 + 吸嘴 + 相机盒（组合体，随快照法兰位姿移动）
// 方向约定（issue #456 / ADR 0018）：法兰朝下工作姿态 (0,1,0,0) 的旋转矩阵为
// diag(1,-1,-1)，即法兰局部 +Z = 基系下方（工作方向）。吸盘柱/吸嘴画在局部 +Z 侧
// （朝下）；相机盒按快照安装偏移 (dx,dy,dz) 摆放。吸盘安装几何（安装点/轴向量/
// 静止长度/唇边半径）由服务端快照逐帧给出（snap.toolhead.suction），前端不重复解算。
const toolheadGroup = new THREE.Group();
const flangeDiscGeom = new THREE.CylinderGeometry(0.025, 0.025, 0.012, 24);
flangeDiscGeom.rotateX(Math.PI / 2); // 圆柱轴 Y → 局部 Z
const flangeDisc = new THREE.Mesh(
  flangeDiscGeom,
  new THREE.MeshLambertMaterial({ color: FLANGE_COLOR })
);
toolheadGroup.add(flangeDisc);
// 吸盘柱：单位长度几何（轴已烘焙到局部 +Z），每帧按快照轴向/长度缩放重摆
const suctionColumnGeom = new THREE.CylinderGeometry(0.006, 0.006, 1, 12);
suctionColumnGeom.rotateX(Math.PI / 2);
const suctionColumn = new THREE.Mesh(
  suctionColumnGeom,
  new THREE.MeshLambertMaterial({ color: SUCTION_COLOR })
);
toolheadGroup.add(suctionColumn);
// 吸嘴：单位半径圆盘（轴烘焙到局部 +Z），半径按快照 tip_radius 缩放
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

// ---------- 快照 → 场景 ----------

let latestSnapshot = null;

// 工作台局部系 ↔ 基坐标系换算（基于最新快照的工作台位姿，纯 yaw 平面刚体变换）
function tableToBase(x, y) {
  const wb = latestSnapshot.workbench;
  const c = Math.cos(wb.yaw);
  const s = Math.sin(wb.yaw);
  return [wb.x + c * x - s * y, wb.y + s * x + c * y];
}

function baseToTable(bx, by) {
  const wb = latestSnapshot.workbench;
  const c = Math.cos(wb.yaw);
  const s = Math.sin(wb.yaw);
  const dx = bx - wb.x;
  const dy = by - wb.y;
  return [c * dx + s * dy, -s * dx + c * dy];
}

function quaternionToRpyDeg(qw, qx, qy, qz) {
  const sinr = 2 * (qw * qx + qy * qz);
  const cosr = 1 - 2 * (qx * qx + qy * qy);
  const rx = Math.atan2(sinr, cosr);
  const sinp = 2 * (qw * qy - qz * qx);
  const ry = Math.abs(sinp) >= 1 ? Math.sign(sinp) * (Math.PI / 2) : Math.asin(sinp);
  const siny = 2 * (qw * qz + qx * qy);
  const cosy = 1 - 2 * (qy * qy + qz * qz);
  const rz = Math.atan2(siny, cosy);
  const deg = (r) => ((r * 180) / Math.PI).toFixed(1);
  return [deg(rx), deg(ry), deg(rz)];
}

function applySnapshot(snap) {
  latestSnapshot = snap;
  const wb = snap.workbench;

  // 台面 / 托盘 / 任务卡 / 方块（局部系 → 基系，基系坐标直接填进 baseGroup）
  tableMesh.position.set(wb.x, wb.y, 0);
  tableMesh.rotation.z = wb.yaw;

  const [trayBx, trayBy] = tableToBase(snap.tray.x, snap.tray.y);
  trayGroup.position.set(trayBx, trayBy, 0);
  trayGroup.rotation.z = snap.tray.yaw + wb.yaw;
  for (const slot of snap.tray.slots) {
    // 槽心回到托盘局部系放 patch（trayGroup 已带托盘位姿）
    const dx = slot.x - snap.tray.x;
    const dy = slot.y - snap.tray.y;
    const tc = Math.cos(snap.tray.yaw);
    const ts = Math.sin(snap.tray.yaw);
    slotMeshes[slot.color].position.x = tc * dx + ts * dy;
    slotMeshes[slot.color].position.y = -ts * dx + tc * dy;
  }

  for (const card of snap.task_cards) {
    const [bx, by] = tableToBase(card.x, card.y);
    const entry = cardMeshes[card.slot_index];
    entry.mesh.position.set(bx, by, CARD_Z);
    entry.mesh.rotation.z = card.yaw + wb.yaw;
  }

  const flange = snap.toolhead.flange;
  for (const block of snap.blocks) {
    const [bx, by] = tableToBase(block.x, block.y);
    const mesh = blockMeshes[block.color];
    let zCenter = BLOCK_EDGE / 2;
    if (block.state === "gripped") {
      // 被吸方块粘吸盘上：顶面 ≈ 无压缩吸嘴尖高度（竖直行程 reach 来自快照）
      const tipZ = Math.max(flange.z - snap.toolhead.suction.reach, BLOCK_EDGE);
      zCenter = tipZ - BLOCK_EDGE / 2;
    }
    mesh.position.set(bx, by, zCenter);
    mesh.rotation.z = block.yaw + wb.yaw;
  }

  // 工具头位姿
  toolheadGroup.position.set(flange.x, flange.y, flange.z);
  toolheadGroup.quaternion.set(flange.qx, flange.qy, flange.qz, flange.qw);

  // 吸盘：按快照安装几何（法兰局部系）摆放——安装点 + 单位轴 × 长度
  const suction = snap.toolhead.suction;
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
  const cam = snap.toolhead.camera;
  cameraBox.position.set(cam.dx, cam.dy, cam.dz);
  cameraBox.quaternion
    .setFromAxisAngle(new THREE.Vector3(0, 1, 0), cam.ry)
    .multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), cam.rx));

  // 状态栏
  const [rx, ry, rz] = quaternionToRpyDeg(flange.qw, flange.qx, flange.qy, flange.qz);
  document.getElementById("status").textContent =
    `法兰 x=${flange.x.toFixed(3)} y=${flange.y.toFixed(3)} z=${flange.z.toFixed(3)}\n` +
    `RPY = ${rx}° / ${ry}° / ${rz}°\n` +
    `吸盘持有: ${snap.toolhead.holding ?? "无"}\n` +
    `灯光: ${snap.toolhead.light_on ? "开" : "关"}\n` +
    `工作台: (${wb.x.toFixed(3)}, ${wb.y.toFixed(3)}) yaw=${((wb.yaw * 180) / Math.PI).toFixed(1)}° ` +
    `${wb.locked ? "已锁定" : "已解锁"}`;

  const lockToggle = document.getElementById("lockToggle");
  if (document.activeElement !== lockToggle) lockToggle.checked = wb.locked;
}

// ---------- 裁判模式：拖拽 ----------

const raycaster = new THREE.Raycaster();
const pointerNdc = new THREE.Vector2();
// 拖拽平面 = 基系 z=0（即 three 世界 y=0 平面）
const dragPlane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
let dragging = null; // { kind, color?, slot?, mesh }
// 拖拽与提交回写期间冻结快照应用（issue #437）：10Hz 轮询照常应用会把被拖对象
// 反复拉回服务端旧位置，与 pointermove 的本地预览互相覆盖形成闪动。
let snapshotFrozen = false;
let snapshotEpoch = 0; // 开始/结束拖拽时递增，作废拖拽期间发出的在途轮询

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
    if (drag.kind === "workbench" && latestSnapshot?.workbench.locked) return null;
    if (drag.kind === "block" && latestSnapshot?.toolhead.holding === drag.color) return null;
    return { ...drag, mesh: obj };
  }
  return null;
}

function dragPointToLocal(event) {
  const rect = glRenderer.domElement.getBoundingClientRect();
  pointerNdc.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
  pointerNdc.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
  raycaster.setFromCamera(pointerNdc, camera);
  const point = new THREE.Vector3();
  if (!raycaster.ray.intersectPlane(dragPlane, point)) return null;
  // three 世界 (X,Y,Z) → 基系 (X, -Z, Y) → 工作台局部系
  const bx = point.x;
  const by = -point.z;
  const [lx, ly] = baseToTable(bx, by);
  return { lx, ly, bx, by };
}

glRenderer.domElement.addEventListener("pointerdown", (event) => {
  if (event.button !== 0) return;
  const picked = pickDraggable(event);
  if (!picked) return;
  const anchor = dragPointToLocal(event);
  if (!anchor) return;
  // 记录抓取偏移：对象中心（基系）− 按下点（基系）。拖动全程保持该偏移，
  // 让对象跟随鼠标移动而中心不吸附到鼠标上（issue #441）
  if (picked.kind === "workbench") {
    const wb = latestSnapshot.workbench;
    picked.offset = { x: wb.x - anchor.bx, y: wb.y - anchor.by };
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
    const [cx, cy] = tableToBase(latestSnapshot.tray.x, latestSnapshot.tray.y);
    picked.offset = { x: cx - anchor.bx, y: cy - anchor.by };
  } else if (picked.kind === "block") {
    const block = latestSnapshot.blocks.find((b) => b.color === picked.color);
    const [cx, cy] = tableToBase(block.x, block.y);
    picked.offset = { x: cx - anchor.bx, y: cy - anchor.by };
  } else if (picked.kind === "card") {
    const card = latestSnapshot.task_cards.find((k) => k.slot_index === picked.slot);
    const [cx, cy] = tableToBase(card.x, card.y);
    picked.offset = { x: cx - anchor.bx, y: cy - anchor.by };
  }
  dragging = picked;
  snapshotFrozen = true;
  snapshotEpoch += 1;
  controls.enabled = false;
  // 指针捕获：拖出画布也能收到 pointermove/pointerup，避免松手事件丢失卡住冻结态
  glRenderer.domElement.setPointerCapture(event.pointerId);
});

glRenderer.domElement.addEventListener("pointermove", (event) => {
  if (!dragging) return;
  const local = dragPointToLocal(event);
  if (!local) return;
  // 本地即时预览：对象中心（基系）= 鼠标点 + 按下时的抓取偏移，直接摆 mesh
  //（正式写世界在 pointerup）
  const centerX = local.bx + dragging.offset.x;
  const centerY = local.by + dragging.offset.y;
  if (dragging.kind === "workbench") {
    // 工作台刚体平移：台面跟到新中心，托盘/方块/任务卡按按下时记录的相对偏移
    // 直接摆绝对位置（不累计增量，避免多次 pointermove 漂移，issue #441）
    const rel = dragging.rel;
    tableMesh.position.set(centerX, centerY, 0);
    trayGroup.position.set(centerX + rel.tray.x, centerY + rel.tray.y, 0);
    for (const [color, mesh] of Object.entries(blockMeshes)) {
      const r = rel.blocks[color];
      mesh.position.set(centerX + r.x, centerY + r.y, mesh.position.z);
    }
    for (const [slot, entry] of Object.entries(cardMeshes)) {
      const r = rel.cards[slot];
      entry.mesh.position.set(centerX + r.x, centerY + r.y, entry.mesh.position.z);
    }
  } else {
    // 托盘板挂 trayGroup（拖组原点）；方块/任务卡直挂 baseGroup（拖自身）
    const mesh = dragging.mesh.parent === trayGroup ? trayGroup : dragging.mesh;
    mesh.position.set(centerX, centerY, 0);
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

glRenderer.domElement.addEventListener("pointerup", async (event) => {
  if (!dragging) return;
  const target = dragging;
  dragging = null;
  controls.enabled = true;
  snapshotEpoch += 1; // 作废拖拽期间发出的在途轮询，防止旧快照在解冻后覆盖新状态
  const local = dragPointToLocal(event);
  if (!local || !latestSnapshot) {
    snapshotEpoch += 1;
    snapshotFrozen = false;
    await pollSnapshot();
    return;
  }
  const wb = latestSnapshot.workbench;
  // 落点与预览一致：对象中心（基系）= 松手点 + 按下时的抓取偏移（issue #441）
  const centerX = local.bx + target.offset.x;
  const centerY = local.by + target.offset.y;
  try {
    if (target.kind === "workbench") {
      await postJson("/api/workbench/move", { x: centerX, y: centerY, yaw: wb.yaw });
    } else if (target.kind === "block") {
      const block = latestSnapshot.blocks.find((b) => b.color === target.color);
      const [lx, ly] = baseToTable(centerX, centerY);
      await postJson(`/api/blocks/${target.color}/move`, { x: lx, y: ly, yaw: block.yaw });
    } else if (target.kind === "tray") {
      const [lx, ly] = baseToTable(centerX, centerY);
      await postJson("/api/tray/move", { x: lx, y: ly, yaw: latestSnapshot.tray.yaw });
    } else if (target.kind === "card") {
      const card = latestSnapshot.task_cards.find((k) => k.slot_index === target.slot);
      const [lx, ly] = baseToTable(centerX, centerY);
      await postJson(`/api/cards/${target.slot}/move`, { x: lx, y: ly, yaw: card.yaw });
    }
  } catch (error) {
    console.error(error);
  }
  // 写回后强制应用一次最新快照，再解除冻结（issue #437）；
  // 解冻前再递增 epoch，作废冻结期间发出的在途轮询，防旧快照延后到达覆盖新状态
  await pollSnapshot({ force: true });
  snapshotEpoch += 1;
  snapshotFrozen = false;
});

glRenderer.domElement.addEventListener("pointercancel", () => {
  if (!dragging) return;
  dragging = null;
  controls.enabled = true;
  snapshotEpoch += 1;
  snapshotFrozen = false;
  pollSnapshot();
});

// ---------- 裁判模式：按钮与表单 ----------

document.getElementById("lockToggle").addEventListener("change", async (event) => {
  await postJson("/api/workbench/lock", { locked: event.target.checked });
  await pollSnapshot();
});

document.getElementById("randomizeBtn").addEventListener("click", async () => {
  const raw = document.getElementById("seedInput").value.trim();
  await postJson("/api/randomize", { seed: raw === "" ? null : Number(raw) });
  await pollSnapshot();
});

document.getElementById("resetBtn").addEventListener("click", async () => {
  await postJson("/api/reset", {});
  refreshCardTexture(1);
  refreshCardTexture(2);
  await pollSnapshot();
});

for (const slot of [1, 2]) {
  document.getElementById(`card${slot}File`).addEventListener("change", async (event) => {
    const file = event.target.files[0];
    if (!file) return;
    // 裸字节体上传（服务端 python-multipart 不可用，约定见 app.py docstring）
    const response = await fetch(`/api/cards/${slot}/image`, { method: "POST", body: file });
    if (!response.ok) console.error(`任务卡 ${slot} 图片上传失败: ${response.statusText}`);
    refreshCardTexture(slot);
    await pollSnapshot();
  });
}

// ---------- 轮询 ----------

async function pollSnapshot({ force = false } = {}) {
  const epoch = snapshotEpoch;
  try {
    const response = await fetch("/api/snapshot");
    // 冻结期间不应用；epoch 不一致说明请求在拖拽期间发出，解冻后也不得覆盖新状态（issue #437）
    if (response.ok && (force || (!snapshotFrozen && epoch === snapshotEpoch))) {
      applySnapshot(await response.json());
    }
  } catch (error) {
    console.error("快照轮询失败", error);
  }
}

function refreshCameraFrame() {
  document.getElementById("camera").src = `/api/frame.jpeg?t=${Date.now()}`;
}

setInterval(pollSnapshot, SNAPSHOT_INTERVAL_MS);
setInterval(refreshCameraFrame, FRAME_INTERVAL_MS);
refreshCardTexture(1);
refreshCardTexture(2);
pollSnapshot();
refreshCameraFrame();

function animate() {
  requestAnimationFrame(animate);
  controls.update();
  glRenderer.render(scene, camera);
}
animate();
