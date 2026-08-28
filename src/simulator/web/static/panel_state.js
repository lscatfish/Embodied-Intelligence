// SPDX-License-Identifier: Apache-2.0
// PanelState —— 面板控制器共享状态容器（issue #872）。app.js 启动装配创建唯一实例，
// 各控制器经 init(state, deps) 读写同一对象，收敛「视图 → 面板」跨控制器共享的轮询
// 状态：
//   latestView / currentLighting / currentWristLight / currentMaterials
// 其余模块级状态（dragging/selected/viewFrozen/viewEpoch/raycaster/mountValues/
// distortionValues 等）留在各自控制器模块内，不强行收进本容器。
export function createPanelState() {
  return {
    // 最新面板视图（GET /api/panel/view 载荷）；初始视图加载前为 null
    latestView: null,
    // 当前环境光档预设（本地权威，防轮询重复应用）：面板场景即时切换经 change 事件
    // POST + applyLighting；轮询带回服务端当前预设（视图载荷 lighting）变化时同步
    currentLighting: null,
    // 当前腕部光开关（本地权威，#795 双光源模型）：腕部光唯一源 = DO_00 协议（服务端
    // 视图载荷 wrist_light），面板只读——轮询变化时同步 3D 观察窗，无面板写入口
    currentWristLight: null,
    // 当前表面材质映射（本地权威，防轮询重复应用，#752 PR-3）：{surface: 档案名}，
    // 同 currentLighting 模式——change 事件 POST + applyMaterials；轮询带回服务端
    // 当前映射（视图载荷 materials）变化时同步
    currentMaterials: null,
  };
}
