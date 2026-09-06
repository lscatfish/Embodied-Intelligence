// SPDX-License-Identifier: Apache-2.0
// scene/card_texture.js 任务卡纹理缓存/校验单测（#960）：node 内置 test runner。
//
// applyCardTextureUpdates/applyCachedCardTextures 的 THREE 经依赖注入传 fake
// （fake 只伪造 I/O 边界——DataTexture 构造记录入参，不复制生产数学；像素 fixture
// 全部手写小数组，Python 解码数学由 tests/simulator/render/test_card_texture.py
// 锁，本文件不重复断言解码）。card_texture.js 静态 import three（浏览器经
// importmap 映射 vendor）——node 无 importmap，注册 resolve 钩子完成同一映射后
// 动态 import；vendor 缺失时整体 skip（登记见 tests/AGENTS.md）。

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

register(new URL("./three_vendor_loader.mjs", import.meta.url));

const cardTexture = haveVendor
  ? await import(pathToFileURL(path.join(staticDir, "scene", "card_texture.js")).href)
  : null;

// ---------- fake THREE：DataTexture 构造记录入参（不渲染，锁参数语义） ----------

function fakeThree() {
  const created = [];
  class DataTexture {
    constructor(data, width, height) {
      this.data = data;
      this.width = width;
      this.height = height;
      this.disposed = false;
      created.push(this);
    }
    dispose() {
      this.disposed = true;
    }
  }
  return {
    THREE: {
      DataTexture,
      SRGBColorSpace: "srgb",
      RGBAFormat: "rgba-format",
      UnsignedByteType: "unsigned-byte",
      LinearFilter: "linear-filter",
      ClampToEdgeWrapping: "clamp-to-edge",
    },
    created,
  };
}

function fakeCardMeshes(slots) {
  const meshes = {};
  for (const slot of slots) {
    const material = { map: null, needsUpdate: false, color: { value: null, set(c) { this.value = c; } } };
    meshes[slot] = { mesh: { material } };
  }
  return meshes;
}

// 手写 RGB fixture：2×2，行序为 [上排, 下排]（数据首行 = 图像顶部）
function rgbB64(bytes) {
  return Buffer.from(bytes).toString("base64");
}

// 2×2 fixture：上行红蓝、下行绿黄（不对称，可锁行序/通道序）
const TWO_BY_TWO = {
  rgb: [
    255, 0, 0, 0, 0, 255, // 上排：红、蓝
    0, 255, 0, 255, 255, 0, // 下排：绿、黄
  ],
  width: 2,
  height: 2,
};

function updateFor(slot, rgb, width, height, fingerprint) {
  return { slot_index: slot, width, height, fingerprint: fingerprint ?? `fp-${slot}`, rgb_b64: rgbB64(rgb) };
}

test("applyCardTextureUpdates：RGB8 → RGBA8 展开正确（alpha=255、通道序保留、行序预翻转）", { skip: !haveVendor && skipReason }, () => {
  const { THREE, created } = fakeThree();
  const meshes = fakeCardMeshes([1]);
  const fp = "fp-expand";
  cardTexture.applyCardTextureUpdates(meshes, [updateFor(1, TWO_BY_TWO.rgb, 2, 2, fp)], [
    { slot_index: 1, width: 2, height: 2, fingerprint: fp },
  ], THREE);

  assert.equal(created.length, 1);
  const texture = created[0];
  assert.equal(texture.width, 2);
  assert.equal(texture.height, 2);
  assert.ok(texture.data instanceof Uint8Array);
  assert.equal(texture.data.length, 2 * 2 * 4);
  // 行序预翻转（对齐 TextureLoader flipY 语义）：数据首行（上排红蓝）落 v=1（输出数组末行）
  const rows = [0, 1].map((r) => Array.from(texture.data.slice(r * 8, r * 8 + 8)));
  assert.deepEqual(rows[1], [255, 0, 0, 255, 0, 0, 255, 255], "末行 = 数据首行（红、蓝 + alpha 255）");
  assert.deepEqual(rows[0], [0, 255, 0, 255, 255, 255, 0, 255], "首行 = 数据末行（绿、黄 + alpha 255）");
  // 采样参数契约：sRGB 色彩空间、RGBA、线性过滤、边缘 clamp
  assert.equal(texture.colorSpace, THREE.SRGBColorSpace);
  assert.equal(texture.format, THREE.RGBAFormat);
  assert.equal(texture.type, THREE.UnsignedByteType);
  assert.equal(texture.magFilter, THREE.LinearFilter);
  assert.equal(texture.minFilter, THREE.LinearFilter);
  assert.equal(texture.wrapS, THREE.ClampToEdgeWrapping);
  assert.equal(texture.wrapT, THREE.ClampToEdgeWrapping);
  assert.equal(texture.needsUpdate, true);
});

test("applyCardTextureUpdates：纹理挂 mesh（map 引用 + 材质底色让位）", { skip: !haveVendor && skipReason }, () => {
  const { THREE, created } = fakeThree();
  const meshes = fakeCardMeshes([2]);
  cardTexture.applyCardTextureUpdates(meshes, [updateFor(2, TWO_BY_TWO.rgb, 2, 2, "fp-attach")], [
    { slot_index: 2, width: 2, height: 2, fingerprint: "fp-attach" },
  ], THREE);
  assert.equal(meshes[2].mesh.material.map, created[0]);
  assert.equal(meshes[2].mesh.material.color.value, 0xffffff);
  assert.equal(meshes[2].mesh.material.needsUpdate, true);
});

