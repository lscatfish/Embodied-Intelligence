// SPDX-License-Identifier: Apache-2.0
// node ESM resolve 钩子（panel_js/scene_apply_view.test.mjs 专用）：把 scene/index.js
// 的裸导入 "three" 与 "three/addons/controls/OrbitControls.js" 映射到 vendor 相对
// 路径——浏览器侧同一映射由 index.html importmap 完成，node 无 importmap 机制，需
// 本钩子（比 three_vendor_loader.mjs 多映射 OrbitControls 路径，scene/index.js
// 顶层 import 它）。vendor 已入库（git 跟踪），缺失时测试文件整体 skip。

import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const staticDir = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../../../src/simulator/web/static",
);
const vendorThree = pathToFileURL(path.resolve(staticDir, "vendor/three.module.min.js")).href;
const vendorOrbit = pathToFileURL(path.resolve(staticDir, "vendor/OrbitControls.js")).href;

export async function resolve(specifier, context, nextResolve) {
  if (specifier === "three") {
    return { url: vendorThree, shortCircuit: true };
  }
  if (specifier === "three/addons/controls/OrbitControls.js") {
    return { url: vendorOrbit, shortCircuit: true };
  }
  return nextResolve(specifier, context);
}
