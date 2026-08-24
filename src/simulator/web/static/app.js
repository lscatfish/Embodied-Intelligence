// 仿真 Web 面板前端（issue #407 / #482 / #487 / #752）：three.js 3D 观察窗 + 腕部
// 相机 + 裁判模式。无构建原生 ES module；three.js 由 importmap 指向本地 vendor。
//
// 渲染统一（issue #752）：3D 场景构建/摆位/出图收敛到 scene/ 模块（面板与出图页
// 共用），本文件只做事件监听 → 调纯逻辑 → 摆场景对象：
// - scene/index.js：createScene（渲染骨架 + 灯光 + 基系根组）/ applyView（摆位）；
// - scene/entities.js：实体网格构建（六色 RGB 单一颜色源）+ 工具头；
// - scene/card_texture.js：任务卡贴图（占位卡/刷新）；
// - scene/camera_math.js：相机矩阵纯逻辑（node 单测覆盖）。
// 纯逻辑分层（issue #487）：拖拽交互中不依赖 three.js 的部分抽到 ./panel_logic.js。
//
// 数据源：sim 内部通道 GET /api/panel/view。本前端是纯渲染 + 事件回传，不再自建
// 平行世界模型：渲染消费视图 pose3d/geometry（服务端实体/模块常量单一事实源），
// 拖拽提交仍用工作台局部系 x/y/yaw（POST 载荷不变）。
//
// 坐标约定：视图位姿全部在机器人基坐标系（Z 向上，米）；baseGroup rotation.x =
// -π/2 把基系 (x,y,z) 映射为 three 世界 (x, z, -y)，组内坐标直接用基系数值。

import * as THREE from "three";
import { createScene, applyView as applySceneView } from "./scene/index.js";
import { refreshCardTexture } from "./scene/card_texture.js";
import { LIGHTING_PRESETS, applyLighting, applyWristLight } from "./scene/lights.js";
import { applyMaterials, fetchProfile } from "./scene/materials.js";
import {
  canDrag,
  clampDragPreview,
  computeGrabOffset,
  createDragSession,
  DISTORTION_PARAMS,
  distortionRequest,
  dragHalfSize,
  dragMove,
  dragPreviewCenter,
  flattenDistortionResponse,
  flattenMountResponse,
  gotoRequest,
  jogRequest,
  JOG_AXES,
  lightingOptions,
  lightingRequest,
  materialOptions,
  materialRequest,
  MOUNT_GROUPS,
  mountRequest,
  rotateYawRequest,
  selectionActions,
  shouldApplyPoll,
  shouldRunSuctionPump,
  submitLocal,
  trayRiderOffsets,
} from "./panel_logic.js";

window.__panelReady = true;

// 轮询节奏：视图 10Hz，相机图 ~2Hz（V1 轮询即可，理由见 app.py 模块 docstring）
const VIEW_INTERVAL_MS = 100;
const FRAME_INTERVAL_MS = 500;
const CLICK_SLOP_PX = 5; // 点选阈值：pointerdown→up 位移 ≤ 该值视为点选而非拖拽（issue #503）

// ---------- 渲染骨架（scene/ 模块） ----------

const container = document.getElementById("view3d");
const scene = createScene(container, { width: 800, height: 600, interactive: true });

function resize() {
  const w = container.clientWidth;
  const h = container.clientHeight;
  scene.camera.aspect = w / h;
  scene.camera.updateProjectionMatrix();
  scene.renderer.setSize(w, h);
}
window.addEventListener("resize", resize);
resize();

