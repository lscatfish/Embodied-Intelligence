// SPDX-License-Identifier: Apache-2.0
// 仿真 Web 面板工具头安装参数调参纯逻辑单测（issue #469）：node 内置 test runner。
//
// 覆盖 panel_logic.js 的调参纯逻辑：参数分组（camera 六参 / suction 四参，与
// simulator.yaml / ADR 0018 同构）、载荷组装（平铺 values → REST POST 请求体，
// 缺省全量 / 按变更分组只发对应节——issue #1106 相机直写与吸盘重建分治的前端侧）、
// 回显铺平（GET /api/toolhead/mount 响应 → 平铺 values）。滑块宽松范围与「不预设
// 硬边界」（数值输入可超出滑块范围）在此定义。camera.rz 为绕法兰安装轴的物理安装
// 转角（全角度合法，滑块 ±π，issue #533）。后端端点行为由
// tests/simulator/test_panel_mount.py（pytest）覆盖。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  flattenMountResponse,
  MOUNT_GROUPS,
  mountRequest,
} from "../../../src/simulator/web/static/panel_logic.js";

// ---------- 参数分组（issue #469） ----------

test("MOUNT_GROUPS：camera 六参 + suction 四参，共十参（与 simulator.yaml 同构）", () => {
  const keys = MOUNT_GROUPS.map((g) => g.key);
  assert.deepEqual(keys, ["camera", "suction"]);
  const [camera, suction] = MOUNT_GROUPS;
  assert.deepEqual(
    camera.params.map((p) => p.key),
    ["dx", "dy", "dz", "rx", "ry", "rz"]
  );
  assert.deepEqual(
    suction.params.map((p) => p.key),
    ["mount_drop", "tilt_sx", "tilt_sy", "rest_length"]
  );
  const total = MOUNT_GROUPS.reduce((n, g) => n + g.params.length, 0);
  assert.equal(total, 10);
});

test("MOUNT_GROUPS：camera.rz 滑块给 ±π 宽松刻度（物理安装转角全角度合法，issue #533）", () => {
  const rz = MOUNT_GROUPS[0].params.find((p) => p.key === "rz");
  assert.ok(rz, "camera.rz 参数缺省");
  assert.equal(rz.min, -3.1416);
  assert.equal(rz.max, 3.1416);
});

test("MOUNT_GROUPS：每参数带滑块宽松范围（min/max/step），数值输入可超出", () => {
  for (const group of MOUNT_GROUPS) {
    for (const p of group.params) {
      assert.equal(typeof p.min, "number", `${group.key}.${p.key} min 缺省`);
      assert.equal(typeof p.max, "number", `${group.key}.${p.key} max 缺省`);
      assert.equal(typeof p.step, "number", `${group.key}.${p.key} step 缺省`);
      assert.ok(p.max > p.min, `${group.key}.${p.key} 范围非法`);
    }
  }
});

// ---------- 载荷组装（服务端 REST 契约） ----------

test("mountRequest：缺省全量——平铺 values → camera/suction 两节请求体（十参，数值化）", () => {
  const values = {
    "camera.dx": 0.12,
    "camera.dy": "-0.02",
    "camera.dz": 0.05,
    "camera.rx": 0.01,
    "camera.ry": -0.03,
    "camera.rz": "1.5708",
    "suction.mount_drop": 0.02,
    "suction.tilt_sx": 0.005,
    "suction.tilt_sy": -0.004,
    "suction.rest_length": 0.07,
  };
  const body = mountRequest(values);
  assert.deepEqual(body.camera, { dx: 0.12, dy: -0.02, dz: 0.05, rx: 0.01, ry: -0.03, rz: 1.5708 });
  assert.deepEqual(body.suction, { mount_drop: 0.02, tilt_sx: 0.005, tilt_sy: -0.004, rest_length: 0.07 });
  // 字符串数值被 Number 化（number 输入框 value 是字符串）
  assert.equal(typeof body.camera.dy, "number");
  assert.equal(typeof body.camera.rz, "number");
});

