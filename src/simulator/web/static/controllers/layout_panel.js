// SPDX-License-Identifier: Apache-2.0
// layout_panel —— 布局存档控制器（issue #872，原 app.js「布局存档」分区）。
// 保存/载入/删除三操作 + 列表（last 指针指向的存档标注「当前」）。本区无专用状态条，
// 失败只 console.error（与 randomize/reset 按钮一致的安静风格）；操作后统一刷新列表
// （同名覆盖/删除后下拉选中项可能失效，刷新列表让前端自洽）。载入 = 场景级重摆：
// 强制拉最新视图 + 任务卡贴图随布局刷新（refreshCard，drag_select 导出）。

import { postJson, pollView } from "./observers.js";
import { refreshCard } from "./drag_select.js";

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

export function init(panelState, deps) {
  document.getElementById("layoutSaveBtn").addEventListener("click", saveLayout);
  document.getElementById("layoutLoadBtn").addEventListener("click", loadLayout);
  document.getElementById("layoutDeleteBtn").addEventListener("click", deleteLayout);
  fetchLayouts(); // 布局存档列表（issue #507）：随首帧初始化
}
