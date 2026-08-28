// SPDX-License-Identifier: Apache-2.0
// panel_actions —— 吸盘按钮 + 姿态人工干预控制器（issue #872，原 app.js「吸盘按钮 +
// 姿态人工干预」分区）。返回体为 {ok, reason?, ...} 结构化载荷（非视图载荷）：成功 →
// 拉最新视图（状态栏吸盘持有文本 / 泵工作音与按钮变色由视图 pump_on 泵态驱动）；失败
// → 面板提示原因。吸盘按钮是机械臂操作，不受场景锁约束（锁场景不锁臂，与后端语义
// 一致）；扶正/yaw 与拖拽同受场景锁约束（按钮禁用由 drag_select.updateSelectionPanel
// 经 selectionActions 管，服务端另有 ok:false 兜底）。

import { postJson, pollView } from "./observers.js";
import { getSelected } from "./drag_select.js";
import { rotateYawRequest } from "../panel_logic.js";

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

export function init(panelState, deps) {
  document.getElementById("gripBtn").addEventListener("click", () => postPanelAction("/api/panel/grip"));
  document.getElementById("releaseBtn").addEventListener("click", () => postPanelAction("/api/panel/release"));

  document.getElementById("rightBlockBtn").addEventListener("click", () => {
    const selected = getSelected();
    if (!selected || selected.kind !== "block") return;
    postPanelAction("/api/panel/right_block", { color: selected.color });
  });
  document.getElementById("rightAllBlocksBtn").addEventListener("click", () => postPanelAction("/api/panel/right_all_blocks"));

  document.querySelectorAll(".yaw-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const selected = getSelected();
      if (!selected) return;
      postPanelAction("/api/panel/rotate_yaw", rotateYawRequest(selected, Number(btn.dataset.delta)));
    });
  });
}
