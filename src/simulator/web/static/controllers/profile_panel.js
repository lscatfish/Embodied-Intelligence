// SPDX-License-Identifier: Apache-2.0
// profile_panel —— 设备档案控制器（issue #1411，新增「设备档案」分区；
// 位置在「布局存档」之前）。
// 保存/载入/删除三操作 + 列表（active 指针指向的档案标注「当前」）。本区无专用状态条，
// 失败只 console.error（与 layout_panel 一致的安静风格）；操作后统一刷新列表
// （同名覆盖/删除后下拉选中项可能失效，刷新列表让前端自洽）。
// 档案覆盖五个渲染节：镜头畸变/托盘框线线宽/相机视场角/通光量/表面材质
// （POST /api/profiles/*，服务端 RenderState 唯一运行态，见 routes/profiles.py）。
// 载入 = 渲染管线参数切换（不动场景/世界）：成功后走现有同步链路刷新面板——
// pollView({force:true}) 同步场景与材质（observers.applyView 消费视图载荷
// materials/lighting）+ render_controls 导出的 fetchDistortion/fetchCameraFov/
// fetchExposure/fetchTrayLineWidth 回读畸变数值输入/视场角数值输入/通光量数值
// 输入/框线线宽输入与场景 decal（禁止造第二条同步通道）。

import { postJson, pollView } from "./observers.js";
import {
  fetchCameraFov,
  fetchDistortion,
  fetchExposure,
  fetchGrain,
  fetchTrayLineWidth,
} from "./render_controls.js";

async function fetchProfiles() {
  try {
    // GET /api/profiles → {names: [...], active: 名|null}（与 layouts 列表同构）
    const data = await fetch("/api/profiles").then((r) => r.json());
    const select = document.getElementById("profileSelect");
    select.innerHTML = "";
    for (const name of data.names ?? []) {
      const option = document.createElement("option");
      option.value = name;
      option.textContent = name === data.active ? `${name}（当前）` : name;
      select.appendChild(option);
    }
  } catch (error) {
    console.error("设备档案列表获取失败", error);
  }
}

async function saveProfile() {
  const name = document.getElementById("profileNameInput").value.trim();
  if (!name) {
    console.error("档案名为空，未发送保存");
    return;
  }
  try {
    const resp = await postJson("/api/profiles/save", { name });
    if (resp.ok) {
      document.getElementById("profileNameInput").value = "";
    } else {
      console.error(`档案保存失败: ${resp.reason}`);
    }
  } catch (error) {
    console.error(error.message);
  } finally {
    await fetchProfiles();
  }
}

async function loadProfile() {
  const name = document.getElementById("profileSelect").value;
  if (!name) return;
  try {
    const resp = await postJson("/api/profiles/load", { name });
    if (!resp.ok) {
      console.error(`档案载入失败: ${resp.reason}`);
    } else {
      // 载入 = 渲染管线参数切换（不动世界）：强制拉最新视图同步场景/材质（视图载荷
      // materials/lighting），畸变数值输入/视场角数值输入/通光量数值输入/颗粒数值
      // 输入/框线线宽输入与场景 decal 经 render_controls 同一条回读链路刷新（load 后
      // 运行态只经服务端回读，无本地权威副本）
      await pollView({ force: true });
      await fetchDistortion();
      await fetchCameraFov();
      await fetchExposure();
      await fetchGrain();
      await fetchTrayLineWidth();
    }
  } catch (error) {
    console.error(error.message);
  } finally {
    await fetchProfiles();
  }
}

async function deleteProfile() {
  const name = document.getElementById("profileSelect").value;
  if (!name) return;
  try {
    await postJson("/api/profiles/delete", { name });
  } catch (error) {
    console.error(error.message);
  } finally {
    await fetchProfiles();
  }
}

export function init(panelState, deps) {
  document.getElementById("profileSaveBtn").addEventListener("click", saveProfile);
  document.getElementById("profileLoadBtn").addEventListener("click", loadProfile);
  document.getElementById("profileDeleteBtn").addEventListener("click", deleteProfile);
  fetchProfiles(); // 设备档案列表（issue #1411）：随首帧初始化
}
