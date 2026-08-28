// SPDX-License-Identifier: Apache-2.0
// arm_panel —— 机械臂控制控制器（issue #872，原 app.js「机械臂控制」分区）。
// 点动按钮盘（12 个）+ 速度挡位/步长 + 目标位姿直达表单 + 读取当前位姿。步长/挡位
// 载荷组装在 panel_logic 纯逻辑（jogRequest/gotoRequest，node 单测覆盖）；POST 后
// 返回体 = 面板视图载荷，直接应用（postView，observers 导出）。

import { flangeRpyDeg, postView } from "./observers.js";
import { JOG_AXES, gotoRequest, jogRequest } from "../panel_logic.js";

let state = null; // PanelState（app.js 创建，init 注入，readPoseBtn 读 latestView）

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
function bindReadPose() {
  document.getElementById("readPoseBtn").addEventListener("click", () => {
    const flange = state.latestView?.toolhead.flange;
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
}

export function init(panelState, deps) {
  state = panelState;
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
  bindReadPose();
}
