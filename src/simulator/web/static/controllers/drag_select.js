// SPDX-License-Identifier: Apache-2.0
// drag_select —— 裁判拖拽 + 点选 + 选择面板控制器（issue #872，原 app.js「裁判模式：
// 拖拽」「点选对象」「裁判模式：按钮与表单」「随机/重置/任务卡上传」四分区）。
// 模块级状态全部留在本件（raycaster/pointerNdc/dragPlane/dragging/viewFrozen/
// viewEpoch/selected/pointerDownPos），不进 PanelState；跨件共享状态经 state
// （latestView 等）与 observers 导出（postView/pollView）。CLICK_SLOP_PX 点选阈值
// 常量原值 5。
//
// 本件对外导出（供 app.js 装配与其他控制器复用）：
// - getDragPollState()：pollView 读拖拽冻结/epoch 判定快照（observers 经 deps 注入）；
// - updateSelectionPanel()：场景锁变化 → 点选按钮可用性（observers.applyView 经
//   deps 注入回调）；
// - getSelected()：panel_actions 的扶正/yaw 按钮读当前点选对象；
// - refreshCard()：随机重置/载入布局后刷新任务卡贴图（layout_panel 复用）。

import * as THREE from "three";
import { refreshPanelCardTexture } from "../scene/card_texture.js";
import {
  canDrag,
  clampDragPreview,
  createDragSession,
  dragHalfSize,
  dragMove,
  dragPreviewCenter,
  selectionActions,
  shouldFinalizeDrag,
  submitLocal,
  trayRiderOffsets,
} from "../panel_logic.js";
import { applyView, pollView, postView } from "./observers.js";

let state = null; // PanelState（app.js 创建，init 注入）
let scene = null; // createScene 产物（app.js 经 deps.scene 注入）

const raycaster = new THREE.Raycaster();
const pointerNdc = new THREE.Vector2();
// 拖拽平面 = 基系 z=0（即 three 世界 y=0 平面）
const dragPlane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
let dragging = null; // { kind, color?, slot?, mesh, offset, z }
// 拖拽与提交回写期间冻结视图应用（issue #437）：10Hz 轮询照常应用会把被拖对象
// 反复拉回服务端旧位置，与 pointermove 的本地预览互相覆盖形成闪动。
let viewFrozen = false;
let viewEpoch = 0; // 开始/结束拖拽时递增，作废拖拽期间发出的在途轮询
let selected = null; // { kind, color?, slot? }：当前点选对象（block/tray/card），null = 未选中
let pointerDownPos = null; // 点选判定：记录 pointerdown 位置，位移 ≤ 阈值视为点选
const CLICK_SLOP_PX = 5; // 点选阈值：pointerdown→up 位移 ≤ 该值视为点选而非拖拽（issue #503）

function sceneEntities() {
  return scene.entities;
}

// 被拖/点选方块的边长（米，按块；非方块对象返回 undefined——拖拽钳制只需方块
// 半尺寸，其余 kind 走 geometry 其他半尺寸/#1421 per-block edge 唯一来源）
function blockEdgeFor(color) {
  return state.latestView?.blocks.find((b) => b.color === color)?.edge;
}

