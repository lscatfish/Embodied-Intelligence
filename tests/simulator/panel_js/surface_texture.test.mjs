// SPDX-License-Identifier: Apache-2.0
// scene/surface_texture.js 表面纹理缓存单测（#956/#1112）：node 内置 test runner。
//
// 核心锁定 R8 → RGBA(v,v,v,255) 展开（#1112）：roughnessMap 在 three 光栅
// （roughnessmap_fragment）与 pathtracer（get_surface_record）都采样 **G 通道**，
// RedFormat 的 swizzle (R,0,0,1) 会让 .g 恒 0、粗糙度归零成镜面——展开后值必在
// G 通道，且与 OptiX create_texture_resource 的 (v,v,v,255) 打包同构（两后端
// 字节语义一致）。RGB8 → RGBA 展开与行序预翻转（对齐 TextureLoader flipY）为
// #956/#989 既有契约的回归锁。Python 侧生成数学由 render/test_textures.py 锁，
// 本文件不重复断言；THREE 经依赖注入 fake（只伪造 DataTexture I/O）。
// 注意：surfaceTextureCache 是页面级模块单例，各测试用独立 id 隔离缓存状态。

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  applySurfaceTextureUpdates,
  surfaceTexture,
} from "../../../src/simulator/web/static/scene/surface_texture.js";

// 最小 THREE 替身：只记录 DataTexture 构造参数（锁上传格式而非 three 行为）
function fakeThree() {
  const created = [];
  class DataTexture {
    constructor(data, width, height, format, type) {
      this.data = data;
      this.width = width;
      this.height = height;
      this.format = format;
      this.type = type;
      this.needsUpdate = false;
      created.push(this);
    }
    dispose() {}
  }
  return {
    THREE: {
      DataTexture,
      RGBAFormat: "RGBAFormat",
      UnsignedByteType: "UnsignedByteType",
      SRGBColorSpace: "srgb",
      NoColorSpace: "no-color-space",
      LinearFilter: "LinearFilter",
      RepeatWrapping: "RepeatWrapping",
    },
    created,
  };
}

function b64(bytes) {
  return Buffer.from(bytes).toString("base64");
}

function update(id, overrides) {
  return {
    id,
    width: 2,
    height: 2,
    channels: 1,
    encoding: "R8",
    color_space: "linear",
    fingerprint: "f1",
    bytes_b64: b64([10, 200, 30, 250]),
    ...overrides,
  };
}

// ---------- R8 → RGBA(v,v,v,255) 展开（#1112 回归锁） ----------

test("R8：单通道值复制进 RGB 三通道 (v,v,v,255)——G 通道承载真值（roughnessMap 两引擎采 .g）", () => {
  const { THREE, created } = fakeThree();
  applySurfaceTextureUpdates([update("tex/r8-expand")], [{ id: "tex/r8-expand", fingerprint: "f1" }], THREE);
  const texture = created.at(-1);
  assert.equal(texture.format, THREE.RGBAFormat, "必须 RGBAFormat（RedFormat 的 G 恒 0 → 镜面）");
  assert.equal(texture.type, THREE.UnsignedByteType);
  // raw 行序（图像顶部在前）：顶行 [10,200]、底行 [30,250]；行序预翻转 → 输出首行取底行
  assert.deepEqual(
    Array.from(texture.data),
    [30, 30, 30, 255, 250, 250, 250, 255, 10, 10, 10, 255, 200, 200, 200, 255],
  );
});

test("R8：线性数据纹理 colorSpace = NoColorSpace（roughness 是物理参数，不走 sRGB）", () => {
  const { THREE, created } = fakeThree();
  applySurfaceTextureUpdates([update("tex/r8-linear")], [{ id: "tex/r8-linear", fingerprint: "f1" }], THREE);
  assert.equal(created.at(-1).colorSpace, THREE.NoColorSpace);
});

// ---------- RGB8 → RGBA 展开（#956/#989 既有契约回归锁） ----------

test("RGB8：通道序保留 + alpha=255 + 行序预翻转，sRGB 样本标 SRGBColorSpace", () => {
  const { THREE, created } = fakeThree();
  // 顶行 [(1,2,3),(4,5,6)]、底行 [(7,8,9),(10,11,12)]
  applySurfaceTextureUpdates(
    [update("tex/rgb8", { encoding: "RGB8", channels: 3, color_space: "srgb", bytes_b64: b64([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]) })],
    [{ id: "tex/rgb8", fingerprint: "f1" }],
    THREE,
  );
  const texture = created.at(-1);
  assert.equal(texture.format, THREE.RGBAFormat);
  assert.equal(texture.colorSpace, THREE.SRGBColorSpace);
  assert.deepEqual(
    Array.from(texture.data),
    [7, 8, 9, 255, 10, 11, 12, 255, 1, 2, 3, 255, 4, 5, 6, 255],
  );
});

// ---------- 缓存语义与防御性拒绝 ----------

test("同 id 同 fingerprint 幂等跳过；指纹变化替换纹理并释放旧实例", () => {
  const { THREE, created } = fakeThree();
  const refs = [{ id: "tex/cache", fingerprint: "f1" }];
  applySurfaceTextureUpdates([update("tex/cache")], refs, THREE);
  applySurfaceTextureUpdates([update("tex/cache")], refs, THREE); // 幂等
  assert.equal(created.length, 1);
  const disposed = [];
  created[0].dispose = () => disposed.push("old");
  applySurfaceTextureUpdates(
    [update("tex/cache", { fingerprint: "f2", bytes_b64: b64([1, 1, 1, 1]) })],
    [{ id: "tex/cache", fingerprint: "f2" }],
    THREE,
  );
  assert.equal(created.length, 2);
  assert.deepEqual(disposed, ["old"]);
  assert.equal(surfaceTexture("tex/cache"), created.at(-1));
});

test("refs 校验：缓存缺失 / 指纹不匹配 → 抛错（不沿用旧纹理渲染）", () => {
  const { THREE } = fakeThree();
  assert.throws(() => applySurfaceTextureUpdates([], [{ id: "缺失", fingerprint: "f" }], THREE), /缓存缺失/);
  applySurfaceTextureUpdates([update("tex/refs")], [{ id: "tex/refs", fingerprint: "f1" }], THREE);
  assert.throws(
    () => applySurfaceTextureUpdates([], [{ id: "tex/refs", fingerprint: "f2" }], THREE),
    /指纹不匹配/,
  );
});

test("未知编码 / 像素长度不匹配 → 抛错", () => {
  const { THREE } = fakeThree();
  assert.throws(
    () => applySurfaceTextureUpdates([update("tex/unknown", { encoding: "RG16" })], [], THREE),
    /未知表面纹理编码/,
  );
  assert.throws(
    () => applySurfaceTextureUpdates([update("tex/length", { bytes_b64: b64([1, 2, 3]) })], [], THREE),
    /像素长度不匹配/,
  );
});
