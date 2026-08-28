// SPDX-License-Identifier: Apache-2.0
// render_controls —— 灯光/材质下拉 change + 镜头畸变调参 + OptiX 档位控制器
// （issue #872，原 app.js「环境光档」「表面材质」「镜头畸变调参」三分区；#961
// 增 OptiX 渲染档区）。灯光/材质下拉切换 → POST 写服务端 RenderState 唯一运行态
// （#923：CAPTURE 与面板预览两个出图链路共享）→ 立即 pollView 拉回完整定义并
// 应用面板场景（光照/材质的完整定义只在服务端，POST 响应只有档名——视图载荷才
// 带完整定义）；畸变五数值输入改动即生效 + 保存/重置。载荷组装在 panel_logic
// 纯逻辑（lightingRequest/materialRequest/DISTORTION_PARAMS/distortionRequest/
// flattenDistortionResponse/optixProfileOptions/optixProfileRequest/
// flattenOptixProfileResponse，node 单测覆盖）。下拉构建/同步与 postJson/pollView
// 在 observers（buildLightingSelect/fetchMaterials/sync* 属「视图 → 面板 UI 更新」
// 域，本件只负责用户 change 交互）。模块级调参状态（distortionValues/
// distortionNumbers/optix 状态）留在本件，不进 PanelState。

import { postJson, pollView, syncLightingSelect, syncMaterialSelect } from "./observers.js";
import {
  DISTORTION_PARAMS,
  distortionRequest,
  flattenDistortionResponse,
  flattenOptixProfileResponse,
  lightingRequest,
  materialRequest,
  optixProfileOptions,
  optixProfileRequest,
} from "../panel_logic.js";

let state = null; // PanelState（app.js 创建，init 注入：currentLighting/currentMaterials）

// ---------- 环境光档（#795 双光源模型；#923 写 RenderState） ----------
// 下拉切换 → POST /api/render/lighting（写服务端 RenderState 环境层——只动环境光
// 层，腕部光由 DO_00 协议独占，本面板不提供写入口）→ pollView 拉回完整光照定义
// 并由 observers.applyView 应用面板场景（applyLighting 消费完整定义，#923）。
function bindLightingChange() {
  document.getElementById("lightingSelect").addEventListener("change", async (event) => {
    const preset = event.target.value;
    if (!preset || preset === state.currentLighting) return;
    try {
      await postJson("/api/render/lighting", lightingRequest(preset));
      await pollView(); // 拉回完整定义并应用（observers.applyView）
    } catch (error) {
      console.error(error);
      syncLightingSelect(state.currentLighting); // 失败回读当前预设（下拉复位）
    }
  });
}

// ---------- 表面材质（#752 PR-3；#923 写 RenderState） ----------
// 下拉切换 → POST /api/materials/activate（写服务端 RenderState，档案完整校验在
// 服务端 MaterialCatalog）→ pollView 拉回完整档案并由 observers.applyView 应用
// （applyMaterials 消费完整档案，无运行时 fetch）。托盘板暂单档不出下拉。
function bindMaterialChange() {
  document.getElementById("materialSelect").addEventListener("change", async (event) => {
    const material = event.target.value;
    if (!material || (state.currentMaterials && state.currentMaterials.table === material)) return;
    try {
      await postJson("/api/materials/activate", materialRequest("table", material));
      await pollView(); // 拉回完整档案并应用（observers.applyView）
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

// ---------- OptiX 渲染档（#961 / ADR 0025 决策 8） ----------
// 独立按操作回读（不进 10Hz /api/panel/view——低频控制状态不污染世界视图）：
// 初始化 GET 状态；非 OptiX 后端（available=false）select/按钮禁用；切换期间禁用
// 全部控件并显示状态；成功同时回显 active/saved；失败重新 GET 权威状态。
const optixSelect = () => document.getElementById("optixProfileSelect");

function optixStatus(text) {
  document.getElementById("optixProfileStatus").textContent = text ?? "";
}

// 三按钮 + 下拉统一禁用开关（available/switching 两处消费同一实现，禁用集合不漂移）
function setOptixControlsDisabled(disabled) {
  optixSelect().disabled = disabled;
  for (const id of ["optixProfileApplyBtn", "optixProfileSaveBtn", "optixProfileReloadBtn"]) {
    document.getElementById(id).disabled = disabled;
  }
}

function labelOf(id) {
  const hit = optixProfileOptions([id])[0];
  return hit ? hit.label : id;
}

function applyOptixView(view, note) {
  const select = optixSelect();
  if (select.options.length !== view.profiles.length) {
    select.innerHTML = "";
    for (const option of optixProfileOptions(view.profiles)) {
      const element = document.createElement("option");
      element.value = option.value;
      element.textContent = option.label;
      select.appendChild(element);
    }
  }
  if (view.active) select.value = view.active;
  setOptixControlsDisabled(!view.available || view.switching);
  if (!view.available) {
    optixStatus("CAPTURE 非 OptiX 后端，档位切换不可用（backend 运行期固定，改 simulator.yaml 重启生效）");
    return;
  }
  const parts = [`运行 ${labelOf(view.active)}`, `文件 ${labelOf(view.saved)}`];
  optixStatus([note, parts.join(" · ")].filter(Boolean).join(" — "));
}

async function fetchOptixProfile(note) {
  const data = await fetch("/api/render/optix-profile").then((r) => r.json());
  applyOptixView(flattenOptixProfileResponse(data), note);
}

async function runOptixAction(path, body, successNote) {
  optixStatus("切换中…");
  setOptixControlsDisabled(true);
  try {
    const data = await postJson(path, body);
    applyOptixView(flattenOptixProfileResponse(data), successNote);
  } catch (error) {
    console.error(error);
    // 失败重新 GET 权威状态（旧 active 与真实 saved）；GET 再失败只记日志（控件保持禁用态由下次 init/操作恢复）
    await fetchOptixProfile().catch((fetchError) => console.error("OptiX 档位状态回读失败", fetchError));
    optixStatus(error.message);
  }
}

function bindOptixProfileControls() {
  document.getElementById("optixProfileApplyBtn").addEventListener("click", () => {
    const profile = optixSelect().value;
    if (profile) runOptixAction("/api/render/optix-profile", optixProfileRequest(profile), "已应用");
  });
  document.getElementById("optixProfileSaveBtn").addEventListener("click", () => {
    runOptixAction("/api/render/optix-profile/save", {}, "已保存到 simulator.yaml");
  });
  document.getElementById("optixProfileReloadBtn").addEventListener("click", () => {
    runOptixAction("/api/render/optix-profile/reload", {}, "已重置为文件值");
  });
}

export function init(panelState, deps) {
  state = panelState;
  bindLightingChange();
  bindMaterialChange();
  buildDistortionPanel(); // 镜头畸变调参（#795）：先建行，再回读运行态系数
  fetchDistortion().catch((error) => console.error("镜头畸变系数回读失败", error));
  bindDistortionSaveReload();
  bindOptixProfileControls(); // OptiX 档位（#961）：先绑控件，再回读权威状态
  fetchOptixProfile().catch((error) => console.error("OptiX 档位状态回读失败", error));
}
