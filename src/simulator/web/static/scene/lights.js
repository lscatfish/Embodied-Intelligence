// SPDX-License-Identifier: Apache-2.0
// scene/lights.js —— 双光源模型：环境光预设 × 腕部光（issue #795；原 #747 整档
// 光影模式拆分）。
//
// 现场光照 = 两个正交来源：①外部世界光（现场顶灯/环境亮度，随现场变化、机器不可控）
// ②设备腕部光源（相机旁 LED，真机实训台唯一受机器控制的光源，DO_00 协议开关，
// 赛题任务书「光源」设备）。旧「整档光影模式」把两者混在一档——LIGHT_ON/OFF 会把
// 面板选好的环境档一起冲掉（#795 裁决修正的病根）。本模块按正交两层组织：
//
// - 环境光层 = LIGHTING_PRESETS 三档预设（ambient + 主方向光 + 阴影开关）：面板
//   下拉 / POST /api/render/lighting / simulator.yaml `lighting:` 节切换，**只动
//   环境层**；新增现场变体 = 往表里加一档，不改任何其他代码。
// - 腕部光层 = 聚光灯挂工具头相机盒（随法兰动、沿光轴朝下）：开/关**只由 DO_00
//   协议命令驱动**（协议为源、渲染为果，#763），面板/环境档切换绝不动它。
//
// 本模块是光照参数的唯一数据源——面板页与出图页共用，Python 只传环境档预设 id 与
// 腕部光开关（CapturePayload.lighting / wrist_light），不复制参数。
//
// 坐标：环境光源位置/目标点为基系坐标（Z 向上，米），挂在基系根组上（createScene
// 的 baseGroup），面板页的显示旋转由根组吸收——两宿主共用同一组数值，无宿主分支。

import * as THREE from "three";

// 环境光预设表（调参基准 = 反伽马还原的真机参照照片 data/benchmark_photos/，
// #743 验收口径：人眼并排对比）。三档均为「外部世界光」设计，与腕部光正交。
export const LIGHTING_PRESETS = {
  // 标准顶光（默认）：对标真机顶灯（反伽马参照图 00_20260801114212066）——明亮
  // 均匀、阴影柔和且落在方块图像左上方（光源在基系 +X/-Y 侧，目标点偏托盘工作区）
  default: {
    ambient: { color: 0xffffff, intensity: 0.6 },
    sun: { color: 0xffffff, intensity: 1.0, position: [0.9, -0.9, 1.5], target: [-0.2, 0.0, 0.0], castShadow: true },
  },
  // 压暗档：现场遮光/弱光环境量级——主光减弱偏暖、环境光降低，阴影保留
  dim: {
    ambient: { color: 0xfff4e6, intensity: 0.28 },
    sun: { color: 0xffeedd, intensity: 0.45, position: [0.9, -0.9, 1.5], target: [-0.2, 0.0, 0.0], castShadow: true },
  },
  // 残余环境光档：现场无顶光（夜间/全遮光），只有房间残余环境光（偏冷），无主光、
  // 无阴影。原 lights_off 档参数语义改造为环境光设计（#795：DO_00 关的是腕部光，
  // 不是环境光——「关灯后漆黑一片」= ambient_only 环境档 × 腕部光关 的组合表达）
  ambient_only: {
    ambient: { color: 0xe8ecf4, intensity: 0.15 },
    sun: { color: 0xffffff, intensity: 0.0, position: [0.9, -0.9, 1.5], target: [-0.2, 0.0, 0.0], castShadow: false },
  },
};

// 腕部光参数（唯一数据源）：聚光灯挂工具头相机盒（attachWristLight），随法兰动、
// 沿相机光轴（相机盒局部 +Z）朝下打。真机腕部光源 = 相机旁 LED（DO_00 控制）；
// 调参基准 = 反伽马真机参照照片（#743 口径，主会话亲调）。intensity 为物理光强
// （candela，three r170 物理光照）：decay=2 反平方衰减下，工作距离 ~0.55m 处照度
// ≈ intensity / 0.55²。
export const WRIST_LIGHT = {
  color: 0xfff2e0, // 暖白 LED
  intensity: 0.8, // 0.55m 处照度 ≈ 2.6（约为标准顶光主光 1.0 的 2.6 倍：腕部光近而集中）
  angle: 0.6, // 半锥角 rad：0.55m 工作距离覆盖半径 ~0.38m（罩住台面工作区 ±0.34m）
  penumbra: 0.4, // 锥边软化
  distance: 0, // 0 = 无距离截断（衰减全由 decay 反平方表达）
  decay: 2, // 物理反平方衰减
  castShadow: true, // 腕部光独立投影（关灯档下只亮腕部光时方块阴影仍真实）
  shadow: { mapSize: 1024, near: 0.05, far: 2.0, bias: -0.0003, normalBias: 0.005 },
};

// 环境光阴影贴图参数（各档共用，仅开关随预设）：正交阴影相机罩住工作台全域
const SHADOW = { mapSize: 2048, bound: 0.9, near: 0.2, far: 3.5, bias: -0.0003, normalBias: 0.005 };

