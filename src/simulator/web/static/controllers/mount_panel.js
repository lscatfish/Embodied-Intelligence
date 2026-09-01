// SPDX-License-Identifier: Apache-2.0
// mount_panel —— 工具头安装参数调参控制器（issue #872，原 app.js「工具头安装参数
// 调参」分区）。滑块 + 数值输入双控，即时生效不自动落盘，「保存到 simulator.yaml」/
// 「重置为文件值」显式持久化与回读。载荷组装/参数分组在 panel_logic 纯逻辑
// （MOUNT_GROUPS/mountRequest/flattenMountResponse，node 单测覆盖）。POST 返回体 =
// 面板视图载荷，直接应用（applyView，observers 导出）。模块级调参状态（mountValues/
// mountParamByKey/mountSliders/mountNumbers/mountDirtyGroups）留在本件，不进 PanelState。

import { applyView, postJson } from "./observers.js";
import { MOUNT_GROUPS, flattenMountResponse, mountRequest } from "../panel_logic.js";

// 滑块 + 数值输入双控：数值输入是权威值（不预设硬边界，可超出滑块宽松范围），
// 滑块拖动本地即时同步数值、松手才发 POST（吸盘 rematerialize 重建引擎场景较重，
// 拖动过程不刷屏）。载荷组装/参数分组在 panel_logic 纯逻辑（node 单测覆盖）。
const mountValues = {}; // 平铺键 `camera.dx` → 数值（权威值，数值输入为准）
const mountParamByKey = {}; // 平铺键 → 参数定义（滑块范围/步长，panel_logic MOUNT_GROUPS）
const mountSliders = {}; // 平铺键 → range 元素
const mountNumbers = {}; // 平铺键 → number 元素
// 变更分组集合（camera/suction，issue #1106）：只发送发生过变更的分组——仅相机变更时
// 服务端走字段直写不重建引擎（ADR 0018 分治），恒发全量会把相机微调打进 rematerialize
// 重路径。提交成功或失败复位后清空。
const mountDirtyGroups = new Set();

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
        mountDirtyGroups.add(group.key);
        submitMountChange();
      });
      number.addEventListener("change", () => {
        const value = Number(number.value);
        slider.value = String(Math.min(p.max, Math.max(p.min, value)));
        mountValues[key] = value;
        mountDirtyGroups.add(group.key);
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

// 调参提交：只发送变更分组（issue #1106）——吸盘参数经 rematerialize 重建引擎场景、
// 相机参数字段直写，即时生效不落盘（保存是独立按钮）。返回体 = 面板视图载荷（3D
// 工具头几何随新参数重画）。运动中拒调/非法值由服务端 409/422 透出，失败后回读
// 权威值复位（本地未提交改动一并丢弃，变更分组随之清空）。
async function submitMountChange() {
  if (mountDirtyGroups.size === 0) return; // 无变更分组不发送（空体会被服务端 400）
  const groups = [...mountDirtyGroups];
  try {
    mountStatus("");
    applyView(await postJson("/api/toolhead/mount", mountRequest(mountValues, groups)));
  } catch (error) {
    mountStatus(error.message);
    await fetchMount();
  } finally {
    mountDirtyGroups.clear();
  }
}

function bindSaveReload() {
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
}

export function init(panelState, deps) {
  buildMountPanel();
  fetchMount().catch((error) => console.error("工具头安装参数回读失败", error));
  bindSaveReload();
}
