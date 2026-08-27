// SPDX-License-Identifier: Apache-2.0
// node ESM resolve 钩子（panel_js/lights.test.mjs 专用）：把 scene/lights.js 的裸
// 导入 "three" 映射到 vendor 相对路径——浏览器侧同一映射由 index.html importmap
// 完成，node 无 importmap 机制，需本钩子才能 import lights.js。vendor 为 gitignore
// 文件，缺失时 lights.test.mjs 整体 skip（该测试文件自带守卫，本钩子不判存在性）。

import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const vendorThree = pathToFileURL(
  path.resolve(
    path.dirname(fileURLToPath(import.meta.url)),
    "../../../src/simulator/web/static/vendor/three.module.min.js",
  ),
).href;

export async function resolve(specifier, context, nextResolve) {
  if (specifier === "three") {
    return { url: vendorThree, shortCircuit: true };
  }
  return nextResolve(specifier, context);
}
