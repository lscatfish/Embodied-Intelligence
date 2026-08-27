// SPDX-License-Identifier: Apache-2.0
// render_controls —— 灯光/材质下拉 change + 镜头畸变调参控制器（issue #872，原
// app.js「环境光档」「表面材质」「镜头畸变调参」三分区）。下拉切换 → POST 对 CAPTURE
// + 面板预览两个渲染器同步、立即应用面板场景；畸变五数值输入改动即生效 + 保存/重置。
// 载荷组装在 panel_logic 纯逻辑（lightingRequest/materialRequest/DISTORTION_PARAMS/
// distortionRequest/flattenDistortionResponse，node 单测覆盖）。下拉构建/同步与
// postJson 在 observers（buildLightingSelect/fetchMaterials/sync* 属「视图 → 面板
// UI 更新」域，本件只负责用户 change 交互）。模块级调参状态（distortionValues/
// distortionNumbers）留在本件，不进 PanelState。

import * as THREE from "three";
import { applyLighting } from "../scene/lights.js";
import { applyMaterials } from "../scene/materials.js";
import {
  DISTORTION_PARAMS,
  distortionRequest,
  flattenDistortionResponse,
  lightingRequest,
  materialRequest,
} from "../panel_logic.js";
import { postJson, syncLightingSelect, syncMaterialSelect } from "./observers.js";

let state = null; // PanelState（app.js 创建，init 注入：currentLighting/currentMaterials）
let scene = null; // createScene 产物（app.js 经 deps.scene 注入：scene.lights/scene.entities）

// ---------- 环境光档（#795 双光源模型） ----------
// 下拉切换 → POST /api/render/lighting（对 CAPTURE + 面板预览两个渲染器同步
// set_lighting，只动环境光层——腕部光由 DO_00 协议独占，本面板不提供写入口）→
// 面板场景立即 applyLighting 生效；预设表唯一数据源在 scene/lights.js
// LIGHTING_PRESETS（选项构建见 observers.buildLightingSelect）。
function bindLightingChange() {
  document.getElementById("lightingSelect").addEventListener("change", async (event) => {
    const preset = event.target.value;
    if (!preset || preset === state.currentLighting) return;
    try {
      const resp = await postJson("/api/render/lighting", lightingRequest(preset));
      const applied = resp.preset ?? preset;
      applyLighting(scene.lights, applied);
      state.currentLighting = applied;
      syncLightingSelect(applied);
    } catch (error) {
      console.error(error);
      syncLightingSelect(state.currentLighting); // 失败回读当前预设（下拉复位）
    }
  });
}

// ---------- 表面材质（#752 PR-3） ----------
// 下拉切换 → POST /api/materials/activate（对 CAPTURE + 面板预览两个渲染器同步
// set_materials）→ 面板场景立即 applyMaterials 生效；档案唯一数据源
// simulator_materials/（scene/materials.js fetch + 缓存）。托盘板暂单档不出下拉。
function bindMaterialChange() {
  document.getElementById("materialSelect").addEventListener("change", async (event) => {
    const material = event.target.value;
    if (!material || (state.currentMaterials && state.currentMaterials.table === material)) return;
    try {
      const resp = await postJson("/api/materials/activate", materialRequest("table", material));
      const applied = resp.materials;
      await applyMaterials(scene.entities, applied, THREE);
      state.currentMaterials = applied;
      syncMaterialSelect(applied.table);
    } catch (error) {
      console.error(error);
      syncMaterialSelect(state.currentMaterials?.table ?? null); // 失败回读当前档（下拉复位）
    }
  });
}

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

function bindDistortionSaveReload() {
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
}

export function init(panelState, deps) {
  state = panelState;
  scene = deps.scene;
  bindLightingChange();
  bindMaterialChange();
  buildDistortionPanel(); // 镜头畸变调参（#795）：先建行，再回读运行态系数
  fetchDistortion().catch((error) => console.error("镜头畸变系数回读失败", error));
  bindDistortionSaveReload();
}
