// SPDX-License-Identifier: Apache-2.0
// 仿真 Web 面板前端（issue #407 / #482 / #487 / #752 / #872）：three.js 3D 观察窗 +
// 腕部相机 + 裁判模式。无构建原生 ES module；three.js 由 importmap 指向本地 vendor。
//
// 渲染统一（issue #752）：3D 场景构建/摆位/出图收敛到 scene/ 模块（面板与出图页
// 共用）——scene/index.js：createScene（渲染骨架 + 灯光 + 基系根组）/ applyView（摆位）；
// scene/entities.js：实体网格构建（六色 RGB 单一颜色源）+ 工具头；scene/card_texture.js：
// 任务卡贴图（占位卡/刷新）；scene/camera_math.js：相机矩阵纯逻辑（node 单测覆盖）。
// 纯逻辑分层（issue #487）：交互中不依赖 three.js 的部分在 ./panel_logic.js。
//
// 控制器分区（issue #872）：本文件收窄为启动装配——构建场景 → 建 PanelState → 逐件
// init 各控制器 → 启动两个轮询间隔 → animate。事件监听 → 调纯逻辑 → 摆场景对象的
// 交互逻辑迁至 static/controllers/（每件 `export function init(state, deps)`，deps 传
// scene 与跨控制器回调，不新增全局变量）：
// - panel_state.js：createPanelState（latestView/currentLighting/currentWristLight/
//   currentMaterials 共享状态容器）；
// - controllers/observers.js：轮询 + 视图 → 面板 UI 更新（applyView：环境光档/腕部光/
//   材质同步 + 状态栏 + 场景锁回写 + 泵音 + gripBtn 变色）+ postJson/postView 共享件；
// - controllers/drag_select.js：裁判拖拽 + 点选 + 选择面板 + 随机/重置/任务卡上传 + 锁定键；
// - controllers/arm_panel.js：机械臂点动/直达/读位姿；
// - controllers/mount_panel.js：工具头安装参数调参；
// - controllers/render_controls.js：灯光/材质下拉 change + 镜头畸变调参；
// - controllers/panel_actions.js：吸盘/扶正/yaw 步进 + 面板消息；
// - controllers/layout_panel.js：布局存档；
// - controllers/profile_panel.js：设备档案（新建/切换/保存/删除，issue #1411）。
// panel_logic.js / pump_audio.js / scene/** / index.html 不动（#487 / #871 / #752）。
//
// 数据源：sim 内部通道 GET /api/panel/view。本前端是纯渲染 + 事件回传，不再自建
// 平行世界模型：渲染消费视图 pose3d/geometry（服务端实体/模块常量单一事实源），
// 拖拽提交仍用工作台局部系 x/y/yaw（POST 载荷不变）。
//
// 坐标约定：视图位姿全部在机器人基坐标系（Z 向上，米）；baseGroup rotation.x =
// -π/2 把基系 (x,y,z) 映射为 three 世界 (x, z, -y)，组内坐标直接用基系数值。

import { createScene } from "./scene/index.js";
import { refreshCameraFrame, init as initObservers, pollView } from "./controllers/observers.js";
import {
  getDragPollState,
  init as initDragSelect,
  refreshCard,
  updateSelectionPanel,
} from "./controllers/drag_select.js";
import { init as initArmPanel } from "./controllers/arm_panel.js";
import { init as initMountPanel } from "./controllers/mount_panel.js";
import { init as initRenderControls } from "./controllers/render_controls.js";
import { init as initPanelActions } from "./controllers/panel_actions.js";
import { init as initLayoutPanel } from "./controllers/layout_panel.js";
import { init as initProfilePanel } from "./controllers/profile_panel.js";
import { createPanelState } from "./panel_state.js";
import { PumpAudio } from "./pump_audio.js";

window.__panelReady = true;

// 轮询节奏：视图 10Hz，相机图 ~2Hz（V1 轮询即可，理由见 app.py 模块 docstring）
const VIEW_INTERVAL_MS = 100;
const FRAME_INTERVAL_MS = 500;

// ---------- 渲染骨架（scene/ 模块） ----------

const container = document.getElementById("view3d");
const scene = createScene(container, { width: 800, height: 600, interactive: true });

function resize() {
  const w = container.clientWidth;
  const h = container.clientHeight;
  scene.camera.aspect = w / h;
  scene.camera.updateProjectionMatrix();
  scene.renderer.setSize(w, h);
}
window.addEventListener("resize", resize);
resize();

// 自动播放策略：AudioContext 需用户手势激活——首次任意 pointerdown 时 resume（一次性）
window.addEventListener("pointerdown", () => PumpAudio.ensure(), { once: true });

// ---------- 启动装配（issue #872）：PanelState + 逐件 init + 轮询 ----------

async function boot() {
  const state = createPanelState();
  // 跨控制器回调经 deps 注入（避免控制器间反向 import）：
  // - updateSelectionPanel / getDragPollState（drag_select）：observers.applyView 末尾
  //   随场景锁变化更新点选按钮可用性；observers.pollView 读取拖拽冻结/epoch 判定
  await initObservers(state, { scene, updateSelectionPanel, getDragPollState });
  initRenderControls(state, { scene });
  initMountPanel(state, { scene });
  initDragSelect(state, { scene });
  initArmPanel(state, { scene });
  initPanelActions(state, { scene });
  initLayoutPanel(state, { scene });
  initProfilePanel(state, { scene });
  setInterval(pollView, VIEW_INTERVAL_MS);
  setInterval(refreshCameraFrame, FRAME_INTERVAL_MS);
  refreshCard(1);
  refreshCard(2);
  pollView();
  refreshCameraFrame();
}
boot();

function animate() {
  requestAnimationFrame(animate);
  scene.controls.update();
  scene.renderer.render(scene.scene, scene.camera);
}
animate();