// pollView 读取拖拽冻结/epoch 判定快照（observers 经 deps 注入读取，两读数时间点
// 分别对应「请求发出时捕获」与「响应到达时读取」，语义见 observers.pollView）
export function getDragPollState() {
  return { epoch: viewEpoch, frozen: viewFrozen };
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
    if (!canDrag(drag.kind, { sceneLocked: !!state.latestView?.scene_locked, workbenchLocked: !!state.latestView?.workbench.locked })) {
      return null;
    }
    if (drag.kind === "block" && state.latestView?.toolhead.holding === drag.color) return null;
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

function bindPointerEvents() {
  scene.renderer.domElement.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    pointerDownPos = { x: event.clientX, y: event.clientY }; // 点选判定（issue #503）
    const picked = pickDraggable(event);
    if (!picked) return;
    const base = dragPointToBase(event);
    if (!base) return;
    const wb = state.latestView.workbench;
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
      center = { x: state.latestView.tray.pose3d.x, y: state.latestView.tray.pose3d.y };
      // 托盘拖拽随动预览（issue #549 前端镜像）：按下时记录"骑板方块"相对托盘中心的
      // 基系偏移，pointermove 按偏移把方块实时跟拖；服务端在松手提交时做权威随动
      picked.riders = trayRiderOffsets(state.latestView);
    } else if (picked.kind === "block") {
      const block = state.latestView.blocks.find((b) => b.color === picked.color);
      center = { x: block.pose3d.x, y: block.pose3d.y };
    } else if (picked.kind === "card") {
      const card = state.latestView.task_cards.find((k) => k.slot_index === picked.slot);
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
      state.latestView.workbench,
      dragMove(dragging, base.bx, base.by),
      dragHalfSize(dragging.kind, state.latestView.geometry, blockEdgeFor(dragging.color)),
      state.latestView.geometry.table_half_extent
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
    if (!base || !state.latestView) {
      viewEpoch += 1;
      viewFrozen = false;
      await pollView();
      return;
    }
    const wb = state.latestView.workbench;
    // 落点与预览一致：对象中心（基系）= 松手点 + 按下时的抓取偏移（#441，
    // 纯逻辑 dragPreviewCenter）；松手前同样钳到围栏内（与拖拽过程同语义，避免
    // 拖出围栏外松手时的跳变，issue #503）
    const center = clampDragPreview(
      wb,
      dragPreviewCenter(base.bx, base.by, target.offset),
      dragHalfSize(target.kind, state.latestView.geometry, blockEdgeFor(target.color)),
      state.latestView.geometry.table_half_extent
    );
    // 提交起点 epoch（issue #1107）：提交 await 期间若用户再次 pointerdown 建新拖拽
    // 会话（pointerdown 已递增 viewEpoch），本 tail 不得收尾——否则 force 轮询会
    // 把新拖拽中的对象拉回服务端旧位置、解冻会作废新拖拽的冻结/epoch 保护
    const epochAtSubmit = viewEpoch;
    try {
      if (target.kind === "workbench") {
        await postView("/api/workbench/move", { x: center.x, y: center.y, yaw: wb.yaw });
      } else if (target.kind === "block") {
        const block = state.latestView.blocks.find((b) => b.color === target.color);
        const local = submitLocal(wb, center);
        await postView(`/api/blocks/${target.color}/move`, { x: local.x, y: local.y, yaw: block.yaw });
      } else if (target.kind === "tray") {
        const local = submitLocal(wb, center);
        await postView("/api/tray/move", { x: local.x, y: local.y, yaw: state.latestView.tray.yaw });
      } else if (target.kind === "card") {
        const card = state.latestView.task_cards.find((k) => k.slot_index === target.slot);
        const local = submitLocal(wb, center);
        await postView(`/api/cards/${target.slot}/move`, { x: local.x, y: local.y, yaw: card.yaw });
      }
    } catch (error) {
      console.error(error);
    }
    // 写回后强制应用一次最新视图（POST 失败时也由此从服务端恢复），再解除冻结；
    // 解冻前再递增 epoch，作废冻结期间发出的在途轮询，防旧视图延后到达覆盖新状态。
    // 仅当提交期间无嵌套拖拽插入（epoch 未变）才收尾（issue #1107）
    if (shouldFinalizeDrag({ epochAtSubmit, currentEpoch: viewEpoch })) {
      await pollView({ force: true });
      viewEpoch += 1;
      viewFrozen = false;
    }
  });

  scene.renderer.domElement.addEventListener("pointercancel", () => {
    if (!dragging) return;
    dragging = null;
    scene.controls.enabled = true;
    viewEpoch += 1;
    viewFrozen = false;
    pollView();
  });
}

// ---------- 点选对象（issue #503）：单击选中方块/托盘/任务卡 + 扶正/yaw 操作 ----------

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
export function updateSelectionPanel() {
  document.getElementById("selectionName").textContent = selectedName(selected);
  // state?.latestView：observers 首帧 applyView 早于本件 init 时 state 尚为 null，
  // 与旧 `!!latestView?.scene_locked` 同款空值安全（此时 latestView 也不存在）
  const actions = selectionActions(selected, { sceneLocked: !!state?.latestView?.scene_locked });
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

// panel_actions 的扶正/yaw 按钮读当前点选对象
export function getSelected() {
  return selected;
}

// 任务卡贴图刷新（随机重置/重置/载入布局后随场景重摆刷新，layout_panel 复用）；
// 面板观察窗观感路径——CAPTURE 渲染不走这里（内容随快照下发，#960）
export function refreshCard(slot) {
  const mesh = sceneEntities()?.cardMeshes?.[slot]?.mesh;
  if (mesh) refreshPanelCardTexture(slot, mesh);
}

function bindJudgeButtons() {
  document.getElementById("lockToggle").addEventListener("change", async (event) => {
    await postView("/api/workbench/lock", { locked: event.target.checked });
  });

  // 场景锁定键（issue #457）：会话态场景锁 = 拖拽总闸（机械臂控制不受限）
  document.getElementById("sceneLockToggle").addEventListener("change", async (event) => {
    await postView("/api/scene/lock", { locked: event.target.checked });
  });

  document.getElementById("randomizeBtn").addEventListener("click", async () => {
    const raw = document.getElementById("seedInput").value.trim();
    try {
      await postView("/api/randomize", { seed: raw === "" ? null : Number(raw) });
    } catch (error) {
      // 场景锁定时后端 409（issue #1108）：静默记录，不弹窗（与 layout_panel 一致）
      console.error(error.message);
    }
  });

  document.getElementById("resetBtn").addEventListener("click", async () => {
    try {
      await postView("/api/reset", {});
    } catch (error) {
      // 场景锁定时后端 409（issue #1108）：静默记录，不弹窗（与 layout_panel 一致）
      console.error(error.message);
      return;
    }
    refreshCard(1);
    refreshCard(2);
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
      refreshCard(slot);
    });
  }
}

export function init(panelState, deps) {
  state = panelState;
  scene = deps.scene;
  bindPointerEvents();
  bindJudgeButtons();
}
