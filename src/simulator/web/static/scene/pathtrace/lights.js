// SPDX-License-Identifier: Apache-2.0
// scene/pathtrace/lights.js —— 路径追踪光配装（光线追踪引擎的照明模型）。
//
// 光栅管线（scene/lights.js）用 AmbientLight + DirectionalLight 近似现场光照；
// 路径追踪走物理照明：环境光层 → 等距柱状环境贴图（IBL，上亮下暗的天光渐变），
// 主光 → 矩形面积光（ShapedAreaLight，连续半影软阴影的物理来源——阴影软硬度由
// 光源视尺寸决定，真实顶灯 = 大面积灯板）。预设参数语义数据源 = Python 推入的
// 完整光照定义（#923：simulator.yaml `lighting:` 节，本模块不复制第二份参数表），
// 只做 PT 专属的物理映射：ambient → 环境贴图强度、sun → 面积光位置/朝向/尺寸/
// 强度、pathtrace 子节的换算系数。
//
// 腕部光层不需要本模块：场景里的 SpotLight（lights.js attachWristLight 挂相机盒）
// 被路径追踪原生支持（MIS 采样），开关语义两引擎共用。

import * as THREE from "three";
import { GradientEquirectTexture, ShapedAreaLight } from "three-gpu-pathtracer";

/**
 * 创建 PT 光配装并挂到基系根组（面积光初始隐藏——光栅引擎出图时不可见；
 * 引擎切换由 pathtrace/index.js 负责，本模块只管参数）。
 *
 * @param {THREE.Group} baseGroup 基系根组
 * @param {{key_light_size: number, env_intensity_scale: number,
 *   key_intensity_scale: number}} pathtraceDef PT 换算参数定义（Python 推入：
 * 面积光尺寸决定阴影半影宽度；光栅 → PT 强度换算对照真机原始出图主会话目测定稿）
 * @returns {{ key: ShapedAreaLight, keyTarget: THREE.Object3D, env: GradientEquirectTexture,
 *   envIntensity: number }}
 */
export function createPTLightRig(baseGroup, pathtraceDef) {
  const key = new ShapedAreaLight(0xffffff, 1, pathtraceDef.key_light_size, pathtraceDef.key_light_size);
  // #948：与 scene/lights.js 的腕灯 renderOrder=1 组成稳定的 PT 灯索引顺序。
  key.renderOrder = 0;
  key.visible = false;
  const keyTarget = new THREE.Object3D();
  baseGroup.add(key, keyTarget);
  key.target = keyTarget;

  // 环境贴图：上亮下暗的天光渐变（顶灯房间的环境光形态），每档切换时重写颜色
  const env = new GradientEquirectTexture(64);
  return { key, keyTarget, env, envIntensity: 1 };
}

/**
 * 按光照定义应用 PT 环境光层参数（与 lights.js applyLighting 同一预设定义、同一
 * 切换时机；Python 侧持有预设表，未知 id 已在 Python 拒绝）。
 *
 * 映射：ambient.color/intensity → 环境贴图顶/底色与 environmentIntensity；
 * sun.color/intensity/position/target → 面积光颜色/强度/位置/朝向；
 * sun.cast_shadow=false 的档位（ambient_only）面积光强度归零（PT 里阴影不是开关，
 * 是光的自然结果——"无阴影档"= 没有方向性主光）。
 *
 * @param {ReturnType<typeof createPTLightRig>} rig
 * @param {{ preset: {ambient: {color: string, intensity: number},
 *   sun: {color: string, intensity: number, position: number[], target: number[],
 *   cast_shadow: boolean}},
 *   pathtrace: {env_intensity_scale: number, key_intensity_scale: number} }} lightingDef
 *   Python 推入的完整光照定义（active 预设 + PT 换算参数）
 */
export function applyPTLighting(rig, lightingDef) {
  const preset = lightingDef.preset;
  const pt = lightingDef.pathtrace;

  const ambColor = new THREE.Color(Number.parseInt(preset.ambient.color, 16));
  rig.env.topColor.copy(ambColor);
  // 地面方向环境光减半（台面下方的环境反弹天然更暗）
  rig.env.bottomColor.copy(ambColor).multiplyScalar(0.5);
  rig.env.update();
  rig.envIntensity = preset.ambient.intensity * pt.env_intensity_scale;

  rig.key.color.setHex(Number.parseInt(preset.sun.color, 16));
  rig.key.intensity = preset.sun.cast_shadow ? preset.sun.intensity * pt.key_intensity_scale : 0;
  rig.key.position.set(...preset.sun.position);
  rig.keyTarget.position.set(...preset.sun.target);
}