/**
 * 创建环境光组合并挂到基系根组（环境光 + 主方向光及其目标点），按预设初始化。
 * 腕部光不在此创建——它挂在工具头相机盒上，须等实体首帧构建后由 attachWristLight
 * 挂载（相机盒那时才存在）。
 *
 * @param {THREE.Group} baseGroup 基系根组（createScene 创建）
 * @param {string} presetId LIGHTING_PRESETS 键
 * @returns {{ ambient: THREE.AmbientLight, sun: THREE.DirectionalLight, target: THREE.Object3D,
 *   wrist: { light: THREE.SpotLight, target: THREE.Object3D } | null }}
 *   光照句柄组；wrist 初为 null，attachWristLight 后填充
 */
export function createLights(baseGroup, presetId = "default") {
  const ambient = new THREE.AmbientLight(0xffffff, 1);
  const sun = new THREE.DirectionalLight(0xffffff, 1);
  const target = new THREE.Object3D();
  baseGroup.add(ambient, sun, target);
  sun.target = target;

  sun.shadow.mapSize.set(SHADOW.mapSize, SHADOW.mapSize);
  const cam = sun.shadow.camera;
  cam.left = -SHADOW.bound;
  cam.right = SHADOW.bound;
  cam.top = SHADOW.bound;
  cam.bottom = -SHADOW.bound;
  cam.near = SHADOW.near;
  cam.far = SHADOW.far;
  sun.shadow.bias = SHADOW.bias;
  sun.shadow.normalBias = SHADOW.normalBias;

  const handles = { ambient, sun, target, wrist: null };
  applyLighting(handles, presetId);
  return handles;
}

/**
 * 按预设切换环境光层（幂等，面板 API/出图载荷共用）。**只动环境层**——腕部光
 * 由 applyWristLight 独立控制（DO_00 协议为源），本函数绝不触碰。未知预设 id
 * 抛错——预设表是唯一数据源，不做静默回落（根 AGENTS.md 禁过度兜底）。
 *
 * @param {ReturnType<typeof createLights>} handles
 * @param {string} presetId LIGHTING_PRESETS 键
 */
export function applyLighting(handles, presetId) {
  const preset = LIGHTING_PRESETS[presetId];
  if (!preset) {
    throw new Error(`未知环境光预设: ${presetId}（可选：${Object.keys(LIGHTING_PRESETS).join(" / ")}）`);
  }
  handles.ambient.color.setHex(preset.ambient.color);
  handles.ambient.intensity = preset.ambient.intensity;
  handles.sun.color.setHex(preset.sun.color);
  handles.sun.intensity = preset.sun.intensity;
  handles.sun.position.set(...preset.sun.position);
  handles.target.position.set(...preset.sun.target);
  handles.sun.castShadow = preset.sun.castShadow;
}

/**
 * 创建腕部光并挂到工具头相机盒（实体首帧构建后调用一次，两宿主同入口）。
 *
 * 灯与目标点都作为 cameraBox 子对象：相机盒每帧按视图安装参数（位置偏移 + 光轴
 * 倾角）摆位（scene/index.js applyView），腕部光随之移动并始终沿光轴（相机盒
 * 局部 +Z）朝下——无需每帧重摆。聚光灯位置取盒中心略偏工作方向（局部 +Z 1cm），
 * 目标点在光轴上 0.5m 处（只定方向，距离由 decay 表达）。
 *
 * @param {ReturnType<typeof createLights>} handles
 * @param {THREE.Object3D} cameraBox 工具头相机盒（entities.js buildEntities 产物）
 */
export function attachWristLight(handles, cameraBox) {
  const light = new THREE.SpotLight(
    WRIST_LIGHT.color,
    WRIST_LIGHT.intensity,
    WRIST_LIGHT.distance,
    WRIST_LIGHT.angle,
    WRIST_LIGHT.penumbra,
    WRIST_LIGHT.decay,
  );
  light.position.set(0, 0, 0.01);
  // 初始默认关：未收到显式 wrist_light 载荷的出图请求保持关闭（确定性默认值——
  // 生产 runner 恒显式下发光态；不携光态的调用方得到「无腕部光」的旧观感基线）。
  // 面板页首帧轮询视图载荷 wrist_light 后同步到真实协议灯态
  light.visible = false;
  const target = new THREE.Object3D();
  target.position.set(0, 0, 0.5);
  cameraBox.add(light, target);
  light.target = target;

  light.castShadow = WRIST_LIGHT.castShadow;
  light.shadow.mapSize.set(WRIST_LIGHT.shadow.mapSize, WRIST_LIGHT.shadow.mapSize);
  light.shadow.camera.near = WRIST_LIGHT.shadow.near;
  light.shadow.camera.far = WRIST_LIGHT.shadow.far;
  light.shadow.bias = WRIST_LIGHT.shadow.bias;
  light.shadow.normalBias = WRIST_LIGHT.shadow.normalBias;

  handles.wrist = { light, target };
}

/**
 * 腕部光开关（幂等）。唯一调用源 = DO_00 协议链路（CapturePayload.wrist_light /
 * 面板视图载荷 wrist_light 字段）——环境档切换（applyLighting）与本函数正交。
 * 前置：attachWristLight 已挂载（实体首帧后；未挂载时访问 handles.wrist 自然抛错，
 * 不静默跳过——调用顺序由 applyView/renderCapture 保证）。
 *
 * @param {ReturnType<typeof createLights>} handles
 * @param {boolean} on true = 腕部光亮
 */
export function applyWristLight(handles, on) {
  handles.wrist.light.visible = on === true;
}
