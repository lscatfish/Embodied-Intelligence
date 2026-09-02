// SPDX-License-Identifier: Apache-2.0
// 出图页脚本（issue #752）：由常驻 headless Edge（playwright channel="msedge"）
// 加载，无 UI。暴露两个全局钩子供 WebGLRenderer 经 CDP 调用：
//
// - window.__ready：场景建完置 true（HeadlessBrowser.start 等待它，确认出图页就绪）；
// - window.__capture({payload, texture_updates})：接收 CapturePayload（view + 相机
//   内参 + view_matrix + card_texture_refs）与任务卡纹理增量（#960：base64 RGB8，
//   fingerprint 未变的槽为空数组）——同一调用内先 applyCardTextureUpdates 把
//   增量写入页面持久纹理缓存并全量校验 refs（缓存缺失/指纹不匹配 → throw，不
//   沿用旧卡面渲染），再 renderCapture 离屏渲染一帧，返回 base64 JPEG 字符串
//   （Python 侧解码为 bytes）。任务卡内容只来自快照纹理链，出图页零网络请求。
//
// 投影/视图矩阵全部由 payload 提供（JS 不含内参推导，issue #752）；近/远裁剪面
// 取 scene/camera_math.js 常量。
//
// 渲染能力探测（#925 / ADR 0025）：window.__renderCapabilities 描述**环境能力**
// （WebGL2 上下文 / 路径追踪所需浮点扩展 / GPU renderer 字符串 / 失败原因），供
// 启动期能力探测读取（Python 侧 render/webgl/available.py，经 HeadlessBrowser
// evaluate）。能力只描述环境；实际 shader 初始化异常仍是后端故障（prepare/render
// 原样抛错）。路径追踪物理排除软件渲染：SwiftShader 等软件 renderer 标记
// pathtrace 不可用（软渲染一帧分钟级，属物理不可用而非可降级能力）——SwiftShader
// 只进 raster。

import * as THREE from "three";
import { applyCardTextureUpdates } from "./scene/card_texture.js";
import { applySurfaceTextureUpdates } from "./scene/surface_texture.js";
import { createScene, renderCapture } from "./scene/index.js";

window.__renderCapabilities = (() => {
  try {
    const canvas = document.createElement("canvas");
    const gl = canvas.getContext("webgl2");
    if (!gl) {
      return { webgl2: false, pathtrace: false, renderer: null, reason: "WebGL2 上下文不可用" };
    }
    const debugInfo = gl.getExtension("WEBGL_debug_renderer_info");
    const renderer = debugInfo
      ? String(gl.getParameter(debugInfo.UNMASKED_RENDERER_WEBGL))
      : String(gl.getParameter(gl.RENDERER));
    // 路径追踪库（three-gpu-pathtracer）所需：浮点渲染目标 + 浮点纹理线性过滤
    const floatTarget = gl.getExtension("EXT_color_buffer_float") !== null;
    const floatLinear = gl.getExtension("OES_texture_float_linear") !== null;
    const software = /SwiftShader|Software|Basic Render/i.test(renderer);
    let reason = null;
    if (!floatTarget) reason = "缺少 EXT_color_buffer_float（路径追踪浮点渲染目标）";
    else if (!floatLinear) reason = "缺少 OES_texture_float_linear（浮点纹理线性过滤）";
    else if (software) reason = `软件渲染器不支持路径追踪性能（${renderer}）`;
    return { webgl2: true, pathtrace: reason === null, renderer, reason };
  } catch (error) {
    return { webgl2: false, pathtrace: false, renderer: null, reason: String(error) };
  }
})();

// 初始占位尺寸（renderCapture 会按 payload.width/height 调 renderer.setSize）
const scene = createScene(document.getElementById("capture-container"), {
  width: 768,
  height: 512,
  interactive: false, // 出图页：无 OrbitControls，相机由 renderCapture 直设
});

// 调试钩子：排障时经 CDP evaluate 直达场景内部（生产链路不消费）
window.__scene = scene;
window.__ready = true;

window.__capture = async ({ payload, texture_updates }) => {
  // #960：纹理增量先入页面持久缓存 + 全量校验 refs（失败即 throw，不渲染旧
  // 卡面）；首帧实体未建（entities 为 null）时只更新缓存，renderCapture 在
  // applyView 建实体后经 applyCachedCardTextures 补挂
  applyCardTextureUpdates(
    scene.entities?.cardMeshes ?? null,
    (texture_updates ?? []).filter((update) => update.rgb_b64 !== undefined),
    payload.card_texture_refs,
    THREE
  );
  applySurfaceTextureUpdates(
    (texture_updates ?? []).filter((update) => update.bytes_b64 !== undefined),
    payload.surface_texture_refs,
    THREE
  );
  const blob = await renderCapture(scene, payload);
  return blobToBase64(blob);
};

function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1]);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}
