// SPDX-License-Identifier: Apache-2.0
// scene/lights.js 双光源正交性单测（#795）：node 内置 test runner。
//
// lights.js 静态 import three（vendor/three.module.min.js，gitignore 不入库）——
// 与 panel_logic 系测试（零依赖纯逻辑）不同，本文件需要 vendor 在场；vendor 缺失
// 时整体 skip（环境在线性登记见 tests/AGENTS.md；vendor 获取见 src/simulator/web/
// README.md）。覆盖规格点名的两条正交性：环境档切换不动腕部层、腕部开关不动环境
// 层；另锁出图页腕部光初始默认关、未知环境档抛错（不静默回落）、腕部光挂相机盒。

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
const skipReason = "vendor three.js 缺失（gitignore 不入库，获取见 src/simulator/web/README.md）";

// lights.js 裸导入 "three"（浏览器经 importmap 映射到 vendor）——node 无 importmap，
// 注册 resolve 钩子完成同一映射后再动态 import（见 three_vendor_loader.mjs）
register(new URL("./three_vendor_loader.mjs", import.meta.url));

const lights = haveVendor ? await import(pathToFileURL(path.join(staticDir, "scene", "lights.js")).href) : null;
const THREE = haveVendor ? await import(pathToFileURL(vendorThreePath).href) : null;

test("lights.js：环境档切换不动腕部层、腕部开关不动环境层（双光源正交）", { skip: !haveVendor && skipReason }, () => {
  const { LIGHTING_PRESETS, applyLighting, applyWristLight, attachWristLight, createLights } = lights;
  const baseGroup = new THREE.Group();
  const handles = createLights(baseGroup, "default");
  // 腕部光挂工具头相机盒（实体首帧挂载的模拟）：light 与 target 均为相机盒子对象
  const cameraBox = new THREE.Mesh(new THREE.BoxGeometry(0.03, 0.02, 0.025), new THREE.MeshBasicMaterial());
  attachWristLight(handles, cameraBox);
  assert.ok(cameraBox.children.includes(handles.wrist.light), "腕部光应挂相机盒（随法兰动）");
  assert.ok(cameraBox.children.includes(handles.wrist.target), "腕部光目标点应挂相机盒");

  // 初始默认关（#795 §3.3：出图页未携 wrist_light 光态保持关闭，确定性默认值）
  assert.equal(handles.wrist.light.visible, false);

  // 环境档切换（含参数组全量应用）不动腕部层
  applyWristLight(handles, true);
  applyLighting(handles, "ambient_only");
  assert.equal(handles.wrist.light.visible, true, "环境档切换不得触碰腕部光开关");
  assert.equal(handles.ambient.intensity, LIGHTING_PRESETS.ambient_only.ambient.intensity);
  assert.equal(handles.sun.intensity, LIGHTING_PRESETS.ambient_only.sun.intensity);
  assert.equal(handles.sun.castShadow, LIGHTING_PRESETS.ambient_only.sun.castShadow);

  // 腕部开关不动环境层（逐参数对比切换前后环境光状态）
  applyWristLight(handles, false);
  assert.equal(handles.wrist.light.visible, false);
  assert.equal(handles.ambient.intensity, LIGHTING_PRESETS.ambient_only.ambient.intensity);
  assert.equal(handles.sun.intensity, LIGHTING_PRESETS.ambient_only.sun.intensity);
});

test("lights.js：未知环境光预设 id 抛错（不静默回落）", { skip: !haveVendor && skipReason }, () => {
  const { applyLighting, createLights } = lights;
  const handles = createLights(new THREE.Group(), "default");
  assert.throws(() => applyLighting(handles, "no_such_preset"), /未知环境光预设/);
});
