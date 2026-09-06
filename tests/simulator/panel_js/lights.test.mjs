// SPDX-License-Identifier: Apache-2.0
// scene/lights.js 双光源正交性单测（#795；#923 参数定义改 Python 推入）：node 内置
// test runner。
//
// lights.js 静态 import three（vendor/three.module.min.js，git 跟踪入库）——
// 与 panel_logic 系测试（零依赖纯逻辑）不同，本文件需要 vendor 在场；vendor 缺失
// 时整体 skip（环境在线性登记见 tests/AGENTS.md；vendor 获取见 src/simulator/web/
// README.md）。#923 后 JS 不再有 LIGHTING_PRESETS/WRIST_LIGHT 常量表（唯一真相源
// 在 simulator.yaml lighting 节，经载荷/视图推入完整定义）——本文件锁：注入参数
// 的两条正交性（环境档切换不动腕部层、腕部开关不动环境层）、applyLighting 全量
// 应用推入定义（预设 + 阴影贴图参数）、腕部光初始默认关、腕部光挂相机盒。

import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { register } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const staticDir = path.resolve(here, "../../../src/simulator/web/static");
const vendorThreePath = path.join(staticDir, "vendor", "three.module.min.js");
const haveVendor = existsSync(vendorThreePath);
const skipReason = "vendor three.js 缺失（正常 checkout 应自带，获取见 src/simulator/web/README.md）";

// lights.js 裸导入 "three"（浏览器经 importmap 映射到 vendor）——node 无 importmap，
// 注册 resolve 钩子完成同一映射后再动态 import（见 three_vendor_loader.mjs）
register(new URL("./three_vendor_loader.mjs", import.meta.url));

const lights = haveVendor ? await import(pathToFileURL(path.join(staticDir, "scene", "lights.js")).href) : null;
const THREE = haveVendor ? await import(pathToFileURL(vendorThreePath).href) : null;
const ptLightUtils = haveVendor
  ? await import(
      pathToFileURL(
        path.join(staticDir, "vendor", "three-gpu-pathtracer", "src", "core", "utils", "sceneUpdateUtils.js")
      ).href
    )
  : null;

// Python 推入的光照定义（结构与 simulator.yaml lighting 节 / 视图载荷一致，snake_case；
// position 取现行默认 [0.9, 0.9, 1.5]（#1418 三档方位翻转后），测试只锁透传与正交语义）
const AMBIENT_ONLY_DEF = {
  preset: {
    ambient: { color: "0xe8ecf4", intensity: 0.15 },
    sun: { color: "0xffffff", intensity: 0.0, position: [0.9, 0.9, 1.5], target: [-0.2, 0.0, 0.0], cast_shadow: false },
  },
  shadow: { map_size: 2048, bound: 0.9, near: 0.2, far: 3.5, bias: -0.0003, normal_bias: 0.005 },
};
const WRIST_DEF = {
  color: "0xfff2e0",
  intensity: 0.8,
  angle: 0.6,
  penumbra: 0.4,
  distance: 0.0,
  decay: 2.0,
  cast_shadow: true,
  shadow: { map_size: 1024, near: 0.05, far: 2.0, bias: -0.0003, normal_bias: 0.005 },
};

test("lights.js：环境档切换不动腕部层、腕部开关不动环境层（双光源正交）", { skip: !haveVendor && skipReason }, () => {
  const { applyLighting, applyWristLight, attachWristLight, createLights } = lights;
  const baseGroup = new THREE.Group();
  const handles = createLights(baseGroup);
  // 腕部光挂工具头相机盒（实体首帧挂载的模拟）：light 与 target 均为相机盒子对象，
  // 参数经注入定义消费（#923：WRIST_LIGHT 常量表退役）
  const cameraBox = new THREE.Mesh(new THREE.BoxGeometry(0.03, 0.02, 0.025), new THREE.MeshBasicMaterial());
  attachWristLight(handles, cameraBox, WRIST_DEF);
  assert.ok(cameraBox.children.includes(handles.wrist.light), "腕部光应挂相机盒（随法兰动）");
  assert.ok(cameraBox.children.includes(handles.wrist.target), "腕部光目标点应挂相机盒");
  assert.equal(handles.wrist.light.intensity, WRIST_DEF.intensity, "腕部光参数来自注入定义");
  assert.equal(handles.wrist.light.angle, WRIST_DEF.angle);
  assert.equal(handles.wrist.light.shadow.mapSize.x, WRIST_DEF.shadow.map_size);
  assert.equal(handles.wrist.light.renderOrder, 1, "PT 灯纹理中腕灯固定排在面积主光之后");

  // 初始默认关（#795 §3.3：面板首帧轮询视图载荷 wrist_light 后同步协议真值）
  assert.equal(handles.wrist.light.visible, false);

  // 环境档切换（推入定义全量应用）不动腕部层
  applyWristLight(handles, true);
  applyLighting(handles, AMBIENT_ONLY_DEF);
  assert.equal(handles.wrist.light.visible, true, "环境档切换不得触碰腕部光开关");
  assert.equal(handles.ambient.intensity, AMBIENT_ONLY_DEF.preset.ambient.intensity);
  assert.equal(handles.sun.intensity, AMBIENT_ONLY_DEF.preset.sun.intensity);
  assert.equal(handles.sun.castShadow, AMBIENT_ONLY_DEF.preset.sun.cast_shadow);
  assert.equal(handles.ambient.color.getHex(), 0xe8ecf4, "颜色 \"0xRRGGBB\" 字符串经 parseInt 消费");
  // 阴影贴图参数随定义应用（sun.shadow 相机 bound/near/far）
  assert.equal(handles.sun.shadow.camera.left, -AMBIENT_ONLY_DEF.shadow.bound);
  assert.equal(handles.sun.shadow.camera.near, AMBIENT_ONLY_DEF.shadow.near);

  // 腕部开关不动环境层（逐参数对比切换前后环境光状态）
  applyWristLight(handles, false);
  assert.equal(handles.wrist.light.visible, false);
  assert.equal(handles.ambient.intensity, AMBIENT_ONLY_DEF.preset.ambient.intensity);
  assert.equal(handles.sun.intensity, AMBIENT_ONLY_DEF.preset.sun.intensity);
});

test("pathtrace：显式灯顺序优先于随机 UUID", { skip: !haveVendor && skipReason }, () => {
  const key = {
    uuid: "00000000-0000-4000-8000-000000000000",
    renderOrder: 0,
    visible: true,
    isRectAreaLight: true,
  };
  const wrist = {
    uuid: "ffffffff-ffff-4fff-bfff-ffffffffffff",
    renderOrder: 1,
    visible: true,
    isSpotLight: true,
  };
  const scene = {
    traverse(visitor) {
      visitor(wrist);
      visitor(key);
    },
  };

  assert.deepEqual(ptLightUtils.getLights(scene), [key, wrist]);
});
