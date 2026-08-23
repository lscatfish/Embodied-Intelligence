// scene/lights.js —— 光影模式预设与光照装配（issue #747 / #752 PR-2）。
//
// 现场光照不确定性大（真机实训台光源为 DO_00 可控开关，环境光随现场变化），不做
// 单一精确对标，做一组可切换的「光影模式」预设：每档 = 环境光 + 主方向光（对标
// 真机顶灯）+ 阴影开关的完整参数组。本模块是光照参数的唯一数据源——面板页与
// 出图页共用，Python 侧只传预设 id（CapturePayload.lighting），不复制参数。
//
// 坐标：光源位置/目标点为基系坐标（Z 向上，米）。光源挂在基系根组上（createScene
// 的 baseGroup），面板页的显示旋转由根组吸收——两宿主共用同一组数值，无宿主分支。

import * as THREE from "three";

// 光影模式预设表。调参基准 = 反伽马还原的真机参照照片（data/benchmark_photos/，
// #743 验收口径：人眼并排对比）。新增现场变体 = 往表里加一档，不改代码。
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
  // DO_00 关灯：仅房间残余环境光（偏冷），无主光、无阴影
  lights_off: {
    ambient: { color: 0xe8ecf4, intensity: 0.15 },
    sun: { color: 0xffffff, intensity: 0.0, position: [0.9, -0.9, 1.5], target: [-0.2, 0.0, 0.0], castShadow: false },
  },
};

// 阴影贴图参数（各档共用，仅开关随预设）：正交阴影相机罩住工作台全域
const SHADOW = { mapSize: 2048, bound: 0.9, near: 0.2, far: 3.5, bias: -0.0003, normalBias: 0.005 };

/**
 * 创建光照组合并挂到基系根组（环境光 + 主方向光及其目标点），按预设初始化。
 *
 * @param {THREE.Group} baseGroup 基系根组（createScene 创建）
 * @param {string} presetId LIGHTING_PRESETS 键
 * @returns {{ ambient: THREE.AmbientLight, sun: THREE.DirectionalLight, target: THREE.Object3D }}
 *   光照句柄组，供 applyLighting 逐档切换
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

  const handles = { ambient, sun, target };
  applyLighting(handles, presetId);
  return handles;
}

/**
 * 按预设切换光照（幂等，面板 API/出图载荷共用）。未知预设 id 抛错——预设表是
 * 唯一数据源，不做静默回落（根 AGENTS.md 禁过度兜底）。
 *
 * @param {ReturnType<typeof createLights>} handles
 * @param {string} presetId LIGHTING_PRESETS 键
 */
export function applyLighting(handles, presetId) {
  const preset = LIGHTING_PRESETS[presetId];
  if (!preset) {
    throw new Error(`未知光影模式: ${presetId}（可选：${Object.keys(LIGHTING_PRESETS).join(" / ")}）`);
  }
  handles.ambient.color.setHex(preset.ambient.color);
  handles.ambient.intensity = preset.ambient.intensity;
  handles.sun.color.setHex(preset.sun.color);
  handles.sun.intensity = preset.sun.intensity;
  handles.sun.position.set(...preset.sun.position);
  handles.target.position.set(...preset.sun.target);
  handles.sun.castShadow = preset.sun.castShadow;
}
