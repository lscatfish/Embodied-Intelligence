// SPDX-License-Identifier: Apache-2.0
// 表面材质前端纯逻辑单测（issue #742 / #752 PR-3；#923 完整档案 Python 推入）：
// node 内置 test runner。
//
// 覆盖 scene/materials.js（刻意不 import three，node 直接 import：参数映射/surface
// 白名单/applyMaterials——THREE 经依赖注入）与 panel_logic.js 材质部分（下拉选项
// 映射 + 激活请求载荷）。#923 后档案**完整校验在 Python**（MaterialCatalog），
// JS 消费 Python 推入的已校验完整档案（无运行时 fetch/校验器复制）——本文件只锁
// 映射与应用行为；后端端点行为由 tests/simulator/test_panel_materials.py（pytest）
// 覆盖；真实 WebGL 出图的材质语义由 tests/simulator/render/webgl/（skipif）覆盖。

import { test } from "node:test";
import assert from "node:assert/strict";
import { applyMaterials, materialFromProfile, SURFACES, surfaceMesh } from "../../../src/simulator/web/static/scene/materials.js";
import { materialOptions, materialRequest, materialSelectEl, materialSelectId } from "../../../src/simulator/web/static/panel_logic.js";

// 基准档案（Python MaterialProfile.payload 的键结构：baseColor 已是 int——#923
// 与 simulator_materials/*.json 的 schema 对应、格式转换在 Python 完成）
const VALID_PROFILE = {
  name: "painted_steel",
  label: "喷漆钢板",
  surface: "table",
  baseColor: 0x808080,
  metalness: 0.0,
  roughness: 0.65,
  clearcoat: 0.0,
  clearcoatRoughness: 0.0,
  texture: null,
};

// ---------- surface 白名单（前后端契约，服务端单一来源 mount.MATERIAL_SURFACES） ----------

test("SURFACES：table / tray_board 两表面", () => {
  assert.deepEqual(SURFACES, ["table", "tray_board"]);
});

// ---------- 参数映射（materialFromProfile，THREE 依赖注入） ----------

// 最小 THREE 替身：只记录构造参数（不引入真实 three，锁参数映射而非 three 行为）
function fakeThree() {
  const created = [];
  class MeshPhysicalMaterial {
    constructor(params) {
      Object.assign(this, params);
      created.push(this);
    }
  }
  return { THREE: { MeshPhysicalMaterial }, created };
}

test("materialFromProfile：Python 档案 → MeshPhysicalMaterial 参数直传（color = int）", () => {
  const { THREE, created } = fakeThree();
  const material = materialFromProfile(
    { ...VALID_PROFILE, roughness: 0.15, clearcoat: 0.3, clearcoatRoughness: 0.2 },
    THREE
  );
  assert.equal(created.length, 1);
  assert.deepEqual(
    { color: material.color, metalness: material.metalness, roughness: material.roughness,
      clearcoat: material.clearcoat, clearcoatRoughness: material.clearcoatRoughness },
    { color: 0x808080, metalness: 0.0, roughness: 0.15, clearcoat: 0.3, clearcoatRoughness: 0.2 }
  );
});

test("materialFromProfile：档案缺键（Python 校验后不应发生的通道损坏）→ 防御性抛错", () => {
  const { THREE } = fakeThree();
  for (const key of ["name", "label", "surface", "baseColor", "metalness", "roughness", "clearcoat", "clearcoatRoughness"]) {
    const broken = { ...VALID_PROFILE };
    delete broken[key];
    assert.throws(() => materialFromProfile(broken, THREE), new RegExp(key), `缺 ${key} 应抛错`);
  }
});

// ---------- surface → 网格映射 ----------

test("surfaceMesh：table → tableMesh、tray_board → trayBoard；未知 surface 抛错", () => {
  const entities = { tableMesh: { id: "table" }, trayBoard: { id: "trayBoard" } };
  assert.equal(surfaceMesh(entities, "table"), entities.tableMesh);
  assert.equal(surfaceMesh(entities, "tray_board"), entities.trayBoard);
  assert.throws(() => surfaceMesh(entities, "slot"), /未知材质表面/);
});

// ---------- applyMaterials（entities/THREE 替身，锁换材质语义——档案直传无 fetch） ----------

function fakeEntities() {
  return {
    tableMesh: { material: { id: "old-table" }, receiveShadow: true, castShadow: false, userData: { drag: { kind: "workbench" } } },
    trayBoard: { material: { id: "old-board" }, receiveShadow: true, castShadow: true, userData: {} },
  };
}

