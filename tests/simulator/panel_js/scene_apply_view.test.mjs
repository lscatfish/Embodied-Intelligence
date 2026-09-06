// SPDX-License-Identifier: Apache-2.0
// scene/index.js applyView 每帧高度推入契约单测（#1422）：node 内置 test runner。
//
// 锁的是**运行期推入路径**（entities.js 构建后的每帧摆位）：applyView 经
// scene.entities 的各网格把视图 blocks[].height 写入本体 scale.z 与贴纸 z
// （高度变化不重建几何——与 buildEntities 首帧值同语义，面板调高即时生效），
// 并随视图变化逐帧更新（第二次 applyView 不同高度 → 网格跟随）。
//
// 静态 import scene/index.js 会拉起 three + OrbitControls 与 scene/ 全模块图
// ——与 lights.test.mjs 同款：注册 resolve 钩子把「three」与
// 「three/addons/controls/OrbitControls.js」映射到 vendor 后动态 import，vendor
// 缺失整体 skip（登记见 tests/AGENTS.md）。场景上下文用最小可动替身（three 的
// Vector3/Quaternion 真对象，伪 buildEntities 产物；不复制场景构建逻辑——创建
// WebGL 渲染器的 createScene 不在本测试面）。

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

register(new URL("./scene_apply_view_loader.mjs", import.meta.url));

const sceneMod = haveVendor ? await import(pathToFileURL(path.join(staticDir, "scene", "index.js")).href) : null;
const THREE = haveVendor ? await import(pathToFileURL(vendorThreePath).href) : null;

// 伪 buildEntities 产物：真实 THREE 数学对象 + 空 userData（只有 applyView 消费的字段；
// 不复制生产构建逻辑——实体构建由 scene_entities.test.mjs 锁）
function fakeEntities() {
  const makeMesh = () => ({
    position: new THREE.Vector3(),
    rotation: new THREE.Euler(),
    quaternion: new THREE.Quaternion(),
    scale: new THREE.Vector3(1, 1, 1),
    userData: {},
  });
  const blockMeshes = {
    red: { ...makeMesh(), userData: { blockBody: makeMesh(), blockSticker: makeMesh() } },
    blue: { ...makeMesh(), userData: { blockBody: makeMesh(), blockSticker: makeMesh() } },
  };
  return {
    tableMesh: makeMesh(),
    trayGroup: makeMesh(),
    trayBoard: makeMesh(),
    slotMeshes: { red: makeMesh() },
    blockMeshes,
    cardMeshes: { 1: { mesh: makeMesh(), texture: null }, 2: { mesh: makeMesh(), texture: null } },
    toolheadGroup: makeMesh(),
    suctionColumn: makeMesh(),
    suctionTip: makeMesh(),
    cameraBox: makeMesh(),
  };
}

function fakeScene() {
  return { entities: fakeEntities(), trayLineWidth: 0.0002, trayPrintDirty: false, wristLight: {} };
}

function viewOf(heights, poseZ = 0.013) {
  return {
    workbench: { x: -0.502, y: -0.018, yaw: 0.0 },
    tray: {
      x: 0.18,
      y: 0.0,
      yaw: 0.0,
      pose3d: { x: 0.18, y: 0.0, z: 0.003, qw: 1.0, qx: 0.0, qy: 0.0, qz: 0.0 },
      slots: [{ color: "red", x: 0.09, y: 0.0 }],
    },
    blocks: [
      { color: "red", edge: 0.03, height: heights.red, pose3d: { x: -0.2, y: -0.1, z: poseZ, qw: 1.0, qx: 0.0, qy: 0.0, qz: 0.0 } },
      { color: "blue", edge: 0.03, height: heights.blue, pose3d: { x: -0.1, y: 0.0, z: poseZ, qw: 1.0, qx: 0.0, qy: 0.0, qz: 0.0 } },
    ],
    task_cards: [],
    toolhead: {
      flange: { x: 0.0, y: 0.0, z: 0.4, qw: 1.0, qx: 0.0, qy: 0.0, qz: 0.0 },
      suction: { axis: [0.0, 0.0, 1.0], mount: [0.0, 0.0, 0.0], rest_length: 0.06, tip_radius: 0.0045 },
      camera: { dx: 0.1, dy: 0.0, dz: 0.0, rx: 0.0, ry: 0.0, rz: 0.0 },
    },
    geometry: { table_half_extent: 0.6, plate_half_x: 0.1485, plate_half_y: 0.105, plate_thickness: 0.006 },
  };
}

test("applyView：每帧把 blocks[].height 推入本体 scale.z 与贴纸 z（#1422 免重建推高）", { skip: haveVendor ? false : skipReason }, () => {
  const scene = fakeScene();
  sceneMod.applyView(scene, viewOf({ red: 0.026, blue: 0.03 }, 0.013));
  const redBody = scene.entities.blockMeshes.red.userData.blockBody;
  const redSticker = scene.entities.blockMeshes.red.userData.blockSticker;
  assert.ok(Math.abs(redBody.scale.z - 0.026) < 1e-12, `red 本体 scale.z = ${redBody.scale.z}`);
  assert.ok(Math.abs(redSticker.position.z - (0.026 / 2 + 0.0001)) < 1e-12, `red 贴纸 z = ${redSticker.position.z}`);
  const blueBody = scene.entities.blockMeshes.blue.userData.blockBody;
  assert.ok(Math.abs(blueBody.scale.z - 0.03) < 1e-12, `blue 本体 scale.z = ${blueBody.scale.z}`);
  // 位姿仍按 pose3d 摆（推高不替代摆位）
  assert.ok(Math.abs(scene.entities.blockMeshes.red.position.x - (-0.2)) < 1e-12);
});

test("applyView：高度随视图变化逐帧跟随（面板调高即时生效，几何不重建）", { skip: haveVendor ? false : skipReason }, () => {
  const scene = fakeScene();
  sceneMod.applyView(scene, viewOf({ red: 0.026, blue: 0.03 }, 0.013));
  const body = scene.entities.blockMeshes.red.userData.blockBody;
  const sticker = scene.entities.blockMeshes.red.userData.blockSticker;
  // 第二次 applyView：高度变化 → scale.z 与贴纸 z 跟随；对象身份不变（无重建）
  sceneMod.applyView(scene, viewOf({ red: 0.045, blue: 0.03 }, 0.02));
  assert.ok(Math.abs(body.scale.z - 0.045) < 1e-12);
  assert.ok(Math.abs(sticker.position.z - (0.045 / 2 + 0.0001)) < 1e-12);
  assert.ok(Math.abs(scene.entities.blockMeshes.red.position.z - 0.02) < 1e-12);
});
