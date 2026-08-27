// SPDX-License-Identifier: Apache-2.0
// 表面材质前端纯逻辑单测（issue #742 / #752 PR-3）：node 内置 test runner。
//
// 覆盖 scene/materials.js（刻意不 import three，node 直接 import：档案校验/参数
// 映射/surface 白名单/fetch 缓存/applyMaterials——THREE 经依赖注入）与
// panel_logic.js 材质部分（下拉选项映射 + 激活请求载荷）。后端端点行为由
// tests/simulator/test_panel_materials.py（pytest）覆盖；真实 WebGL 出图的材质
// 语义由 tests/simulator/render/webgl/（skipif）覆盖。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  applyMaterials,
  fetchProfile,
  materialFromProfile,
  parseProfile,
  SURFACES,
  surfaceMesh,
} from "../../../src/simulator/web/static/scene/materials.js";
import { materialOptions, materialRequest } from "../../../src/simulator/web/static/panel_logic.js";

// 基准合法档案（与 simulator_materials/painted_steel.json 同 schema）
const VALID_PROFILE = {
  name: "painted_steel",
  label: "喷漆钢板",
  surface: "table",
  baseColor: "0x808080",
  metalness: 0.0,
  roughness: 0.65,
  clearcoat: 0.0,
  clearcoatRoughness: 0.0,
};

// ---------- surface 白名单（前后端契约，服务端单一来源 mount.MATERIAL_SURFACES） ----------

test("SURFACES：table / tray_board 两表面", () => {
  assert.deepEqual(SURFACES, ["table", "tray_board"]);
});

// ---------- 档案校验与参数映射（parseProfile 纯函数） ----------

test("parseProfile：合法档案 → 规范化参数（baseColor 十六进制串 → 数值）", () => {
  const profile = parseProfile(VALID_PROFILE);
  assert.deepEqual(profile, {
    name: "painted_steel",
    label: "喷漆钢板",
    surface: "table",
    baseColor: 0x808080,
    metalness: 0.0,
    roughness: 0.65,
    clearcoat: 0.0,
    clearcoatRoughness: 0.0,
    // 可选 texture 键缺省 null（拟真渲染：纹理族名，scene/textures/ 注册表消费）
    texture: null,
  });
});

test("parseProfile：可选 texture 键（纹理族名）——非空字符串放行、空串/非字符串抛错", () => {
  assert.equal(parseProfile({ ...VALID_PROFILE, texture: "steel" }).texture, "steel");
  for (const bad of ["", "  ", 42, true]) {
    assert.throws(() => parseProfile({ ...VALID_PROFILE, texture: bad }), /texture/, `texture=${JSON.stringify(bad)} 应抛错`);
  }
});

test("parseProfile：缺任一必需键 → 抛错（不静默补默认）", () => {
  for (const key of Object.keys(VALID_PROFILE)) {
    const broken = { ...VALID_PROFILE };
    delete broken[key];
    assert.throws(() => parseProfile(broken), new RegExp(key), `缺 ${key} 应抛错`);
  }
});

test("parseProfile：有界参数越界 / 非数值 → 抛错", () => {
  for (const key of ["metalness", "roughness", "clearcoat", "clearcoatRoughness"]) {
    for (const bad of [-0.1, 1.5, "0.5", true, null]) {
      const broken = { ...VALID_PROFILE, [key]: bad };
      assert.throws(() => parseProfile(broken), new RegExp(key), `${key}=${bad} 应抛错`);
    }
    // 边界值 0 / 1 合法
    assert.equal(parseProfile({ ...VALID_PROFILE, [key]: 0 })[key], 0);
    assert.equal(parseProfile({ ...VALID_PROFILE, [key]: 1 })[key], 1);
  }
});

test("parseProfile：baseColor 非 0xRRGGBB 字符串 → 抛错", () => {
  for (const bad of ["808080", "#808080", "0x8080", "0x80808080", 8421504, null]) {
    assert.throws(() => parseProfile({ ...VALID_PROFILE, baseColor: bad }), /baseColor/);
  }
});

test("parseProfile：name/label 非字符串或空串 → 抛错", () => {
  for (const key of ["name", "label"]) {
    for (const bad of ["", "   ", 123, null]) {
      assert.throws(() => parseProfile({ ...VALID_PROFILE, [key]: bad }), new RegExp(key));
    }
  }
});

test("parseProfile：surface 不在白名单（table/tray_board）→ 抛错", () => {
  for (const bad of ["slot", "", null, 123]) {
    assert.throws(() => parseProfile({ ...VALID_PROFILE, surface: bad }), /surface/);
  }
  // 合法两个 surface 值都放行
  assert.equal(parseProfile({ ...VALID_PROFILE, surface: "tray_board" }).surface, "tray_board");
});

// ---------- 工厂（materialFromProfile，THREE 依赖注入） ----------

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

test("materialFromProfile：档案 → MeshPhysicalMaterial 参数直传（color = 解析后数值）", () => {
  const { THREE, created } = fakeThree();
  const material = materialFromProfile(
    parseProfile({ ...VALID_PROFILE, roughness: 0.15, clearcoat: 0.3, clearcoatRoughness: 0.2 }),
    THREE
  );
  assert.equal(created.length, 1);
  assert.deepEqual(
    { color: material.color, metalness: material.metalness, roughness: material.roughness,
      clearcoat: material.clearcoat, clearcoatRoughness: material.clearcoatRoughness },
    { color: 0x808080, metalness: 0.0, roughness: 0.15, clearcoat: 0.3, clearcoatRoughness: 0.2 }
  );
});