test("applyCardTextureUpdates：同槽换图 dispose 旧纹理、缺 ref/错 fingerprint 显式抛错", { skip: !haveVendor && skipReason }, () => {
  const { THREE, created } = fakeThree();
  const meshes = fakeCardMeshes([3]);
  cardTexture.applyCardTextureUpdates(meshes, [updateFor(3, TWO_BY_TWO.rgb, 2, 2, "fp-v1")], [
    { slot_index: 3, width: 2, height: 2, fingerprint: "fp-v1" },
  ], THREE);
  assert.equal(created.length, 1);
  const oldTexture = created[0];
  assert.equal(oldTexture.disposed, false);

  // 换图（新指纹）：旧纹理 dispose、mesh 换新纹理
  cardTexture.applyCardTextureUpdates(meshes, [updateFor(3, TWO_BY_TWO.rgb, 2, 2, "fp-v2")], [
    { slot_index: 3, width: 2, height: 2, fingerprint: "fp-v2" },
  ], THREE);
  assert.equal(created.length, 2);
  assert.equal(oldTexture.disposed, true, "同槽替换应 dispose 旧纹理");
  assert.equal(meshes[3].mesh.material.map, created[1]);

  // 缺 ref：refs 引用未同步过缓存的槽 → 抛错
  assert.throws(
    () => cardTexture.applyCardTextureUpdates(meshes, [], [{ slot_index: 8, width: 2, height: 2, fingerprint: "fp-x" }], THREE),
    /纹理缓存缺失/
  );
  // 错 fingerprint：缓存指纹与请求不符 → 抛错（不沿用旧卡面）
  assert.throws(
    () => cardTexture.applyCardTextureUpdates(meshes, [], [{ slot_index: 3, width: 2, height: 2, fingerprint: "fp-stale" }], THREE),
    /指纹不匹配/
  );
  // 像素长度与宽高不符 → 抛错
  assert.throws(
    () => cardTexture.applyCardTextureUpdates(meshes, [updateFor(3, [1, 2, 3], 2, 2, "fp-len")], [], THREE),
    /像素长度不匹配/
  );
});

test("placeholderCardTexture：A5 竖版画布 212×300 且边框/文字居中（与 Python 占位卡同口径，#1423）", { skip: !haveVendor && skipReason }, () => {
  // 占位卡只做面板观察窗显示（观感路径）：真值路径占位卡由 Python 生成随快照下发，
  // 本件锁 JS 侧画布比例与绘制坐标——卡网格按 geometry 已是 A5 竖版，横版画布会被拉伸变形，
  // 绘制坐标若残留旧值（fillText 120/90）也即红
  const calls = [];
  let canvas = null;
  globalThis.document = {
    createElement: () => {
      canvas = {
        width: 0,
        height: 0,
        getContext: () => ({
          fillStyle: "",
          strokeStyle: "",
          lineWidth: 0,
          font: "",
          textAlign: "",
          textBaseline: "",
          fillRect: (...args) => calls.push(["fillRect", ...args]),
          strokeRect: (...args) => calls.push(["strokeRect", ...args]),
          fillText: (...args) => calls.push(["fillText", ...args]),
        }),
      };
      return canvas;
    },
  };
  const texture = cardTexture.placeholderCardTexture(1);
  assert.equal(texture.image.width, 212);
  assert.equal(texture.image.height, 300);
  // 内容绘制坐标锚：边框内缩 4px、文字居中于画布中心（坐标派生自画布尺寸，无第二份字面量）
  const strokeRectArgs = calls.find(([m]) => m === "strokeRect") ?? [];
  assert.deepEqual(strokeRectArgs.slice(1), [4, 4, canvas.width - 8, canvas.height - 8]);
  const fillTextArgs = calls.find(([m]) => m === "fillText") ?? [];
  assert.deepEqual(fillTextArgs.slice(1), ["TASK 1", canvas.width / 2, canvas.height / 2]);
});

test("applyCachedCardTextures：消费缓存挂网格（幂等零动作），首帧 entities 未建时只更新缓存", { skip: !haveVendor && skipReason }, () => {
  const { THREE, created } = fakeThree();
  // 首帧：cardMeshes 为 null（实体未建）——只更新缓存 + 校验 refs，不抛错
  cardTexture.applyCardTextureUpdates(null, [updateFor(5, TWO_BY_TWO.rgb, 2, 2, "fp-first")], [
    { slot_index: 5, width: 2, height: 2, fingerprint: "fp-first" },
  ], THREE);
  assert.equal(created.length, 1);

  // renderCapture 建实体后：applyCachedCardTextures 从缓存挂网格，零新纹理
  const meshes = fakeCardMeshes([5]);
  cardTexture.applyCachedCardTextures(meshes, [{ slot_index: 5, width: 2, height: 2, fingerprint: "fp-first" }]);
  assert.equal(created.length, 1, "消费缓存不新建纹理");
  assert.equal(meshes[5].mesh.material.map, created[0]);
  // 幂等：重复挂载零动作（不触发材质重编译）
  cardTexture.applyCachedCardTextures(meshes, [{ slot_index: 5, width: 2, height: 2, fingerprint: "fp-first" }]);
  assert.equal(meshes[5].mesh.material.needsUpdate, true); // 首次挂载置位后未被复位
  // refs 缺失同样抛错（消费入口也校验）
  assert.throws(
    () => cardTexture.applyCachedCardTextures(meshes, [{ slot_index: 9, width: 2, height: 2, fingerprint: "fp-y" }]),
    /纹理缓存缺失/
  );
});