test("mountRequest：缺省载荷结构恰好 = camera/suction 两节（键与分组一致）", () => {
  const body = mountRequest(Object.fromEntries(MOUNT_GROUPS.flatMap((g) => g.params.map((p) => [`${g.key}.${p.key}`, 0]))));
  assert.deepEqual(Object.keys(body).sort(), ["camera", "suction"]);
  assert.deepEqual(Object.keys(body.camera).sort(), ["dx", "dy", "dz", "rx", "ry", "rz"]);
  assert.deepEqual(Object.keys(body.suction).sort(), ["mount_drop", "rest_length", "tilt_sx", "tilt_sy"]);
});

// ---------- 变更分组载荷（issue #1106：ADR 0018 相机直写/吸盘重建分治） ----------

test("mountRequest：仅 camera 分组 → 请求体只含 camera 节（服务端字段直写不重建引擎）", () => {
  const values = Object.fromEntries(MOUNT_GROUPS.flatMap((g) => g.params.map((p) => [`${g.key}.${p.key}`, 0.01])));
  const body = mountRequest(values, ["camera"]);
  // 契约断言：无 suction 节——服务端 adjust_mount 走相机直写分支（不 rematerialize）
  assert.deepEqual(Object.keys(body), ["camera"]);
  assert.deepEqual(Object.keys(body.camera).sort(), ["dx", "dy", "dz", "rx", "ry", "rz"]);
});

test("mountRequest：仅 suction 分组 → 请求体只含 suction 节（服务端 rematerialize）", () => {
  const values = Object.fromEntries(MOUNT_GROUPS.flatMap((g) => g.params.map((p) => [`${g.key}.${p.key}`, 0.05])));
  const body = mountRequest(values, ["suction"]);
  assert.deepEqual(Object.keys(body), ["suction"]);
  assert.deepEqual(Object.keys(body.suction).sort(), ["mount_drop", "rest_length", "tilt_sx", "tilt_sy"]);
});

test("mountRequest：显式两分组 = 缺省全量（顺序按传入分组）", () => {
  const values = Object.fromEntries(MOUNT_GROUPS.flatMap((g) => g.params.map((p) => [`${g.key}.${p.key}`, 0])));
  assert.deepEqual(mountRequest(values, ["camera", "suction"]), mountRequest(values));
});

test("mountRequest：未知分组键抛错（不静默产出非法请求体）", () => {
  const values = Object.fromEntries(MOUNT_GROUPS.flatMap((g) => g.params.map((p) => [`${g.key}.${p.key}`, 0])));
  assert.throws(() => mountRequest(values, ["laser"]), /未知工具头安装参数分组/);
});

// ---------- 回显铺平（GET /api/toolhead/mount） ----------

test("flattenMountResponse：camera/suction 两节 → 平铺 `camera.dx` 形式 map", () => {
  const values = flattenMountResponse({
    camera: { dx: 0.1, dy: 0.0, dz: 0.0, rx: 0.0, ry: 0.0, rz: 1.5708 },
    suction: { mount_drop: 0.0, tilt_sx: 0.0, tilt_sy: 0.0, rest_length: 0.06 },
  });
  assert.equal(values["camera.dx"], 0.1);
  assert.equal(values["camera.rz"], 1.5708);
  assert.equal(values["suction.rest_length"], 0.06);
  assert.equal(Object.keys(values).length, 10);
  // 与 mountRequest 互逆：铺平 → 组装回原两节结构
  const roundTrip = mountRequest(values);
  assert.deepEqual(roundTrip.camera, { dx: 0.1, dy: 0.0, dz: 0.0, rx: 0.0, ry: 0.0, rz: 1.5708 });
  assert.deepEqual(roundTrip.suction, { mount_drop: 0.0, tilt_sx: 0.0, tilt_sy: 0.0, rest_length: 0.06 });
});