// ---------- 吸盘工作音（issue #503/#508）：WebAudio 程序合成真空泵抽气声 ----------
// 零素材文件：白噪声 → 带通滤波（泵腔气流"嘶"声）→ 低频振荡调制增益（"噜噜"抽气
// 节奏），听感像小型真空泵连续运转；音量克制（主增益 0.05）。以面板视图 pump_on 为
// 唯一真源（panel_logic.shouldRunSuctionPump 纯判定）：TCP 协议侧抓放经视图轮询
// 同样触发/停止声音。
const PumpAudio = {
  ctx: null,
  nodes: null, // { source, pulse, lfo }：运行中的音源节点；null = 未开播
  ensure() {
    if (!this.ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return false;
      this.ctx = new AC();
    }
    if (this.ctx.state === "suspended") this.ctx.resume();
    return this.ctx.state === "running";
  },
  start() {
    if (this.nodes || !this.ensure()) return;
    const ctx = this.ctx;
    const master = ctx.createGain();
    master.gain.value = 0.05; // 音量克制
    master.connect(ctx.destination);
    // 抽气噪声：白噪声 → 带通滤波
    const bufferSize = Math.floor(ctx.sampleRate * 2);
    const buffer = ctx.createBuffer(1, bufferSize, ctx.sampleRate);
    const data = buffer.getChannelData(0);
    for (let i = 0; i < bufferSize; i += 1) data[i] = Math.random() * 2 - 1;
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.loop = true;
    const filter = ctx.createBiquadFilter();
    filter.type = "bandpass";
    filter.frequency.value = 700;
    filter.Q.value = 0.8;
    source.connect(filter);
    filter.connect(master);
    // 泵体低频脉动：55Hz 正弦 + 12Hz 振荡经深度增益调制幅度（"噜噜"节奏，幅度恒 ≥ 0）
    const pulse = ctx.createOscillator();
    pulse.type = "sine";
    pulse.frequency.value = 55;
    const pulseGain = ctx.createGain();
    pulseGain.gain.value = 0.5;
    const lfo = ctx.createOscillator();
    lfo.frequency.value = 12;
    const lfoDepth = ctx.createGain();
    lfoDepth.gain.value = 0.5;
    lfo.connect(lfoDepth);
    lfoDepth.connect(pulseGain.gain);
    pulse.connect(pulseGain);
    pulseGain.connect(master);
    source.start();
    pulse.start();
    lfo.start();
    this.nodes = { source, pulse, lfo };
  },
  stop() {
    if (!this.nodes) return;
    this.nodes.source.stop();
    this.nodes.pulse.stop();
    this.nodes.lfo.stop();
    this.nodes = null;
  },
};

// pump_on → 播停接线（判定纯逻辑在 panel_logic.shouldRunSuctionPump，本函数只调启停）
function applyPumpSound(view) {
  if (shouldRunSuctionPump(view?.toolhead?.pump_on)) PumpAudio.start();
  else PumpAudio.stop();
}

// 自动播放策略：AudioContext 需用户手势激活——首次任意 pointerdown 时 resume（一次性）
window.addEventListener("pointerdown", () => PumpAudio.ensure(), { once: true });

// ---------- 视图 → 面板（摆位交给 scene/，本处更新面板 UI） ----------

let latestView = null;
// 当前环境光档预设（本地权威，防轮询重复应用）：面板场景即时切换经 change 事件
// POST + applyLighting；轮询带回服务端当前预设（视图载荷 lighting）变化时同步
let currentLighting = null;
// 当前腕部光开关（本地权威，#795 双光源模型）：腕部光唯一源 = DO_00 协议（服务端
// 视图载荷 wrist_light），面板只读——轮询变化时同步 3D 观察窗，无面板写入口
let currentWristLight = null;
// 当前表面材质映射（本地权威，防轮询重复应用，#752 PR-3）：{surface: 档案名}，
// 同 currentLighting 模式——change 事件 POST + applyMaterials；轮询带回服务端
// 当前映射（视图载荷 materials）变化时同步
let currentMaterials = null;

// 环境光档下拉（#795）：选项集合 = Object.keys(LIGHTING_PRESETS)（唯一数据源
// lights.js，不硬编码第二份清单），label 文案由 panel_logic.lightingOptions 映射
function buildLightingSelect() {
  const select = document.getElementById("lightingSelect");
  for (const opt of lightingOptions(Object.keys(LIGHTING_PRESETS))) {
    const option = document.createElement("option");
    option.value = opt.value;
    option.textContent = opt.label;
    select.appendChild(option);
  }
}

// 下拉选中值同步（不触发 change）：用于轮询/切换后回写当前预设
function syncLightingSelect(preset) {
  const select = document.getElementById("lightingSelect");
  if (select.value !== preset) select.value = preset;
}

// ---------- 表面材质（#752 PR-3：桌面下拉，托盘单档不出下拉） ----------

// 下拉选中值同步（不触发 change）：回写当前激活的桌面材质档
function syncMaterialSelect(name) {
  const select = document.getElementById("materialSelect");
  if (name && select.value !== name) select.value = name;
}

// 材质映射是否变化（逐 surface 值比较，不依赖键序）
function materialsChanged(view, current) {
  if (!current) return true;
  return Object.keys(view).some((surface) => (view[surface] ?? null) !== (current[surface] ?? null));
}

