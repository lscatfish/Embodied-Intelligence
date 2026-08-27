// SPDX-License-Identifier: Apache-2.0
// scene/pathtrace/lights.js —— 路径追踪光配装（光线追踪引擎的照明模型）。
//
// 光栅管线（scene/lights.js）用 AmbientLight + DirectionalLight 近似现场光照；
// 路径追踪走物理照明：环境光层 → 等距柱状环境贴图（IBL，上亮下暗的天光渐变），
// 主光 → 矩形面积光（ShapedAreaLight，连续半影软阴影的物理来源——阴影软硬度由
// 光源视尺寸决定，真实顶灯 = 大面积灯板）。预设参数语义数据源仍是 lights.js 的
// LIGHTING_PRESETS（本模块不复制第二份参数表），只补充 PT 专属的物理映射：
// ambient → 环境贴图强度、sun → 面积光位置/朝向/尺寸/强度。
//
// 腕部光层不需要本模块：场景里的 SpotLight（lights.js attachWristLight 挂相机盒）
// 被路径追踪原生支持（MIS 采样），开关语义两引擎共用。

import * as THREE from "three";
import { GradientEquirectTexture, ShapedAreaLight } from "three-gpu-pathtracer";
import { LIGHTING_PRESETS } from "../lights.js";

// 面积光物理尺寸（米）：决定阴影半影宽度。真机顶灯为大面积灯板——0.5m 见方在
// 1.5m 高处对 30mm 方块产生约 1cm 级连续半影（对照反伽马参照图方块阴影边缘）。
const KEY_LIGHT_SIZE = 0.5;

// 光栅 → PT 强度换算（量纲不同：光栅 DirectionalLight 强度是无量纲倍率，面积光
// 强度是发光亮度）。取值对照真机原始出图（同显示变换口径）主会话目测定稿——
// 环境偏弱 + 主光偏强：方块软阴影才像参照图那样「清晰可见但边缘连续」
const ENV_INTENSITY_SCALE = 0.65;
const KEY_INTENSITY_SCALE = 6.5;

/**
 * 创建 PT 光配装并挂到基系根组（面积光初始隐藏——光栅引擎出图时不可见；
 * 引擎切换由 pathtrace/index.js 负责，本模块只管参数）。
 *
 * @param {THREE.Group} baseGroup 基系根组
 * @returns {{ key: ShapedAreaLight, keyTarget: THREE.Object3D, env: GradientEquirectTexture }}
 */
export function createPTLightRig(baseGroup) {
  const key = new ShapedAreaLight(0xffffff, 1, KEY_LIGHT_SIZE, KEY_LIGHT_SIZE);
  key.visible = false;
  const keyTarget = new THREE.Object3D();
  baseGroup.add(key, keyTarget);
  key.target = keyTarget;

  // 环境贴图：上亮下暗的天光渐变（顶灯房间的环境光形态），每档切换时重写颜色
  const env = new GradientEquirectTexture(64);
  return { key, keyTarget, env };
}

/**
 * 按预设 id 应用 PT 环境光层参数（与 lights.js applyLighting 同一预设表、同一切换
 * 时机；未知 id 抛错语义一致——预设表唯一数据源在 lights.js）。
 *
 * 映射：ambient.color/intensity → 环境贴图顶/底色与 environmentIntensity；
 * sun.color/intensity/position/target → 面积光颜色/强度/位置/朝向；
 * sun.castShadow=false 的档位（ambient_only）面积光强度归零（PT 里阴影不是开关，
// 是光的自然结果——"无阴影档"= 没有方向性主光）。
 *
 * @param {ReturnType<typeof createPTLightRig>} rig
 * @param {string} presetId LIGHTING_PRESETS 键
 */
export function applyPTLighting(rig, presetId) {
  const preset = LIGHTING_PRESETS[presetId];
  if (!preset) {
    throw new Error(`未知环境光预设: ${presetId}（可选：${Object.keys(LIGHTING_PRESETS).join(" / ")}）`);
  }

  const ambColor = new THREE.Color(preset.ambient.color);
  rig.env.topColor.copy(ambColor);
  // 地面方向环境光减半（台面下方的环境反弹天然更暗）
  rig.env.bottomColor.copy(ambColor).multiplyScalar(0.5);
  rig.env.update();
  rig.envIntensity = preset.ambient.intensity * ENV_INTENSITY_SCALE;

  rig.key.color.setHex(preset.sun.color);
  rig.key.intensity = preset.sun.castShadow ? preset.sun.intensity * KEY_INTENSITY_SCALE : 0;
  rig.key.position.set(...preset.sun.position);
  rig.keyTarget.position.set(...preset.sun.target);
}