test("applyMaterials：按 {surface: 完整档案} 换材质，receiveShadow/castShadow/userData.drag 保留", async () => {
  const { THREE } = fakeThree();
  const entities = fakeEntities();
  const oldTable = entities.tableMesh.material;
  await applyMaterials(entities, { table: VALID_PROFILE }, THREE);
  assert.notEqual(entities.tableMesh.material, oldTable);
  assert.equal(entities.tableMesh.material.color, 0x808080);
  // 阴影/拖拽语义随网格保留（换的是 material，不是网格）
  assert.equal(entities.tableMesh.receiveShadow, true);
  assert.equal(entities.tableMesh.castShadow, false);
  assert.deepEqual(entities.tableMesh.userData.drag, { kind: "workbench" });
  // 映射未提到的 surface 不动
  assert.equal(entities.trayBoard.material.id, "old-board");
});

test("applyMaterials：档案归属与应用目标 surface 错配 → 防御性抛错（Python 校验后不应发生）", async () => {
  const { THREE } = fakeThree();
  const entities = fakeEntities();
  const trayProfile = { ...VALID_PROFILE, name: "tray_default", surface: "tray_board" };
  await assert.rejects(() => applyMaterials(entities, { table: trayProfile }, THREE), /不属于表面/);
  assert.equal(entities.tableMesh.material.id, "old-table"); // 失败不换材质
});

test("applyMaterials：出图页通道（传了空 bindings）声明纹理但缺 binding → 显式抛错，不静默回落", async () => {
  const { THREE } = fakeThree();
  const entities = fakeEntities();
  const textured = { ...VALID_PROFILE, texture: { family: "paper", spec_version: "v1" } };
  await assert.rejects(
    () => applyMaterials(entities, { table: textured }, THREE, {}, []),
    /表面纹理绑定缺失: table/
  );
  assert.equal(entities.tableMesh.material.id, "old-table");
});

test("applyMaterials：面板观察窗通道（不传 bindings）声明纹理 → 跳过纹理挂载、材质基体正常应用（#990）", async () => {
  const { THREE } = fakeThree();
  const entities = fakeEntities();
  const textured = { ...VALID_PROFILE, texture: { family: "paper", spec_version: "v1" } };
  await applyMaterials(entities, { table: textured }, THREE);
  assert.notEqual(entities.tableMesh.material.id, "old-table"); // 材质已应用
  assert.equal(entities.tableMesh.material.color, 0x808080);
});

test("applyMaterials：未知 surface / 档案非对象 → 抛错；active 为空不动", async () => {
  const { THREE } = fakeThree();
  const entities = fakeEntities();
  await assert.rejects(() => applyMaterials(entities, { slot: VALID_PROFILE }, THREE), /未知材质表面/);
  await assert.rejects(() => applyMaterials(entities, { table: "painted_steel" }, THREE), /档案对象/);
  const before = entities.tableMesh.material;
  await applyMaterials(entities, null, THREE);
  await applyMaterials(entities, {}, THREE);
  assert.equal(entities.tableMesh.material, before); // 空映射 = 保持现状
});

// ---------- panel_logic 材质部分（选项映射 + 请求载荷） ----------

test("materialOptions：[{name, label}] → [{value, label}]，缺 label 回落档案名", () => {
  const options = materialOptions([
    { name: "painted_steel", label: "喷漆钢板" },
    { name: "white_paper", label: "白纸" },
    { name: "no_label_profile" },
  ]);
  assert.deepEqual(options, [
    { value: "painted_steel", label: "喷漆钢板" },
    { value: "white_paper", label: "白纸" },
    { value: "no_label_profile", label: "no_label_profile" },
  ]);
});

test("materialOptions：空清单 → 空选项", () => {
  assert.deepEqual(materialOptions([]), []);
});

test("materialRequest：{surface, material} 激活载荷（POST /api/materials/activate 契约）", () => {
  assert.deepEqual(materialRequest("table", "white_paper"), { surface: "table", material: "white_paper" });
});

// ---------- 材质下拉 id / 元素（#1415：命名契约与存在性显式错误的唯一实现） ----------

test("materialSelectId：id 命名契约 `materialSelect-<surface>`（前后端严格对应，单一实现）", () => {
  assert.equal(materialSelectId("table"), "materialSelect-table");
  assert.equal(materialSelectId("tray_board"), "materialSelect-tray_board");
});

test("materialSelectEl：元素存在 → 返回该元素（document 直取 id）", () => {
  const target = { value: "" };
  const original = globalThis.document;
  globalThis.document = { getElementById: (id) => (id === "materialSelect-table" ? target : null) };
  try {
    assert.equal(materialSelectEl("table"), target);
  } finally {
    globalThis.document = original ?? undefined;
  }
});

test("materialSelectEl：元素缺失（双源一侧扩充而 DOM 未同步）→ 显式 Error 带 surface 名，不裸 TypeError", () => {
  const original = globalThis.document;
  globalThis.document = { getElementById: () => null };
  try {
    for (const surface of ["table", "tray_board"]) {
      assert.throws(
        () => materialSelectEl(surface),
        new RegExp(`材质下拉不存在.*${surface}`),
        `缺 ${surface} 下拉应抛带 surface 名的显式错误`
      );
    }
  } finally {
    globalThis.document = original ?? undefined;
  }
});
