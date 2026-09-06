// SPDX-License-Identifier: Apache-2.0
// observers —— 视图观察者控制器（issue #872，原 app.js「视图 → 面板」分区）。
// 职责：轮询（pollView 10Hz / refreshCameraFrame 2Hz，间隔调度留 app.js）+ 视图 →
// 面板 UI 更新（applyView：场景摆位 + 环境光档/腕部光/表面材质同步 + 状态栏 +
// 工作台/场景锁回写 + 泵音播停 + gripBtn 变色）+ 环境光档/材质下拉构建与同步。
// 共享基础设施（postJson/postView/pollView/flangeRpyDeg）也住本件，各控制器经本件
// 导出复用，禁止在多个文件里复制实现。
//
// 跨控制器依赖（app.js 经 deps 注入，本件不反向 import 控制器）：
// - deps.updateSelectionPanel（drag_select）：场景锁变化会改变点选按钮可用性，
//   applyView 末尾回调；
// - deps.getDragPollState（drag_select）：pollView 读取拖拽冻结/epoch 作废判定
//   （viewFrozen/viewEpoch 状态留在 drag_select 模块内，本件只读快照）。

import * as THREE from "three";
import { applyView as applySceneView } from "../scene/index.js";
import { applyLighting, applyWristLight } from "../scene/lights.js";
import { applyMaterials } from "../scene/materials.js";
import { lightingOptions, materialOptions, shouldApplyPoll } from "../panel_logic.js";
import { applyPumpSound } from "../pump_audio.js";

let state = null; // PanelState（app.js createPanelState 产物，init 注入）
let scene = null; // createScene 产物（app.js 经 deps.scene 注入）
let updateSelectionPanel = () => {}; // drag_select 注入（场景锁变化 → 点选按钮可用性）
let getDragPollState = () => ({ epoch: 0, frozen: false }); // drag_select 注入

// 环境光档下拉（#795 + #923）：选项集合 = 视图载荷 lighting.presets 键（Python
// simulator.yaml 唯一真相源，不硬编码第二份清单），label 文案由
// panel_logic.lightingOptions 映射（缺省回落键名）
function buildLightingSelect(presetIds) {
  const select = document.getElementById("lightingSelect");
  for (const opt of lightingOptions(presetIds)) {
    const option = document.createElement("option");
    option.value = opt.value;
    option.textContent = opt.label;
    select.appendChild(option);
  }
}

// 下拉选中值同步（不触发 change）：用于轮询/切换后回写当前预设
export function syncLightingSelect(preset) {
  const select = document.getElementById("lightingSelect");
  if (select.value !== preset) select.value = preset;
}

// 下拉选中值同步（不触发 change）：surface → 下拉 id（materialSelect-<surface>）一一对应，
// 回写当前激活的材质档（table/tray_board 同一条同步链路，issue #1415：双下拉单源泛化）
export function syncMaterialSelect(surface, name) {
  const select = document.getElementById(`materialSelect-${surface}`);
  if (name && select.value !== name) select.value = name;
}

// 材质激活名是否变化（视图 materials 为 {surface: 完整档案}，#923 取 name 比较）
function materialsChanged(viewMaterials, current) {
  if (!current) return true;
  return Object.keys(viewMaterials).some(
    (surface) => (viewMaterials[surface]?.name ?? null) !== (current[surface] ?? null),
  );
}

// 当前激活档案名映射（视图 materials → {surface: name}，供比较/下拉回显）
function activeNames(viewMaterials) {
  return Object.fromEntries(Object.entries(viewMaterials).map(([surface, p]) => [surface, p?.name ?? null]));
}

// 初始化：GET /api/materials 取清单 + 完整档案（#923：profiles 字段随响应携带，
// 无运行时 fetch）→ 按 surface 循环填充下拉并选中激活档（#1415：托盘板同一条
// 链路，surface 集以服务端响应为源，下拉 id = materialSelect-<surface> 一一对应）。
// 前端不硬编码第二份档案清单——清单与 label 都来自服务端（MaterialCatalog 唯一扫描源）。
async function fetchMaterials() {
  const data = await fetch("/api/materials").then((r) => r.json());
  for (const [surface, info] of Object.entries(data.surfaces ?? {})) {
    const profiles = Object.values(data.profiles?.[surface] ?? {});
    const select = document.getElementById(`materialSelect-${surface}`);
    for (const opt of materialOptions(profiles)) {
      const option = document.createElement("option");
      option.value = opt.value;
      option.textContent = opt.label;
      select.appendChild(option);
    }
    // 选中服务端当前激活档（视图载荷轮询早已置 currentMaterials，此处最终对齐）
    syncMaterialSelect(surface, info.active ?? state.currentMaterials?.[surface] ?? null);
  }
}

// RPY 显示：复用 three.js 四元数→欧拉角（'ZYX' 序 = 标准 RPY 语义，与旧手写公式
// 逐位一致——issue #482 删除手写四元数换算，改用库内实现），前端不再重复旋转数学。
export function flangeRpyDeg(qw, qx, qy, qz) {
  const e = new THREE.Euler().setFromQuaternion(new THREE.Quaternion(qx, qy, qz, qw), "ZYX");
  return [
    THREE.MathUtils.radToDeg(e.x).toFixed(1),
    THREE.MathUtils.radToDeg(e.y).toFixed(1),
    THREE.MathUtils.radToDeg(e.z).toFixed(1),
  ];
}

