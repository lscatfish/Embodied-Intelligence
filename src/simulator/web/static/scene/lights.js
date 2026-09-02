// SPDX-License-Identifier: Apache-2.0
// scene/lights.js —— 双光源模型：环境光预设 × 腕部光（issue #795；原 #747 整档
// 光影模式拆分；#923 参数定义改由 Python 推入）。
//
// 现场光照 = 两个正交来源：①外部世界光（现场顶灯/环境亮度，随现场变化、机器不可控）
// ②设备腕部光源（相机旁 LED，真机实训台唯一受机器控制的光源，DO_00 协议开关，
// 赛题任务书「光源」设备）。旧「整档光影模式」把两者混在一档——LIGHT_ON/OFF 会把
// 面板选好的环境档一起冲掉（#795 裁决修正的病根）。本模块按正交两层组织：
//
// - 环境光层 = 预设定义（ambient + 主方向光 + 阴影开关）：Python 侧 simulator.yaml
//   `lighting:` 节是唯一定义源（#923：原 LIGHTING_PRESETS/WRIST_LIGHT/SHADOW 常量
//   表已退役），面板页经视图载荷 lighting 字段、出图页经 CapturePayload.lighting
//   收到**完整定义**（snake_case 键与 yaml 一致），本模块只消费推入的定义——
//   不存参数状态、不做清单校验（未知 id 在 Python 已当场拒绝）。
// - 腕部光层 = 聚光灯挂工具头相机盒（随法兰动、沿光轴朝下）：开关**只由 DO_00
//   协议命令驱动**（wrist_light 载荷/视图字段，真值 = world.toolhead.light_on），
//   面板/环境档切换绝不动它；参数定义（wrist 载荷）由 attachWristLight 消费。
//
// 坐标：环境光源位置/目标点为基系坐标（Z 向上，米），挂在基系根组上（createScene
// 的 baseGroup），面板页的显示旋转由根组吸收——两宿主共用同一组数值，无宿主分支。

import * as THREE from "three";

// "0xRRGGBB" 字符串 → THREE.Color（与材质档案/光照定义同格式；Python 校验格式）
function color(hex) {
  return new THREE.Color(Number.parseInt(hex, 16));
}

/**
 * 创建环境光组合并挂到基系根组（环境光 + 主方向光及其目标点）。
 * 参数经 applyLighting 推入（首帧载荷/视图即带完整定义）；腕部光不在此创建——
 * 它挂在工具头相机盒上，须等实体首帧构建后由 attachWristLight 挂载。
 *
 * @param {THREE.Group} baseGroup 基系根组（createScene 创建）
 * @returns {{ ambient: THREE.AmbientLight, sun: THREE.DirectionalLight, target: THREE.Object3D,
 *   wrist: { light: THREE.SpotLight, target: THREE.Object3D } | null }}
 *   光照句柄组；wrist 初为 null，attachWristLight 后填充
 */
export function createLights(baseGroup) {
  const ambient = new THREE.AmbientLight(0xffffff, 1);
  const sun = new THREE.DirectionalLight(0xffffff, 1);
  const target = new THREE.Object3D();
  baseGroup.add(ambient, sun, target);
  sun.target = target;
  return { ambient, sun, target, wrist: null };
}

/**
 * 应用环境光层定义（幂等，面板 API/出图载荷共用）。**只动环境层**——腕部光
 * 由 applyWristLight 独立控制（DO_00 协议为源），本函数绝不触碰。
 *
 * @param {ReturnType<typeof createLights>} handles
 * @param {{ preset: {ambient: {color: string, intensity: number},
 *   sun: {color: string, intensity: number, position: number[], target: number[],
 *   cast_shadow: boolean}},
 *   shadow: {map_size: number, bound: number, near: number, far: number,
 *   bias: number, normal_bias: number} }} lightingDef
 *   Python 推入的完整环境光定义（active 预设 + 阴影贴图参数；键名与 yaml 一致）
 */