// 初始化：GET /api/materials 取清单（available 来自服务端扫描档案目录）→ 逐档
// fetchProfile 取 label（缓存供后续 applyMaterials 复用）→ 填充下拉并选中激活档。
// 前端不硬编码第二份档案清单——清单来自 API、label 来自档案 JSON。
async function fetchMaterials() {
  const data = await fetch("/api/materials").then((r) => r.json());
  const table = data.surfaces?.table;
  if (!table) return;
  const profiles = await Promise.all(table.available.map((name) => fetchProfile(name)));
  const select = document.getElementById("materialSelect");
  for (const opt of materialOptions(profiles)) {
    const option = document.createElement("option");
    option.value = opt.value;
    option.textContent = opt.label;
    select.appendChild(option);
  }
  // 选中服务端当前激活档（视图载荷轮询早已置 currentMaterials，此处最终对齐）
  syncMaterialSelect(table.active ?? currentMaterials?.table ?? null);
}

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
  // 场景摆位（实体首帧按 view.geometry 构建）迁 scene/index.js applyView
  applySceneView(scene, view);
  // 环境光档（#795 双光源模型）：轮询带回服务端当前档（视图载荷 lighting，app 层
  // 附加），变化则面板场景即时 applyLighting（只动环境光层，腕部光不受影响）；
  // 本地 currentLighting 防重复应用（POST 已应用过的值轮询回来不再 apply）
  if (view.lighting && view.lighting !== currentLighting) {
    applyLighting(scene.lights, view.lighting);
    currentLighting = view.lighting;
    syncLightingSelect(view.lighting);
  }
  // 腕部光（#795：DO_00 协议为源）：轮询带回服务端腕部光开关（视图载荷
  // wrist_light），变化则同步 3D 观察窗腕部光层；面板只读，无写入口（状态栏
  // 灯光行反映 toolhead.light_on 同一真源）
  if (typeof view.wrist_light === "boolean" && view.wrist_light !== currentWristLight) {
    applyWristLight(scene.lights, view.wrist_light);
    currentWristLight = view.wrist_light;
  }
  // 表面材质（#752 PR-3）：轮询带回服务端当前映射（视图载荷 materials，app 层附加），
  // 变化则面板场景即时 applyMaterials（面板页与出图页共用 scene/materials.js）。
  // applyMaterials 是 async（档案 fetch，命中缓存零开销）——不阻塞本帧渲染；与
  // change 处理器同序：**apply 成功后**才置 currentMaterials/同步下拉（失败保持
  // 旧态，下一轮轮询 materialsChanged 仍为 true 自动重试），错误走 console.error
  // （与 pollView 失败同款路由，不静默吞）
  if (view.materials && materialsChanged(view.materials, currentMaterials)) {
    const target = view.materials;
    applyMaterials(scene.entities, target, THREE)
      .then(() => {
        currentMaterials = target;
        syncMaterialSelect(target.table ?? null);
      })
      .catch((error) => console.error(error));
  }
  const wb = view.workbench;

  // 状态栏
  const flange = view.toolhead.flange;
  const [rx, ry, rz] = flangeRpyDeg(flange.qw, flange.qx, flange.qy, flange.qz);
  document.getElementById("status").textContent =
    `法兰 x=${flange.x.toFixed(3)} y=${flange.y.toFixed(3)} z=${flange.z.toFixed(3)}\n` +
    `RPY = ${rx}° / ${ry}° / ${rz}°\n` +
    `吸盘持有: ${view.toolhead.holding ?? "无"}\n` +
    `泵: ${view.toolhead.pump_on ? "开" : "关"}\n` +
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

  // 吸盘工作音播停（issue #508）：以视图 pump_on 泵态为唯一真源（TCP 开关同样触发）
  applyPumpSound(view);
  // 吸取按钮随泵态变色（issue #508）：开=绿（.pump-on）、关=默认蓝
  document.getElementById("gripBtn").classList.toggle("pump-on", !!view.toolhead.pump_on);
  // 场景锁变化会改变选中操作按钮可用性（selectionActions，纯逻辑）
  updateSelectionPanel();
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

function sceneEntities() {
  return scene.entities;
}

