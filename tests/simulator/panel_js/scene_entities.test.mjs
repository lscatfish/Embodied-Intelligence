// SPDX-License-Identifier: Apache-2.0
// scene/entities.js 实体构建契约单测（#1421/#1417）：node 内置 test runner。
//
// 锁的是**尺寸单一数据源与九色分档**：buildEntities 由 view 构建——槽色块只按
// view.tray.slots（托盘六槽不变）、块网格按 view.blocks 逐个构建边长
// blocks[].edge（六色 0.03、青/粉/棕 0.028，与 OptiX 实例缩放同源同值——跨语言
// 尺寸一侧由 optix test_params 锁、本件锁 JS 侧几何参数，双端以 per-block edge
// 为唯一真相）。#1417 追加板块材质挂接契约：贴纸/槽色块共享打印斑驳调制图
// （surface_texture 缓存预置后建实体断言 map 引用同一纹理）、白坯本体保留 grain。
// 几何参数经 three BoxGeometry/PlaneGeometry 公开 parameters 读
// （不改生产实现细节构造入口）。
//
// 模块静态 import three——与 post.test.mjs 同款：注册 three_vendor_loader
// resolve 钩子映射 vendor 后动态 import，vendor 缺失整体 skip（登记见
// tests/AGENTS.md）。

import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { register } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import {
  applySurfaceTextureUpdates,
  surfaceTexture,
} from "../../../src/simulator/web/static/scene/surface_texture.js";

const here = path.dirname(fileURLToPath(import.meta.url));
const staticDir = path.resolve(here, "../../../src/simulator/web/static");
const vendorThreePath = path.join(staticDir, "vendor", "three.module.min.js");
const haveVendor = existsSync(vendorThreePath);
const skipReason = "vendor three.js 缺失（正常 checkout 应自带，获取见 src/simulator/web/README.md）";

register(new URL("./three_vendor_loader.mjs", import.meta.url));

const entitiesMod = haveVendor
  ? await import(pathToFileURL(path.join(staticDir, "scene", "entities.js")).href)
  : null;
const THREE = haveVendor ? await import(pathToFileURL(vendorThreePath).href) : null;

// buildEntities 经 blockGrainMaps → createGrainTexture 消费浏览器 canvas 2d
// （方块细颗粒纹理，与尺寸断言无关）：在 node 测试环境提供最小 I/O 边界替身
// （只复制「画布 2d 上下文」表面，不复制噪声数学——纹理像素值不在本测试断言面）。
// 与既有 post.test.mjs 的 vendor 守卫同款：仅静态 import three 的模块需要。
globalThis.document = {
  createElement: () => ({
    width: 0,
    height: 0,
    getContext: () => ({
      createImageData: (w, h) => ({ data: new Uint8ClampedArray(w * h * 4), width: w, height: h }),
      putImageData: () => {},
    }),
  }),
};

// 面板视图 mock（只含 buildEntities 消费的字段；六槽六块）
function mockView({ blocks = [], slotColors = ["red", "orange", "yellow", "green", "blue", "purple"] } = {}) {
  return {
    workbench: { x: -0.502, y: -0.018, yaw: 0.0 },
    tray: {
      x: 0.18,
      y: 0.0,
      yaw: 0.0,
      slots: slotColors.map((color) => ({ color, x: 0.0, y: 0.0 })),
    },
    blocks,
    task_cards: [],
    toolhead: { flange: {}, camera: {}, suction: {} },
    geometry: {
      table_half_extent: 0.6,
      plate_half_x: 0.1485,
      plate_half_y: 0.105,
      plate_thickness: 0.006,
      card_half_x: 0.074, // A5 148×210mm 短边沿 x（#1423）
      card_half_y: 0.105, // A5 长边沿 y（#1423）
      slot_patch_half: 0.015,
    },
  };
}

test("buildEntities：方块按块建网格，边长取 blocks[].edge（九色 per-block，#1421）", { skip: haveVendor ? false : skipReason }, () => {
  const view = mockView({
    blocks: [
      { color: "red", edge: 0.03 },
      { color: "cyan", edge: 0.028 },
      { color: "pink", edge: 0.028 },
      { color: "brown", edge: 0.028 },
    ],
  });
  const entities = entitiesMod.buildEntities(view, new THREE.Group());
  for (const [color, edge] of [["red", 0.03], ["cyan", 0.028], ["pink", 0.028], ["brown", 0.028]]) {
    const group = entities.blockMeshes[color];
    assert.ok(group, `块组缺失: ${color}`);
    const body = group.children[0];
    assert.equal(body.geometry.parameters.width, edge, `${color} 本体尺寸`);
    assert.equal(body.geometry.parameters.height, edge);
    const sticker = group.children[1];
    assert.equal(sticker.geometry.parameters.width, edge, `${color} 贴纸尺寸`);
    assert.equal(sticker.geometry.parameters.height, edge);
  }
  assert.equal(Object.keys(entities.blockMeshes).length, 4, "只建视图内出现的块（无颜色→无网格）");
});

