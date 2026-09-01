// SPDX-License-Identifier: Apache-2.0
// scene/camera_box.js 相机盒安装姿态四元数单测（#1113）：node 内置 test runner。
//
// 修复背景：#533 给仿真相机补第六自由度 rz（绕法兰安装轴的全角物理安装转角），
// 但 JS 场景渲染没跟上，applyView 只乘 Ry⊗Rx，相机盒在 rz≠0 时不转。本文件锁定
// cameraBoxQuaternion = Rz(rz)⊗Ry(ry)⊗Rx(rx)，与 Python robot_protocol.pose.
// rpy_to_quaternion（Z-Y-X 序）对齐。
//
// camera_box.js 静态 import three（vendor/three.module.min.js，git 跟踪入库）——
// 与 panel_logic 系测试（零依赖纯逻辑）不同，本文件需要 vendor 在场；vendor 缺失
// 时整体 skip（环境在线性登记见 tests/AGENTS.md；vendor 获取见 src/simulator/web/
// README.md）。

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

// camera_box.js 裸导入 "three"（浏览器经 importmap 映射到 vendor）——node 无
// importmap，注册 resolve 钩子完成同一映射后再动态 import（见 three_vendor_loader.mjs）
register(new URL("./three_vendor_loader.mjs", import.meta.url));

const cameraBox = haveVendor ? await import(pathToFileURL(path.join(staticDir, "scene", "camera_box.js")).href) : null;
const THREE = haveVendor ? await import(pathToFileURL(vendorThreePath).href) : null;

// Python robot_protocol.pose.rpy_to_quaternion（Z-Y-X 序）独立 oracle：直接按公式
// 在 JS 复算，与 camera_box.js 实现互不引用。
function rpyToQuatOracle(rx, ry, rz) {
  const cr = Math.cos(rx / 2);
  const sr = Math.sin(rx / 2);
  const cp = Math.cos(ry / 2);
  const sp = Math.sin(ry / 2);
  const cy = Math.cos(rz / 2);
  const sy = Math.sin(rz / 2);
  const qw = cr * cp * cy + sr * sp * sy;
  const qx = sr * cp * cy - cr * sp * sy;
  const qy = cr * sp * cy + sr * cp * sy;
  const qz = cr * cp * sy - sr * sp * cy;
  return { x: qx, y: qy, z: qz, w: qw };
}

function assertQuatApprox(actual, expected, eps = 1e-9, msg = "") {
  assert.ok(Math.abs(actual.x - expected.x) < eps, `${msg} qx 期望 ${expected.x}，实际 ${actual.x}`);
  assert.ok(Math.abs(actual.y - expected.y) < eps, `${msg} qy 期望 ${expected.y}，实际 ${actual.y}`);
  assert.ok(Math.abs(actual.z - expected.z) < eps, `${msg} qz 期望 ${expected.z}，实际 ${actual.z}`);
  assert.ok(Math.abs(actual.w - expected.w) < eps, `${msg} qw 期望 ${expected.w}，实际 ${actual.w}`);
}

test("相机盒四元数 = Rz⊗Ry⊗Rx：与 Python rpy_to_quaternion Z-Y-X 序一致", { skip: !haveVendor && skipReason }, () => {
  // 真机对标场景：rz≈-90°（coordinate-system.md §1 记载真机拍照位 RZ≈-90°），
  // 叠加非零倾角，覆盖全角 rz 与倾角交叉
  const cases = [
    [0.1, -0.05, 0.0],
    [0.0, 0.0, Math.PI / 2],
    [0.0, 0.0, -Math.PI / 2],
    [0.05, -0.03, Math.PI / 2],
    [-0.2, 0.15, Math.PI],
    [0.3, 0.0, -2.5],
  ];
  for (const [rx, ry, rz] of cases) {
    const q = cameraBox.cameraBoxQuaternion(rx, ry, rz);
    assertQuatApprox(q, rpyToQuatOracle(rx, ry, rz), 1e-9, `(rx=${rx}, ry=${ry}, rz=${rz})`);
  }
});

test("rz=0 退化为老行为 Ry⊗Rx：不引入回归", { skip: !haveVendor && skipReason }, () => {
  for (const [rx, ry] of [
    [0.1, -0.05],
    [0.0, 0.05],
    [-0.2, 0.15],
  ]) {
    const q = cameraBox.cameraBoxQuaternion(rx, ry, 0);
    const legacy = new THREE.Quaternion()
      .setFromAxisAngle(new THREE.Vector3(0, 1, 0), ry)
      .multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), rx));
    assertQuatApprox(q, legacy, 1e-12, `(rx=${rx}, ry=${ry})`);
  }
});

test("rz 为绕法兰安装轴转角：rx=ry=0 时任意 rz 不偏光轴（法兰 +Z）", { skip: !haveVendor && skipReason }, () => {
  // rz 绕法兰局部 +Z（安装轴，Python rpy_to_quaternion 固定轴 Z-Y-X 序）——
  // 相机零倾角安装时光轴即法兰 +Z，rz 任意滚转都不改变光轴方向；
  // rx/ry≠0 时 rz 微调光轴方向由「与 Python 序一致」用例锁定（出图对齐）
  for (const rz of [0, Math.PI / 2, -Math.PI / 2, 1.2]) {
    const q = cameraBox.cameraBoxQuaternion(0, 0, rz);
    const axisZ = new THREE.Vector3(0, 0, 1).applyQuaternion(q);
    assert.ok(Math.abs(axisZ.x) < 1e-12 && Math.abs(axisZ.y) < 1e-12 && Math.abs(axisZ.z - 1) < 1e-12, `rz=${rz} 时光轴应仍为法兰 +Z`);
  }
});