// 视图 → 面板 UI 更新（导出供 postView/mount/卡片上传等复用）：latestView 写入
// PanelState，场景摆位迁 scene/index.js，面板 UI（灯光/材质同步、状态栏、锁回写、
// 泵音、gripBtn 变色、点选按钮可用性）在本件更新。
export function applyView(view) {
  state.latestView = view;
  // 腕部光参数定义（#923：视图载荷 lighting.wrist 推入，首帧 attachWristLight
  // 消费——scene.wristLight 须在场景 applyView 之前就位）
  if (view.lighting?.wrist) scene.wristLight = view.lighting.wrist;
  // 场景摆位（实体首帧按 view.geometry 构建）迁 scene/index.js applyView
  applySceneView(scene, view);
  // 环境光档（#795 双光源 + #923 完整定义推入）：轮询带回服务端当前档（视图载荷
  // lighting.active，app 层附加完整定义），变化则面板场景即时 applyLighting
  // （只动环境光层，腕部光不受影响）；本地 currentLighting 防重复应用（POST 后
  // pollView 已应用过的值轮询回来不再 apply）
  if (view.lighting && view.lighting.active !== state.currentLighting) {
    applyLighting(scene.lights, view.lighting);
    state.currentLighting = view.lighting.active;
    syncLightingSelect(view.lighting.active);
  }
  // 腕部光（#795：DO_00 协议为源）：轮询带回服务端腕部光开关（视图载荷
  // wrist_light），变化则同步 3D 观察窗腕部光层；面板只读，无写入口（状态栏
  // 灯光行反映 toolhead.light_on 同一真源）
  if (typeof view.wrist_light === "boolean" && view.wrist_light !== state.currentWristLight) {
    applyWristLight(scene.lights, view.wrist_light);
    state.currentWristLight = view.wrist_light;
  }
  // 表面材质（#752 PR-3 + #923 完整档案推入）：轮询带回服务端当前激活（视图载荷
  // materials = {surface: 完整档案}，app 层附加），变化则面板场景即时
  // applyMaterials（面板页与出图页共用 scene/materials.js，无运行时 fetch）。
  // applyMaterials 是 async——不阻塞本帧渲染；与 change 处理器同序：**apply 成功
  // 后**才置 currentMaterials/同步下拉（失败保持旧态，下一轮轮询
  // materialsChanged 仍为 true 自动重试），错误走 console.error（与 pollView
  // 失败同款路由，不静默吞）
  if (view.materials && materialsChanged(view.materials, state.currentMaterials)) {
    const target = view.materials;
    applyMaterials(scene.entities, target, THREE)
      .then(() => {
        state.currentMaterials = activeNames(target);
        for (const [surface, profile] of Object.entries(target)) {
          syncMaterialSelect(surface, profile?.name ?? null);
        }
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
  document.getElementById("view3d").classList.toggle("scene-locked", !!view.scene_locked);

  // 吸盘工作音播停（issue #508）：以视图 pump_on 泵态为唯一真源（TCP 开关同样触发）
  applyPumpSound(view);
  // 吸取按钮随泵态变色（issue #508）：开=绿（.pump-on）、关=默认蓝
  document.getElementById("gripBtn").classList.toggle("pump-on", !!view.toolhead.pump_on);
  // 场景锁变化会改变选中操作按钮可用性（selectionActions，纯逻辑）
  updateSelectionPanel();
}

export async function postJson(url, body) {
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
export async function postView(url, body) {
  const view = await postJson(url, body);
  applyView(view);
  return view;
}

export async function pollView({ force = false } = {}) {
  // 拖拽冻结/epoch 判定状态在 drag_select（getDragPollState 注入）：请求发出时捕获
  // 当前 epoch，响应到达时读当前 epoch/frozen——epoch 不一致说明请求在拖拽期间发出，
  // 解冻后不得覆盖新状态（issue #437，判定本体在 panel_logic.shouldApplyPoll，
  // node 单测覆盖）
  const epoch = getDragPollState().epoch;
  try {
    const response = await fetch("/api/panel/view");
    const { epoch: currentEpoch, frozen } = getDragPollState();
    if (response.ok && shouldApplyPoll({ epoch, currentEpoch, frozen, force })) {
      applyView(await response.json());
    }
  } catch (error) {
    console.error("面板视图轮询失败", error);
  }
}

export function refreshCameraFrame() {
  document.getElementById("camera").src = `/api/frame.jpeg?t=${Date.now()}`;
}

// 启动（app.js boot 中调用）：先取首帧视图（含 geometry + lighting 完整定义，
// #923）——按 lighting.presets 建环境光档下拉（首帧 applyView 才能同步选中值），
// 再异步拉材质清单（profiles 随响应携带）。
export async function init(panelState, deps) {
  state = panelState;
  scene = deps.scene;
  if (deps.updateSelectionPanel) updateSelectionPanel = deps.updateSelectionPanel;
  if (deps.getDragPollState) getDragPollState = deps.getDragPollState;
  try {
    const initial = await fetch("/api/panel/view").then((r) => r.json());
    if (initial.lighting?.presets) buildLightingSelect(Object.keys(initial.lighting.presets));
    applyView(initial); // 首次 applyView 按 view.geometry 建实体
  } catch (error) {
    console.error("面板视图初始化失败", error);
  }
  fetchMaterials().catch((error) => console.error("材质清单获取失败", error)); // 材质下拉（#752 PR-3）
}
