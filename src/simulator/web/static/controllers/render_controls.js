// SPDX-License-Identifier: Apache-2.0
// render_controls —— 灯光/材质下拉 change + 镜头畸变调参 + 相机视场角调参 +
// 通光量调参 + 出图颗粒调参 + 托盘框线线宽调参 + 方块高度调参 + OptiX 档位控制器（issue #872，
// 原 app.js 「环境光档」「表面材质」「镜头畸变调参」三分区；#961 增 OptiX 渲染档区；
// #1350 增托盘框线线宽区；#1413 增相机视场角区；#1414 增通光量区；#1415 材质
// 下拉 surface 泛化双下拉（桌面 + 托盘板）；#1419 增出图颗粒区；#1422 增方块高度区）。灯光/材质
// 下拉切换 → POST 写服务端 RenderState 唯一运行态（#923：CAPTURE 与面板预览两个
// 出图链路共享）→ 立即 pollView 拉回完整定义并应用面板场景（光照/材质的完整定义
// 只在服务端，POST 响应只有档名——视图载荷才带完整定义）；畸变五数值输入与框线
// 线宽（毫米）与视场角（度）与通光量（倍数）与颗粒（线性域 ±）改变动即生效 + 保存/重置。载荷组装在
// panel_logic 纯逻辑（lightingRequest/materialRequest/DISTORTION_PARAMS/
// distortionRequest/flattenDistortionResponse/CAMERA_FOV_UI/cameraFovRequest/
// flattenCameraFovResponse/EXPOSURE_UI/exposureRequest/flattenExposureResponse/
// GRAIN_UI/grainRequest/flattenGrainResponse/
// TRAY_LINE_WIDTH_UI/trayLineWidthRequest/flattenTrayLineWidthResponse/
// BLOCK_HEIGHT_UI/blockHeightRequest/flattenBlockHeightsResponse/
// optixProfileOptions/optixProfileRequest/flattenOptixProfileResponse，node 单测
// 覆盖）。下拉构建/同步与 postJson/pollView 在 observers（buildLightingSelect/
// fetchMaterials/sync* 属「视图 → 面板 UI 更新」域，本件只负责用户 change 交互）。
// 模块级调参状态（distortionValues/distortionNumbers/blockHeightNumbers/optix 状态）
// 留在本件，不进 PanelState。

import { postJson, pollView, syncLightingSelect, syncMaterialSelect } from "./observers.js";
import { SURFACES } from "../scene/materials.js";
import { applyTrayLineWidth } from "../scene/index.js";
import {
  BLOCK_HEIGHT_UI,
  CAMERA_FOV_UI,
  DISTORTION_PARAMS,
  EXPOSURE_UI,
  GRAIN_UI,
  TRAY_LINE_WIDTH_UI,
  blockHeightRequest,
  cameraFovRequest,
  distortionRequest,
  exposureRequest,
  grainRequest,
  flattenBlockHeightsResponse,
  flattenCameraFovResponse,
  flattenDistortionResponse,
  flattenExposureResponse,
  flattenGrainResponse,
  flattenOptixProfileResponse,
  flattenTrayLineWidthResponse,
  lightingRequest,
  materialRequest,
  materialSelectEl,
  optixProfileOptions,
  optixProfileRequest,
  trayLineWidthRequest,
} from "../panel_logic.js";

let state = null; // PanelState（app.js 创建，init 注入：currentLighting/currentMaterials）
let scene = null; // createScene 产物（init deps.scene 注入；框线线宽变化重建 decal 用）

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
// （applyMaterials 消费完整档案，无运行时 fetch）。#1415 起按 surface 循环建
// 下拉（table/tray_board 同一链路）；surface 集单一来源 = scene/materials.js
// 的 SURFACES（前端白名单），下拉 id = materialSelect-<surface> 与 observers
// 构建/同步严格对应（不硬编码第二份清单）。
function bindMaterialChange() {
  for (const surface of SURFACES) {
    bindSurfaceMaterialChange(surface);
  }
}

