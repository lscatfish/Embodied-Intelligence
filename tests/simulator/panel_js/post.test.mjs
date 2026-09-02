// SPDX-License-Identifier: Apache-2.0
// scene/post/（finish.js + tone_map.js）中间缓冲类型契约单测（#1110）：node 内置
// test runner。
//
// 锁的是缓冲**类型档位**而非着色器外观（GLSL 外观由人眼把关，docs/design/12 §5）：
// - finishTarget 默认 UnsignedByteType（光栅场景目标：值域 ≤ 1，且 raster 末档
//   环境不保证 EXT_color_buffer_float，不得无条件上浮点）；PT 链显式传
//   HalfFloatType——降噪输出线性 HDR（辐照可 > 1），8 位定点目标写入即钳 [0,1]，
//   Neutral tone map 只见截断数据、高光层次全失（#1110）。
// - toneTarget 恒 HalfFloatType（本 pass 仅 PT 链使用，浮点扩展已被 pathtrace
//   能力探测保证；兼避免 8 位线性量化在暗部吃掉收尾 pass 的 ±0.3% 颗粒）。
// 两模块静态 import three——与 lights.test.mjs 同款：注册 three_vendor_loader
// resolve 钩子映射 vendor 后动态 import，vendor 缺失整体 skip（登记见
// tests/AGENTS.md）。WebGLRenderTarget 构造是纯 JS，无需 GL 上下文。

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

const finishMod = haveVendor
  ? await import(pathToFileURL(path.join(staticDir, "scene", "post", "finish.js")).href)
  : null;
const toneMapMod = haveVendor
  ? await import(pathToFileURL(path.join(staticDir, "scene", "post", "tone_map.js")).href)
  : null;
const THREE = haveVendor ? await import(pathToFileURL(vendorThreePath).href) : null;

test("finishTarget：默认 UnsignedByteType + MSAA 4×（光栅场景目标档）", { skip: haveVendor ? false : skipReason }, () => {
  const pass = finishMod.createFinishPass();
  const target = pass.ensureTarget(8, 8);
  assert.equal(target.texture.type, THREE.UnsignedByteType, "光栅默认档不得强制浮点（raster 末档环境）");
  assert.equal(target.samples, 4, "MSAA 4× 对齐宿主 antialias 口径");
});

test("finishTarget：PT 链传 HalfFloatType——降噪 HDR 落图不被定点钳 [0,1]（#1110）", { skip: haveVendor ? false : skipReason }, () => {
  const pass = finishMod.createFinishPass();
  const target = pass.ensureTarget(8, 8, THREE.HalfFloatType);
  assert.equal(target.texture.type, THREE.HalfFloatType);
});

test("finishTarget：同尺寸不同类型必须重建（缓存键含 type，防止跨路径复用串档）", { skip: haveVendor ? false : skipReason }, () => {
  const pass = finishMod.createFinishPass();
  const byte = pass.ensureTarget(8, 8);
  const half = pass.ensureTarget(8, 8, THREE.HalfFloatType);
  assert.notEqual(half, byte);
  assert.equal(half.texture.type, THREE.HalfFloatType);
  const back = pass.ensureTarget(8, 8);
  assert.notEqual(back, half);
  assert.equal(back.texture.type, THREE.UnsignedByteType);
});

test("toneTarget：恒 HalfFloatType（tone map 域是 HDR 输入，量化会毁暗部颗粒层次）", { skip: haveVendor ? false : skipReason }, () => {
  const pass = toneMapMod.createToneMapPass();
  assert.equal(pass.ensureTarget(8, 8).texture.type, THREE.HalfFloatType);
});