test("buildEntities：卡网格尺寸取 view.geometry.card_half_x/y（A5 148×210，#1423 尺寸单一源）", { skip: haveVendor ? false : skipReason }, () => {
  const view = mockView();
  const entities = entitiesMod.buildEntities(view, new THREE.Group());
  for (const slot of [1, 2]) {
    const card = entities.cardMeshes[slot].mesh;
    assert.equal(card.geometry.parameters.width, view.geometry.card_half_x * 2, `卡 ${slot} 沿 x 全宽（短边 148mm）`);
    assert.equal(card.geometry.parameters.height, view.geometry.card_half_y * 2, `卡 ${slot} 沿 y 全高（长边 210mm）`);
  }
});

test("buildEntities：槽色块只按托盘槽位构建（三色无槽位，不产生多余槽块）", { skip: haveVendor ? false : skipReason }, () => {
  const view = mockView({
    blocks: [{ color: "cyan", edge: 0.028 }],
    slotColors: ["red", "blue"],
  });
  const entities = entitiesMod.buildEntities(view, new THREE.Group());
  assert.deepEqual(Object.keys(entities.slotMeshes).sort(), ["blue", "red"]);
  assert.equal(entities.slotMeshes.cyan, undefined, "三色无槽位，不在槽色块表");
});

test("buildEntities：九色 COLOR_RGB 为组合键完整（渲染/检测双端引用一致）", { skip: haveVendor ? false : skipReason }, () => {
  assert.deepEqual(
    Object.keys(entitiesMod.COLOR_RGB).sort(),
    ["blue", "brown", "cyan", "green", "orange", "pink", "purple", "red", "yellow"]
  );
});

test("buildEntities：贴纸/槽色块共享打印斑驳调制图、白坯本体保留 grain（#1417）", { skip: haveVendor ? false : skipReason }, () => {
  // 出图页时序：applySurfaceTextureUpdates（页面纹理缓存）先于实体构建——
  // 这里用最小 THREE 替身把 print_mottle 规范资源预置进缓存（只伪造
  // DataTexture I/O；像素展开数学由 surface_texture.test.mjs 锁，不重复断言）
  const created = [];
  const THREE_FAKE = {
    DataTexture: class {
      constructor(data, width, height, format, type) {
        this.data = data;
        this.width = width;
        this.height = height;
        this.format = format;
        this.type = type;
        created.push(this);
      }
      dispose() {}
    },
    RGBAFormat: "RGBAFormat",
    UnsignedByteType: "UnsignedByteType",
    SRGBColorSpace: "srgb",
    NoColorSpace: "no-color-space",
    LinearFilter: "LinearFilter",
    RepeatWrapping: "RepeatWrapping",
  };
  applySurfaceTextureUpdates(
    [
      {
        id: entitiesMod.PRINT_MOTTLE_TEXTURE_ID,
        width: 2,
        height: 1,
        channels: 3,
        encoding: "RGB8",
        color_space: "srgb",
        fingerprint: "f-1417",
        bytes_b64: Buffer.from([10, 11, 12, 13, 14, 15]).toString("base64"),
      },
    ],
    [{ id: entitiesMod.PRINT_MOTTLE_TEXTURE_ID, fingerprint: "f-1417" }],
    THREE_FAKE
  );
  const mottle = surfaceTexture(entitiesMod.PRINT_MOTTLE_TEXTURE_ID);
  assert.equal(mottle, created[0], "缓存经规范资源链路填充");
  const view = mockView({
    blocks: [
      { color: "red", edge: 0.03 },
      { color: "blue", edge: 0.03 },
    ],
  });
  const entities = entitiesMod.buildEntities(view, new THREE.Group());
  // 槽色块与贴纸共用同一调制图（单一调制通道，map 恒一）
  for (const color of view.tray.slots.map((s) => s.color)) {
    assert.equal(entities.slotMeshes[color].material.map, mottle, `${color} 槽色块缺打印斑驳调制图`);
  }
  for (const block of view.blocks) {
    const group = entities.blockMeshes[block.color];
    assert.equal(group.children[1].material.map, mottle, `${block.color} 贴纸缺打印斑驳调制图`);
    assert.ok(group.children[0].material.map, `${block.color} 白坯本体应保留 grain`);
    assert.notEqual(group.children[0].material.map, mottle, `${block.color} 本体 grain 不得被 mottle 替代`);
  }
});