function pickDraggable(event) {
  const rect = scene.renderer.domElement.getBoundingClientRect();
  pointerNdc.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
  pointerNdc.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
  raycaster.setFromCamera(pointerNdc, scene.camera);
  const entities = sceneEntities();
  const candidates = [
    entities.tableMesh,
    entities.trayBoard,
    ...Object.values(entities.blockMeshes),
    ...Object.values(entities.cardMeshes).map((e) => e.mesh),
  ];
  const hits = raycaster.intersectObjects(candidates, true); // 递归：方块是组（本体+贴纸子网格）
  for (const hit of hits) {
    // 命中的可能是组的子网格（方块本体/贴纸）——向上归一到携带 drag 语义的对象
    // （方块组），后续拖拽摆位一律作用在组上，绝不能动子网格
    let obj = hit.object;
    let drag = obj.userData.drag;
    while (!drag && obj.parent) {
      obj = obj.parent;
      drag = obj.userData.drag;
    }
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
  const rect = scene.renderer.domElement.getBoundingClientRect();
  pointerNdc.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
  pointerNdc.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
  raycaster.setFromCamera(pointerNdc, scene.camera);
  const point = new THREE.Vector3();
  if (!raycaster.ray.intersectPlane(dragPlane, point)) return null;
  return { bx: point.x, by: -point.z };
}

// 拖拽提交专用换算：基系点 → 工作台局部系（仅松手回传用，POST 载荷不变 = 局部系
// x/y/yaw）。换算本体在 panel_logic.submitLocal（node 单测覆盖）；渲染路径已无任何
// 换算（纯消费视图 pose3d/基系坐标），这是唯一保留的基系↔局部系变换，用于把
// 拖拽落点转成 POST 载荷。

scene.renderer.domElement.addEventListener("pointerdown", (event) => {
  if (event.button !== 0) return;
  pointerDownPos = { x: event.clientX, y: event.clientY }; // 点选判定（issue #503）
  const picked = pickDraggable(event);
  if (!picked) return;
  const base = dragPointToBase(event);
  if (!base) return;
  const wb = latestView.workbench;
  const entities = sceneEntities();
  // 对象中心（基系）→ 建立拖拽会话（纯逻辑）：记录抓取偏移（中心跟随鼠标不吸附，
  // #441）+ 当前渲染 z。z 拖拽全程保持（#443：pointermove 不得把 z 置 0，方块立台
  // 不沉；托盘/任务卡/工作台 z 语义不变）
  let center;
  if (picked.kind === "workbench") {
    center = { x: wb.x, y: wb.y };
    // 记录跟随对象（托盘/方块/任务卡）相对工作台中心的基系偏移：拖拽期间按偏移
    // 直接摆绝对位置，不累计增量——增量累加会随每次 pointermove 漂移（issue #441）
    picked.rel = {
      tray: { x: entities.trayGroup.position.x - wb.x, y: entities.trayGroup.position.y - wb.y },
      blocks: Object.fromEntries(
        Object.entries(entities.blockMeshes).map(([color, mesh]) => [
          color,
          { x: mesh.position.x - wb.x, y: mesh.position.y - wb.y },
        ])
      ),
      cards: Object.fromEntries(
        Object.entries(entities.cardMeshes).map(([slot, entry]) => [
          slot,
          { x: entry.mesh.position.x - wb.x, y: entry.mesh.position.y - wb.y },
        ])
      ),
    };
  } else if (picked.kind === "tray") {
    center = { x: latestView.tray.pose3d.x, y: latestView.tray.pose3d.y };
    // 托盘拖拽随动预览（issue #549 前端镜像）：按下时记录"骑板方块"相对托盘中心的
    // 基系偏移，pointermove 按偏移把方块实时跟拖；服务端在松手提交时做权威随动
    picked.riders = trayRiderOffsets(latestView);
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
  scene.controls.enabled = false;
  // 指针捕获：拖出画布也能收到 pointermove/pointerup，避免松手事件丢失卡住冻结态
  scene.renderer.domElement.setPointerCapture(event.pointerId);
});

scene.renderer.domElement.addEventListener("pointermove", (event) => {
  if (!dragging) return;
  const base = dragPointToBase(event);
  if (!base) return;
  const entities = sceneEntities();
  // 本地即时预览（纯逻辑 dragMove）：对象中心（基系）= 鼠标点 + 按下时的抓取偏移，
  // z 全程保持按下值（#443 回归：不得把 z 置 0）；正式写世界在 pointerup。工作台
  // 刚体平移时托盘/方块/任务卡按按下时记录的相对偏移直接摆绝对位置（不累计增量，
  // 避免漂移，issue #441）
  // 拖拽钳制前端镜像（issue #503）：预览中心钳到隐形围栏内（工作台局部系轴对齐
  // 钳制，clampDragPreview 纯逻辑）；服务端为权威、这里做即时镜像消除"拖出去了又
  // 弹回来"的跳变；工作台自身不钳制（dragHalfSize 返回 null）
  const center = clampDragPreview(
    latestView.workbench,
    dragMove(dragging, base.bx, base.by),
    dragHalfSize(dragging.kind, latestView.geometry),
    latestView.geometry.table_half_extent
  );
  if (dragging.kind === "workbench") {
    const rel = dragging.rel;
    entities.tableMesh.position.set(center.x, center.y, 0);
    entities.trayGroup.position.set(center.x + rel.tray.x, center.y + rel.tray.y, entities.trayGroup.position.z);
    for (const [color, mesh] of Object.entries(entities.blockMeshes)) {
      const r = rel.blocks[color];
      mesh.position.set(center.x + r.x, center.y + r.y, mesh.position.z);
    }
    for (const [slot, entry] of Object.entries(entities.cardMeshes)) {
      const r = rel.cards[slot];
      entry.mesh.position.set(center.x + r.x, center.y + r.y, entry.mesh.position.z);
    }
  } else {
    // 托盘板挂 trayGroup（拖组原点）；方块/任务卡直挂 baseGroup（拖自身）
    const mesh = dragging.mesh.parent === entities.trayGroup ? entities.trayGroup : dragging.mesh;
    mesh.position.set(center.x, center.y, center.z);
    // 托盘拖拽"骑板方块"实时跟拖预览（issue #549 前端镜像）：按按下时记录的基系偏移
    // 相对托盘中心摆绝对位置；z 保持不动（拖拽只平移不改 yaw，方块不旋转无旋转偏移）
    if (dragging.kind === "tray" && dragging.riders) {
      for (const [color, offset] of Object.entries(dragging.riders)) {
        const riderMesh = entities.blockMeshes[color];
        if (riderMesh) {
          riderMesh.position.set(center.x + offset.dx, center.y + offset.dy, riderMesh.position.z);
        }
      }
    }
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

scene.renderer.domElement.addEventListener("pointerup", async (event) => {
  // 只处理左键：右键/中键平移视角结束的 pointerup 不得进入点选判定（pointerdown 已
  // 只记左键，这里同样过滤，否则 pointerDownPos===null 且 moved=false 会误点选/取消
  // 选中指针下的对象，issue #503 评审打回修复）
  if (event.button !== 0) return;
  const wasDragging = !!dragging;
  const target = dragging;
  // 点选判定（issue #503）：pointerdown→up 位移 ≤ CLICK_SLOP_PX 视为点选而非拖拽
  const moved = pointerDownPos
    ? Math.hypot(event.clientX - pointerDownPos.x, event.clientY - pointerDownPos.y) > CLICK_SLOP_PX
    : false;
  pointerDownPos = null;
  if (!moved) {
    // 点选：若按下在可拖对象上已建拖拽会话则取消并解冻；随后 raycast 点选对象
    if (wasDragging) {
      dragging = null;
      scene.controls.enabled = true;
      viewEpoch += 1;
      viewFrozen = false;
      await pollView({ force: true });
    }
    selectObjectAt(event);
    return;
  }
  if (!wasDragging) return; // 有位移但无拖拽会话 = 视角操作，交给 OrbitControls
  dragging = null;
  scene.controls.enabled = true;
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
  // 纯逻辑 dragPreviewCenter）；松手前同样钳到围栏内（与拖拽过程同语义，避免
  // 拖出围栏外松手时的跳变，issue #503）
  const center = clampDragPreview(
    wb,
    dragPreviewCenter(base.bx, base.by, target.offset),
    dragHalfSize(target.kind, latestView.geometry),
    latestView.geometry.table_half_extent
  );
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

scene.renderer.domElement.addEventListener("pointercancel", () => {
  if (!dragging) return;
  dragging = null;
  scene.controls.enabled = true;
  viewEpoch += 1;
  viewFrozen = false;
  pollView();
});

// ---------- 点选对象（issue #503）：单击选中方块/托盘/任务卡 + 扶正/yaw 操作 ----------

let selected = null; // { kind, color?, slot? }：当前点选对象（block/tray/card），null = 未选中
let pointerDownPos = null; // 点选判定：记录 pointerdown 位置，位移 ≤ 阈值视为点选

function pickSelectable(event) {
  // 点选 raycast：只选方块/托盘/任务卡（工作台不可点选）；不设 canDrag 约束——
  // 场景锁定时仍可点选，操作按钮按 selectionActions 禁用
  const rect = scene.renderer.domElement.getBoundingClientRect();
  pointerNdc.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
  pointerNdc.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
  raycaster.setFromCamera(pointerNdc, scene.camera);
  const entities = sceneEntities();
  const candidates = [
    entities.trayBoard,
    ...Object.values(entities.blockMeshes),
    ...Object.values(entities.cardMeshes).map((e) => e.mesh),
  ];
  const hits = raycaster.intersectObjects(candidates, true); // 递归：方块是组（本体+贴纸子网格）
  for (const hit of hits) {
    const drag = hit.object.userData.drag ?? hit.object.parent?.userData.drag;
    if (!drag) continue;
    return { ...drag };
  }
  return null;
}

function selectObjectAt(event) {
  selected = pickSelectable(event);
  renderSelection();
}

function meshForSelection(sel) {
  const entities = sceneEntities();
  if (!sel) return null;
  if (sel.kind === "block") return entities.blockMeshes[sel.color];
  if (sel.kind === "tray") return entities.trayBoard;
  if (sel.kind === "card") return entities.cardMeshes[sel.slot].mesh;
  return null;
}

function selectedName(sel) {
  if (!sel) return "未选中";
  if (sel.kind === "block") return `方块 ${sel.color}`;
  if (sel.kind === "tray") return "托盘板";
  if (sel.kind === "card") return `任务卡 ${sel.slot}`;
  return "未选中";
}

// 3D 高亮：凡带 emissive 的材质（Standard/Physical/Lambert）统一用 emissive 提亮；
// 方块是组（本体+贴纸），traverse 覆盖全部子网格（修复 PR-2 材质迁移后高亮对
// Standard 材质静默失效、且方块拆组后 Group 无 material 会抛错的两处问题）
const HIGHLIGHT_COLOR = 0xffaa00;
function setHighlight(mesh, on) {
  if (!mesh) return;
  mesh.traverse((o) => {
    if (!o.isMesh) return;
    const materials = Array.isArray(o.material) ? o.material : [o.material];
    for (const m of materials) {
      if (m.emissive) m.emissive.set(on ? HIGHLIGHT_COLOR : 0x000000);
    }
  });
}

// 侧栏选中面板：对象名 + 按钮可用性矩阵（selectionActions 纯逻辑，node 单测覆盖）
function updateSelectionPanel() {
  document.getElementById("selectionName").textContent = selectedName(selected);
  const actions = selectionActions(selected, { sceneLocked: !!latestView?.scene_locked });
  document.getElementById("rightBlockBtn").disabled = !actions.rightBlock;
  document.getElementById("rightAllBlocksBtn").disabled = !actions.rightAllBlocks;
  for (const btn of document.querySelectorAll(".yaw-btn")) btn.disabled = !actions.rotateYaw;
}

// 选中态渲染：清全部高亮 → 高亮当前选中 → 更新面板（点选/场景锁变化时调用）
function renderSelection() {
  const entities = sceneEntities();
  for (const mesh of Object.values(entities.blockMeshes)) setHighlight(mesh, false);
  setHighlight(entities.trayBoard, false);
  for (const entry of Object.values(entities.cardMeshes)) setHighlight(entry.mesh, false);
  setHighlight(meshForSelection(selected), true);
  updateSelectionPanel();
}

// ---------- 环境光档（#795 双光源模型） ----------
// 下拉切换 → POST /api/render/lighting（对 CAPTURE + 面板预览两个渲染器同步
// set_lighting，只动环境光层——腕部光由 DO_00 协议独占，本面板不提供写入口）→
// 面板场景立即 applyLighting 生效；预设表唯一数据源在 scene/lights.js
// LIGHTING_PRESETS（选项构建见 buildLightingSelect）。
document.getElementById("lightingSelect").addEventListener("change", async (event) => {
  const preset = event.target.value;
  if (!preset || preset === currentLighting) return;
  try {
    const resp = await postJson("/api/render/lighting", lightingRequest(preset));
    const applied = resp.preset ?? preset;
    applyLighting(scene.lights, applied);
    currentLighting = applied;
    syncLightingSelect(applied);
  } catch (error) {
    console.error(error);
    syncLightingSelect(currentLighting); // 失败回读当前预设（下拉复位）
  }
});

// ---------- 表面材质（#752 PR-3） ----------
// 下拉切换 → POST /api/materials/activate（对 CAPTURE + 面板预览两个渲染器同步
// set_materials）→ 面板场景立即 applyMaterials 生效；档案唯一数据源
// simulator_materials/（scene/materials.js fetch + 缓存）。托盘板暂单档不出下拉。
document.getElementById("materialSelect").addEventListener("change", async (event) => {
  const material = event.target.value;
  if (!material || (currentMaterials && currentMaterials.table === material)) return;
  try {
    const resp = await postJson("/api/materials/activate", materialRequest("table", material));
    const applied = resp.materials;
    await applyMaterials(scene.entities, applied, THREE);
    currentMaterials = applied;
    syncMaterialSelect(applied.table);
  } catch (error) {
    console.error(error);
    syncMaterialSelect(currentMaterials?.table ?? null); // 失败回读当前档（下拉复位）
  }
});

// ---------- 裁判模式：按钮与表单 ----------

document.getElementById("lockToggle").addEventListener("change", async (event) => {
  await postView("/api/workbench/lock", { locked: event.target.checked });
});

// 场景锁定键（issue #457）：会话态场景锁 = 拖拽总闸（机械臂控制不受限）
document.getElementById("sceneLockToggle").addEventListener("change", async (event) => {
  await postView("/api/scene/lock", { locked: event.target.checked });
});

// ---------- 吸盘按钮 + 姿态人工干预（issue #503/#508） ----------
// 返回体为 {ok, reason?, ...} 结构化载荷（非视图载荷）：成功 → 拉最新视图（状态栏
// 吸盘持有文本 / 泵工作音与按钮变色由视图 pump_on 泵态驱动）；失败 → 面板提示原因。
// 吸盘按钮是机械臂操作，不受场景锁约束（锁场景不锁臂，与后端语义一致）；扶正/yaw
// 与拖拽同受场景锁约束（按钮禁用由 selectionActions 管，服务端另有 ok:false 兜底）。

function panelMsg(text) {
  document.getElementById("panelMsg").textContent = text ?? "";
}

async function postPanelAction(url, body = {}) {
  try {
    const resp = await postJson(url, body);
    if (!resp.ok) {
      // 服务端业务拒绝返回 ok:false + reason。issue #508 后 grip/release 是泵开关
      // （全幂等恒 ok），本分支只对 right_*/rotate_yaw 的持有中/场景锁定/未知目标
      // 等拒绝生效；reason 原样展示
      panelMsg(resp.reason ?? "操作未成功");
      return;
    }
    panelMsg("");
    await pollView();
  } catch (error) {
    panelMsg(error.message);
  }
}

document.getElementById("gripBtn").addEventListener("click", () => postPanelAction("/api/panel/grip"));
document.getElementById("releaseBtn").addEventListener("click", () => postPanelAction("/api/panel/release"));

document.getElementById("rightBlockBtn").addEventListener("click", () => {
  if (!selected || selected.kind !== "block") return;
  postPanelAction("/api/panel/right_block", { color: selected.color });
});
document.getElementById("rightAllBlocksBtn").addEventListener("click", () => postPanelAction("/api/panel/right_all_blocks"));

document.querySelectorAll(".yaw-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (!selected) return;
    postPanelAction("/api/panel/rotate_yaw", rotateYawRequest(selected, Number(btn.dataset.delta)));
  });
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

// ---------- 镜头畸变调参（#795） ----------
// 纯数值输入（无滑块——系数无直观量程）+ 逐参数注释（panel_logic DISTORTION_PARAMS，
// owner 要求注释到每个参数）；改动即 POST 生效（GLSL 后处理，面板预览与 CAPTURE
// 同步），「保存」显式写回 simulator.yaml、「重置」回读文件值（同 #469 定案：
// 调参不自动落盘）。
const distortionValues = {}; // 系数名 → 数值（权威值）
const distortionNumbers = {}; // 系数名 → number 元素

function distortionStatus(text) {
  document.getElementById("distortionStatus").textContent = text ?? "";
}

function buildDistortionPanel() {
  const panel = document.getElementById("distortionPanel");
  for (const p of DISTORTION_PARAMS) {
    const row = document.createElement("div");
    row.className = "dist-row";
    const label = document.createElement("span");
    label.className = "dist-label";
    label.textContent = p.label;
    const number = document.createElement("input");
    number.type = "number";
    number.step = "0.01";
    number.value = "0";
    const note = document.createElement("span");
    note.className = "dist-note";
    note.textContent = p.note;
    distortionNumbers[p.key] = number;
    number.addEventListener("change", () => {
      distortionValues[p.key] = Number(number.value);
      submitDistortionChange();
    });
    row.append(label, number, note);
    panel.appendChild(row);
  }
}

// 回读当前运行态系数（GET /api/camera/distortion）填充数值输入：初始化与调参失败
// 复位共用（服务端拒绝后回读权威值）。null（渲染器无畸变能力）显示为 0。
async function fetchDistortion() {
  const data = await fetch("/api/camera/distortion").then((r) => r.json());
  for (const [key, value] of Object.entries(flattenDistortionResponse(data))) {
    distortionValues[key] = value ?? 0;
    distortionNumbers[key].value = String(value ?? 0);
  }
}

async function submitDistortionChange() {
  try {
    distortionStatus("");
    await postJson("/api/camera/distortion", distortionRequest(distortionValues));
  } catch (error) {
    distortionStatus(error.message);
    await fetchDistortion();
  }
}

document.getElementById("distortionSaveBtn").addEventListener("click", async () => {
  try {
    distortionStatus("");
    await postJson("/api/camera/distortion/save", {});
    distortionStatus("已保存到 simulator.yaml");
  } catch (error) {
    distortionStatus(error.message);
  }
});

document.getElementById("distortionReloadBtn").addEventListener("click", async () => {
  try {
    distortionStatus("");
    await postJson("/api/camera/distortion/reload", {});
    await fetchDistortion(); // 数值输入回读文件值
    distortionStatus("已重置为文件值");
  } catch (error) {
    distortionStatus(error.message);
  }
});

document.getElementById("randomizeBtn").addEventListener("click", async () => {
  const raw = document.getElementById("seedInput").value.trim();
  await postView("/api/randomize", { seed: raw === "" ? null : Number(raw) });
});

document.getElementById("resetBtn").addEventListener("click", async () => {
  await postView("/api/reset", {});
  refreshCard(1);
  refreshCard(2);
});

function refreshCard(slot) {
  const mesh = sceneEntities()?.cardMeshes?.[slot]?.mesh;
  if (mesh) refreshCardTexture(slot, mesh);
}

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
    refreshCard(slot);
  });
}

// ---------- 布局存档（issue #507） ----------
// 保存/载入/删除三操作 + 列表（last 指针指向的存档标注「当前」）。本区无专用状态条，
// 失败只 console.error（与 randomize/reset 按钮一致的安静风格）；操作后统一刷新列表
// （同名覆盖/删除后下拉选中项可能失效，刷新列表让前端自洽）。

async function fetchLayouts() {
  try {
    const data = await fetch("/api/layouts").then((r) => r.json());
    const select = document.getElementById("layoutSelect");
    select.innerHTML = "";
    for (const name of data.names ?? []) {
      const option = document.createElement("option");
      option.value = name;
      option.textContent = name === data.last ? `${name}（当前）` : name;
      select.appendChild(option);
    }
  } catch (error) {
    console.error("布局列表获取失败", error);
  }
}

async function saveLayout() {
  const name = document.getElementById("layoutNameInput").value.trim();
  if (!name) {
    console.error("布局名为空，未发送保存");
    return;
  }
  try {
    const resp = await postJson("/api/layouts/save", { name });
    if (resp.ok) {
      document.getElementById("layoutNameInput").value = "";
    } else {
      console.error(`布局保存失败: ${resp.reason}`);
    }
  } catch (error) {
    console.error(error.message);
  } finally {
    await fetchLayouts();
  }
}

async function loadLayout() {
  const name = document.getElementById("layoutSelect").value;
  if (!name) return;
  try {
    const resp = await postJson("/api/layouts/load", { name });
    if (!resp.ok) {
      console.error(`布局载入失败: ${resp.reason}`);
    } else {
      // 载入 = 场景级重摆：强制拉最新视图 + 卡片贴图随布局刷新（与 resetBtn 同款）
      await pollView({ force: true });
      refreshCard(1);
      refreshCard(2);
    }
  } catch (error) {
    console.error(error.message);
  } finally {
    await fetchLayouts();
  }
}

async function deleteLayout() {
  const name = document.getElementById("layoutSelect").value;
  if (!name) return;
  try {
    await postJson("/api/layouts/delete", { name });
  } catch (error) {
    console.error(error.message);
  } finally {
    await fetchLayouts();
  }
}

document.getElementById("layoutSaveBtn").addEventListener("click", saveLayout);
document.getElementById("layoutLoadBtn").addEventListener("click", loadLayout);
document.getElementById("layoutDeleteBtn").addEventListener("click", deleteLayout);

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
  buildLightingSelect(); // 环境光档下拉（#795）：先建选项，首帧 applyView 才能同步选中值
  fetchMaterials().catch((error) => console.error("材质清单获取失败", error)); // 材质下拉（#752 PR-3）
  try {
    const initial = await fetch("/api/panel/view").then((r) => r.json());
    applyView(initial); // 首次 applyView 按 view.geometry 建实体
  } catch (error) {
    console.error("面板视图初始化失败", error);
  }
  buildMountPanel();
  fetchMount().catch((error) => console.error("工具头安装参数回读失败", error));
  buildDistortionPanel(); // 镜头畸变调参（#795）：先建行，再回读运行态系数
  fetchDistortion().catch((error) => console.error("镜头畸变系数回读失败", error));
  fetchLayouts(); // 布局存档列表（issue #507）：随首帧初始化
  setInterval(pollView, VIEW_INTERVAL_MS);
  setInterval(refreshCameraFrame, FRAME_INTERVAL_MS);
  refreshCard(1);
  refreshCard(2);
  pollView();
  refreshCameraFrame();
}
initPanel();

function animate() {
  requestAnimationFrame(animate);
  scene.controls.update();
  scene.renderer.render(scene.scene, scene.camera);
}
animate();