// ---------- surface → 网格映射 ----------

test("surfaceMesh：table → tableMesh、tray_board → trayBoard；未知 surface 抛错", () => {
  const entities = { tableMesh: { id: "table" }, trayBoard: { id: "trayBoard" } };
  assert.equal(surfaceMesh(entities, "table"), entities.tableMesh);
  assert.equal(surfaceMesh(entities, "tray_board"), entities.trayBoard);
  assert.throws(() => surfaceMesh(entities, "slot"), /未知材质表面/);
});

// ---------- 档案 fetch + 缓存（fetchImpl 注入） ----------

function jsonResponse(json) {
  return { ok: true, status: 200, json: async () => json };
}

test("fetchProfile：按档案名 fetch /materials/<名>.json 并校验", async () => {
  const calls = [];
  const fetchImpl = async (url) => {
    calls.push(url);
    return jsonResponse(VALID_PROFILE);
  };
  const profile = await fetchProfile("painted_steel", { fetchImpl, cache: new Map() });
  assert.deepEqual(calls, ["/materials/painted_steel.json"]);
  assert.equal(profile.name, "painted_steel");
});

test("fetchProfile：命中缓存不再发请求（切换零开销）", async () => {
  let calls = 0;
  const fetchImpl = async () => {
    calls += 1;
    return jsonResponse(VALID_PROFILE);
  };
  const cache = new Map();
  await fetchProfile("painted_steel", { fetchImpl, cache });
  await fetchProfile("painted_steel", { fetchImpl, cache });
  assert.equal(calls, 1);
});

test("fetchProfile：404 / 坏档案 → 抛错（不静默回落）", async () => {
  const fetchImpl = async () => ({ ok: false, status: 404 });
  await assert.rejects(() => fetchProfile("no_such", { fetchImpl, cache: new Map() }), /404/);
  const broken = async () => jsonResponse({ ...VALID_PROFILE, roughness: 5 });
  await assert.rejects(
    () => fetchProfile("bad", { fetchImpl: broken, cache: new Map() }),
    /roughness/
  );
});

// ---------- applyMaterials（entities/THREE 替身，锁换材质语义） ----------

function fakeEntities() {
  return {
    tableMesh: { material: { id: "old-table" }, receiveShadow: true, castShadow: false, userData: { drag: { kind: "workbench" } } },
    trayBoard: { material: { id: "old-board" }, receiveShadow: true, castShadow: true, userData: {} },
  };
}

test("applyMaterials：按映射换材质，receiveShadow/castShadow/userData.drag 保留", async () => {
  const { THREE } = fakeThree();
  const entities = fakeEntities();
  const oldTable = entities.tableMesh.material;
  await applyMaterials(entities, { table: "painted_steel" }, THREE, {
    fetchImpl: async () => jsonResponse(VALID_PROFILE),
    cache: new Map(),
  });
  assert.notEqual(entities.tableMesh.material, oldTable);
  assert.equal(entities.tableMesh.material.color, 0x808080);
  // 阴影/拖拽语义随网格保留（换的是 material，不是网格）
  assert.equal(entities.tableMesh.receiveShadow, true);
  assert.equal(entities.tableMesh.castShadow, false);
  assert.deepEqual(entities.tableMesh.userData.drag, { kind: "workbench" });
  // 映射未提到的 surface 不动
  assert.equal(entities.trayBoard.material.id, "old-board");
});

test("applyMaterials：档案归属与应用目标 surface 错配 → 抛错（如托盘档应用到桌面）", async () => {
  const { THREE } = fakeThree();
  const entities = fakeEntities();
  const trayProfile = async () => jsonResponse({ ...VALID_PROFILE, name: "tray_default", surface: "tray_board" });
  await assert.rejects(
    () => applyMaterials(entities, { table: "tray_default" }, THREE, { fetchImpl: trayProfile, cache: new Map() }),
    /不属于表面/
  );
  assert.equal(entities.tableMesh.material.id, "old-table"); // 失败不换材质
});

test("applyMaterials：未知 surface / 档案名非字符串 → 抛错；active 为空不动", async () => {
  const { THREE } = fakeThree();
  const entities = fakeEntities();
  await assert.rejects(
    () => applyMaterials(entities, { slot: "painted_steel" }, THREE, { fetchImpl: async () => jsonResponse(VALID_PROFILE), cache: new Map() }),
    /未知材质表面/
  );
  await assert.rejects(
    () => applyMaterials(entities, { table: "" }, THREE, { fetchImpl: async () => jsonResponse(VALID_PROFILE), cache: new Map() }),
    /非空字符串/
  );
  const before = entities.tableMesh.material;
  await applyMaterials(entities, null, THREE, { fetchImpl: async () => jsonResponse(VALID_PROFILE), cache: new Map() });
  await applyMaterials(entities, {}, THREE, { fetchImpl: async () => jsonResponse(VALID_PROFILE), cache: new Map() });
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