export function applyLighting(handles, lightingDef) {
  const preset = lightingDef.preset;
  const shadow = lightingDef.shadow;
  handles.ambient.color.copy(color(preset.ambient.color));
  handles.ambient.intensity = preset.ambient.intensity;
  handles.sun.color.copy(color(preset.sun.color));
  handles.sun.intensity = preset.sun.intensity;
  handles.sun.position.set(...preset.sun.position);
  handles.target.position.set(...preset.sun.target);
  handles.sun.castShadow = preset.sun.cast_shadow;

  handles.sun.shadow.mapSize.set(shadow.map_size, shadow.map_size);
  const cam = handles.sun.shadow.camera;
  cam.left = -shadow.bound;
  cam.right = shadow.bound;
  cam.top = shadow.bound;
  cam.bottom = -shadow.bound;
  cam.near = shadow.near;
  cam.far = shadow.far;
  handles.sun.shadow.bias = shadow.bias;
  handles.sun.shadow.normalBias = shadow.normal_bias;
}

/**
 * 创建腕部光并挂到工具头相机盒（实体首帧构建后调用一次，两宿主同入口）。
 *
 * 灯与目标点都作为 cameraBox 子对象：相机盒每帧按视图安装参数（位置偏移 + 光轴
 * 倾角）摆位（scene/index.js applyView），腕部光随之移动并始终沿光轴（相机盒
 * 局部 +Z）朝下——无需每帧重摆。聚光灯位置取盒中心略偏工作方向（局部 +Z 1cm），
 * 目标点在光轴上 0.5m 处（只定方向，距离由 decay 表达）。
 *
 * 初始默认关：面板页首帧轮询视图载荷 wrist_light 后同步到真实协议灯态（真值 =
 * world.toolhead.light_on）；出图页首帧载荷即带开关（from_snapshot 恒显式下发光态）。
 *
 * @param {ReturnType<typeof createLights>} handles
 * @param {THREE.Object3D} cameraBox 工具头相机盒（entities.js buildEntities 产物）
 * @param {{color: string, intensity: number, angle: number, penumbra: number,
 *   distance: number, decay: number, cast_shadow: boolean,
 *   shadow: {map_size: number, near: number, far: number, bias: number,
 *   normal_bias: number}}} wristDef 腕部光参数定义（Python 推入，键名与 yaml 一致）
 */
export function attachWristLight(handles, cameraBox, wristDef) {
  const light = new THREE.SpotLight(
    color(wristDef.color),
    wristDef.intensity,
    wristDef.distance,
    wristDef.angle,
    wristDef.penumbra,
    wristDef.decay,
  );
  // #948：PT 灯纹理固定为面积主光 0 → 腕灯 1，禁止随机 UUID 改变低采样结果。
  light.renderOrder = 1;
  light.position.set(0, 0, 0.01);
  light.visible = false;
  const target = new THREE.Object3D();
  target.position.set(0, 0, 0.5);
  cameraBox.add(light, target);
  light.target = target;

  light.castShadow = wristDef.cast_shadow;
  light.shadow.mapSize.set(wristDef.shadow.map_size, wristDef.shadow.map_size);
  light.shadow.camera.near = wristDef.shadow.near;
  light.shadow.camera.far = wristDef.shadow.far;
  light.shadow.bias = wristDef.shadow.bias;
  light.shadow.normalBias = wristDef.shadow.normal_bias;

  handles.wrist = { light, target };
}

/**
 * 腕部光开关（幂等）。唯一调用源 = DO_00 协议链路（CapturePayload.wrist_light /
 * 面板视图载荷 wrist_light 字段，真值 = world.toolhead.light_on）——环境档切换
 * （applyLighting）与本函数正交。前置：attachWristLight 已挂载（实体首帧后；
 * 未挂载时访问 handles.wrist 自然抛错，不静默跳过——调用顺序由 applyView/
 * renderCapture 保证）。
 *
 * @param {ReturnType<typeof createLights>} handles
 * @param {boolean} on true = 腕部光亮
 */
export function applyWristLight(handles, on) {
  handles.wrist.light.visible = on === true;
}
