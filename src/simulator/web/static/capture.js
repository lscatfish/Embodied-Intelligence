// SPDX-License-Identifier: Apache-2.0
// 出图页脚本（issue #752）：由常驻 headless Edge（playwright channel="msedge"）
// 加载，无 UI。暴露两个全局钩子供 WebGLRenderer 经 CDP 调用：
//
// - window.__ready：场景建完置 true（HeadlessBrowser.start 等待它，确认出图页就绪）；
// - window.__capture(payload)：接收 CapturePayload（view + 相机内参 + view_matrix），
//   renderCapture 离屏渲染一帧，返回 base64 JPEG 字符串（Python 侧解码为 bytes）。
//
// 投影/视图矩阵全部由 payload 提供（JS 不含内参推导，issue #752）；近/远裁剪面
// 取 scene/camera_math.js 常量。

import { createScene, renderCapture } from "./scene/index.js";

// 初始占位尺寸（renderCapture 会按 payload.width/height 调 renderer.setSize）
const scene = createScene(document.getElementById("capture-container"), {
  width: 768,
  height: 512,
  interactive: false, // 出图页：无 OrbitControls，相机由 renderCapture 直设
});

// 调试钩子：排障时经 CDP evaluate 直达场景内部（生产链路不消费）
window.__scene = scene;
window.__ready = true;

window.__capture = async (payload) => {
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