function bindSurfaceMaterialChange(surface) {
  materialSelectEl(surface).addEventListener("change", async (event) => {
    const material = event.target.value;
    if (!material || (state.currentMaterials && state.currentMaterials[surface] === material)) return;
    try {
      await postJson("/api/materials/activate", materialRequest(surface, material));
      await pollView(); // 拉回完整档案并应用（observers.applyView）
    } catch (error) {
      console.error(error);
      syncMaterialSelect(surface, state.currentMaterials?.[surface] ?? null); // 失败回读当前档（下拉复位）
    }
  });
}

// ---------- 镜头畸变调参（#795） ----------
// 纯数值输入（无滑块——系数无直观量程）+ 逐参数注释（panel_logic DISTORTION_PARAMS，
// owner 要求注释到每个参数）；改动即 POST 生效（GLSL 后处理，面板预览与 CAPTURE
// 同步），「保存」显式写入激活设备档案、「重置」回读档案值（同 #469 定案：
// 调参不自动落盘；写回目标自 simulator.yaml 迁移至档案 #1412）。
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
// 导出供 profile_panel 载入档案后复用同一条回读链路（禁止第二条同步通道，#1411）。
export async function fetchDistortion() {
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
      distortionStatus("已保存到设备档案");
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

// ---------- 相机视场角（#1413：物理变焦语义） ----------
// 单值数值输入（度，范围/步进 = panel_logic CAMERA_FOV_UI）；改动即 POST 生效
// （写服务端 RenderState，下一帧快照 CameraFrame.fx/fy 按新 FOV 重算直传——
// WebGL/OptiX 双端零改动），「保存」显式写入激活设备档案、「重置」回读档案值
// （同 #469 定案：调参不自动落盘；焦距不进 simulator.yaml，#1409）。
const cameraFovInput = () => document.getElementById("cameraFovInput");

function cameraFovStatus(text) {
  document.getElementById("cameraFovStatus").textContent = text ?? "";
}

// 回读当前运行态视场角（GET /api/camera/fov）填充数值输入：初始化与调参失败
// 复位共用（服务端拒绝后回读权威值）。
export async function fetchCameraFov() {
  const data = await fetch("/api/camera/fov").then((r) => r.json());
  cameraFovInput().value = String(flattenCameraFovResponse(data));
}

async function submitCameraFovChange() {
  try {
    cameraFovStatus("");
    await postJson("/api/camera/fov", cameraFovRequest(cameraFovInput().value));
  } catch (error) {
    cameraFovStatus(error.message);
    await fetchCameraFov(); // 服务端拒绝（越界 422）→ 回读权威值复位
  }
}

function bindCameraFovControls() {
  const input = cameraFovInput();
  // UI 约束单源 = panel_logic CAMERA_FOV_UI（HTML 不硬编码 min/max/step/value）
  input.min = String(CAMERA_FOV_UI.minDeg);
  input.max = String(CAMERA_FOV_UI.maxDeg);
  input.step = String(CAMERA_FOV_UI.stepDeg);
  input.value = String(CAMERA_FOV_UI.defaultDeg); // 占位初值，fetchCameraFov 回读权威值覆盖
  input.addEventListener("change", submitCameraFovChange);
  document.getElementById("cameraFovSaveBtn").addEventListener("click", async () => {
    try {
      cameraFovStatus("");
      await postJson("/api/camera/fov/save", {});
      cameraFovStatus("已保存到设备档案");
    } catch (error) {
      cameraFovStatus(error.message);
    }
  });
  document.getElementById("cameraFovReloadBtn").addEventListener("click", async () => {
    try {
      cameraFovStatus("");
      await postJson("/api/camera/fov/reload", {});
      await fetchCameraFov(); // 数值输入回读文件值
      cameraFovStatus("已重置为文件值");
    } catch (error) {
      cameraFovStatus(error.message);
    }
  });
}

// ---------- 通光量（#1414：线性域曝光增益） ----------
// 单值数值输入（倍数，范围/步进 = panel_logic EXPOSURE_UI）；改动即 POST 生效
// （写服务端 RenderState，下一帧快照 exposure 字段直传 WebGL tone map uniform 与
// OptiX 后处理内核——两链都在 Neutral 曲线前乘，同一语义），「保存」显式写入激活
// 设备档案、「重置」回读档案值（同 #469 定案：调参不自动落盘；不做自动曝光模拟）。
const exposureInput = () => document.getElementById("exposureInput");

function exposureStatus(text) {
  document.getElementById("exposureStatus").textContent = text ?? "";
}

// 回读当前运行态通光量（GET /api/camera/exposure）填充数值输入：初始化与调参失败
// 复位共用（服务端拒绝后回读权威值）。
// 导出供 profile_panel 载入档案后复用同一条回读链路（禁止第二条同步通道，#1411）。
export async function fetchExposure() {
  const data = await fetch("/api/camera/exposure").then((r) => r.json());
  exposureInput().value = String(flattenExposureResponse(data));
}

async function submitExposureChange() {
  try {
    exposureStatus("");
    await postJson("/api/camera/exposure", exposureRequest(exposureInput().value));
  } catch (error) {
    exposureStatus(error.message);
    await fetchExposure(); // 服务端拒绝（越界 422）→ 回读权威值复位
  }
}

function bindExposureControls() {
  const input = exposureInput();
  // UI 约束单源 = panel_logic EXPOSURE_UI（HTML 不硬编码 min/max/step/value）
  input.min = String(EXPOSURE_UI.min);
  input.max = String(EXPOSURE_UI.max);
  input.step = String(EXPOSURE_UI.step);
  input.value = String(EXPOSURE_UI.default); // 占位初值，fetchExposure 回读权威值覆盖
  input.addEventListener("change", submitExposureChange);
  document.getElementById("exposureSaveBtn").addEventListener("click", async () => {
    try {
      exposureStatus("");
      await postJson("/api/camera/exposure/save", {});
      exposureStatus("已保存到设备档案");
    } catch (error) {
      exposureStatus(error.message);
    }
  });
  document.getElementById("exposureReloadBtn").addEventListener("click", async () => {
    try {
      exposureStatus("");
      await postJson("/api/camera/exposure/reload", {});
      await fetchExposure(); // 数值输入回读文件值
      exposureStatus("已重置为文件值");
    } catch (error) {
      exposureStatus(error.message);
    }
  });
}

// ---------- 出图颗粒（#1419：线性域均匀亮度噪声 ±） ----------
// 单值数值输入（线性域幅度，范围/步进 = panel_logic GRAIN_UI）；改动即 POST 生效
// （写服务端 RenderState，下一帧快照 grain 字段直传 WebGL finish pass uniform 与
// OptiX 后处理内核——两链都在 tone map 后线性域同点加噪，同一语义），「保存」显式
// 写入激活设备档案、「重置」回读档案值（同 #469 定案：调参不自动落盘；0 = 关闭
// 颗粒像素级直通）。
const grainInput = () => document.getElementById("grainInput");

function grainStatus(text) {
  document.getElementById("grainStatus").textContent = text ?? "";
}

// 回读当前运行态颗粒幅度（GET /api/camera/grain）填充数值输入：初始化与调参失败
// 复位共用（服务端拒绝后回读权威值）。
// 导出供 profile_panel 载入档案后复用同一条回读链路（禁止第二条同步通道，#1411）。
export async function fetchGrain() {
  const data = await fetch("/api/camera/grain").then((r) => r.json());
  grainInput().value = String(flattenGrainResponse(data));
}

async function submitGrainChange() {
  try {
    grainStatus("");
    await postJson("/api/camera/grain", grainRequest(grainInput().value));
  } catch (error) {
    grainStatus(error.message);
    await fetchGrain(); // 服务端拒绝（越界 422）→ 回读权威值复位
  }
}

function bindGrainControls() {
  const input = grainInput();
  // UI 约束单源 = panel_logic GRAIN_UI（HTML 不硬编码 min/max/step/value）
  input.min = String(GRAIN_UI.min);
  input.max = String(GRAIN_UI.max);
  input.step = String(GRAIN_UI.step);
  input.value = String(GRAIN_UI.default); // 占位初值，fetchGrain 回读权威值覆盖
  input.addEventListener("change", submitGrainChange);
  document.getElementById("grainSaveBtn").addEventListener("click", async () => {
    try {
      grainStatus("");
      await postJson("/api/camera/grain/save", {});
      grainStatus("已保存到设备档案");
    } catch (error) {
      grainStatus(error.message);
    }
  });
  document.getElementById("grainReloadBtn").addEventListener("click", async () => {
    try {
      grainStatus("");
      await postJson("/api/camera/grain/reload", {});
      await fetchGrain(); // 数值输入回读文件值
      grainStatus("已重置为文件值");
    } catch (error) {
      grainStatus(error.message);
    }
  });
}

// ---------- 托盘框线线宽（#1350） ----------
// 单值数值输入（毫米，范围/步进 = panel_logic TRAY_LINE_WIDTH_UI）；改动即 POST
// 生效（写服务端 RenderState，下次出图经快照载荷下发；面板侧同步推
// applyTrayLineWidth 懒重建 decal），「保存」显式写入激活设备档案、「重置」回读
// 档案值（同 #469 定案：调参不自动落盘；写回目标自 simulator.yaml 迁移至档案
// #1412）。
const trayLineWidthInput = () => document.getElementById("trayLineWidthInput");

function trayLineWidthStatus(text) {
  document.getElementById("trayLineWidthStatus").textContent = text ?? "";
}

// 回读当前运行态线宽（GET /api/tray-print/line-width）填充数值输入并同步场景
// decal：初始化与调参失败复位共用（服务端拒绝后回读权威值）。
// 导出供 profile_panel 载入档案后复用同一条回读链路（禁止第二条同步通道，#1411）。
export async function fetchTrayLineWidth() {
  const data = await fetch("/api/tray-print/line-width").then((r) => r.json());
  const widthMm = flattenTrayLineWidthResponse(data);
  trayLineWidthInput().value = String(widthMm);
  applyTrayLineWidth(scene, data.ring_line_width);
}

async function submitTrayLineWidthChange() {
  try {
    trayLineWidthStatus("");
    const data = await postJson("/api/tray-print/line-width", trayLineWidthRequest(trayLineWidthInput().value));
    applyTrayLineWidth(scene, data.ring_line_width);
  } catch (error) {
    trayLineWidthStatus(error.message);
    await fetchTrayLineWidth(); // 服务端拒绝（越界 422）→ 回读权威值复位
  }
}

function bindTrayLineWidthControls() {
  const input = trayLineWidthInput();
  // UI 约束单源 = panel_logic TRAY_LINE_WIDTH_UI（HTML 不硬编码 min/max/step/value）
  input.min = String(TRAY_LINE_WIDTH_UI.minMm);
  input.max = String(TRAY_LINE_WIDTH_UI.maxMm);
  input.step = String(TRAY_LINE_WIDTH_UI.stepMm);
  input.value = String(TRAY_LINE_WIDTH_UI.defaultMm); // 占位初值，fetchTrayLineWidth 回读权威值覆盖
  input.addEventListener("change", submitTrayLineWidthChange);
  document.getElementById("trayLineWidthSaveBtn").addEventListener("click", async () => {
    try {
      trayLineWidthStatus("");
      await postJson("/api/tray-print/line-width/save", {});
      trayLineWidthStatus("已保存到设备档案");
    } catch (error) {
      trayLineWidthStatus(error.message);
    }
  });
  document.getElementById("trayLineWidthReloadBtn").addEventListener("click", async () => {
    try {
      trayLineWidthStatus("");
      await postJson("/api/tray-print/line-width/reload", {});
      await fetchTrayLineWidth(); // 数值输入 + 场景 decal 回读文件值
      trayLineWidthStatus("已重置为文件值");
    } catch (error) {
      trayLineWidthStatus(error.message);
    }
  });
}

// ---------- 方块高度（#1422：逐块高度可调） ----------
// 逐块数值输入（毫米，范围/步进 = panel_logic BLOCK_HEIGHT_UI）；改动即 POST 生效
// （写世界块高度并重建引擎场景——物理碰撞体与双端渲染即时随动：出图/面板观察窗
// 经快照 blocks[].height 应用，前端 body scale.z 免重建），「保存」显式写入激活
// 设备档案 blocks 节、「重置」回读档案值（同 #469 定案：调参不自动落盘）。输入行
// 按 GET /api/blocks/height 的世界块序建（不硬编码第二份颜色清单）。
const blockHeightNumbers = {}; // color → number 元素（模块级调参状态，不进 PanelState）

function blockHeightStatus(text) {
  document.getElementById("blockHeightStatus").textContent = text ?? "";
}

function buildBlockHeightPanel(heightsMm) {
  const panel = document.getElementById("blockHeightPanel");
  for (const [color, heightMm] of Object.entries(heightsMm)) {
    const row = document.createElement("div");
    row.className = "block-height-row";
    const label = document.createElement("span");
    label.className = "block-height-label";
    label.textContent = color;
    const number = document.createElement("input");
    number.type = "number";
    number.id = `blockHeightInput-${color}`;
    // UI 约束单源 = panel_logic BLOCK_HEIGHT_UI（HTML 不硬编码 min/max/step/value）
    number.min = String(BLOCK_HEIGHT_UI.minMm);
    number.max = String(BLOCK_HEIGHT_UI.maxMm);
    number.step = String(BLOCK_HEIGHT_UI.stepMm);
    number.value = String(heightMm);
    blockHeightNumbers[color] = number;
    number.addEventListener("change", () => submitBlockHeightChange(color, Number(number.value)));
    row.append(label, number);
    panel.appendChild(row);
  }
}

// 回读当前世界逐块高度（GET /api/blocks/height）填充数值输入：初始化（首次建行）
// 与调参失败复位共用（服务端拒绝后回读权威值）。
export async function fetchBlockHeights() {
  const data = await fetch("/api/blocks/height").then((r) => r.json());
  const heightsMm = flattenBlockHeightsResponse(data);
  if (Object.keys(blockHeightNumbers).length === 0) {
    buildBlockHeightPanel(heightsMm);
  }
  for (const [color, heightMm] of Object.entries(heightsMm)) {
    const input = blockHeightNumbers[color];
    if (input) input.value = String(heightMm);
  }
}

async function submitBlockHeightChange(color, heightMm) {
  try {
    blockHeightStatus("");
    await postJson("/api/blocks/height", blockHeightRequest(color, heightMm));
  } catch (error) {
    blockHeightStatus(error.message);
    await fetchBlockHeights(); // 服务端拒绝（越界 422/持有中 409）→ 回读权威值复位
  }
}

function bindBlockHeightSaveReload() {
  document.getElementById("blockHeightSaveBtn").addEventListener("click", async () => {
    try {
      blockHeightStatus("");
      await postJson("/api/blocks/height/save", {});
      blockHeightStatus("已保存到设备档案");
    } catch (error) {
      blockHeightStatus(error.message);
    }
  });
  document.getElementById("blockHeightReloadBtn").addEventListener("click", async () => {
    try {
      blockHeightStatus("");
      await postJson("/api/blocks/height/reload", {});
      await fetchBlockHeights(); // 数值输入回读档案值
      blockHeightStatus("已重置为档案值");
    } catch (error) {
      blockHeightStatus(error.message);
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
  scene = deps.scene;
  bindLightingChange();
  bindMaterialChange();
  buildDistortionPanel(); // 镜头畸变调参（#795）：先建行，再回读运行态系数
  fetchDistortion().catch((error) => console.error("镜头畸变系数回读失败", error));
  bindDistortionSaveReload();
  bindCameraFovControls(); // 相机视场角（#1413）：先绑控件，再回读运行态
  fetchCameraFov().catch((error) => console.error("相机视场角回读失败", error));
  bindExposureControls(); // 通光量（#1414）：先绑控件，再回读运行态
  fetchExposure().catch((error) => console.error("通光量回读失败", error));
  bindGrainControls(); // 出图颗粒（#1419）：先绑控件，再回读运行态
  fetchGrain().catch((error) => console.error("出图颗粒回读失败", error));
  bindTrayLineWidthControls(); // 托盘框线线宽（#1350）：先绑控件，再回读运行态
  fetchTrayLineWidth().catch((error) => console.error("托盘框线线宽回读失败", error));
  bindBlockHeightSaveReload(); // 方块高度（#1422）：先绑保存/重置，再回读世界（首次建行）
  fetchBlockHeights().catch((error) => console.error("方块高度回读失败", error));
  bindOptixProfileControls(); // OptiX 档位（#961）：先绑控件，再回读权威状态
  fetchOptixProfile().catch((error) => console.error("OptiX 档位状态回读失败", error));
}
