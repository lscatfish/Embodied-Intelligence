// scene/distortion.js —— 镜头畸变 GLSL 后处理（issue #795）。
//
// 真机 VM 出图 = 镜头原始出图（带畸变，若镜头有），视觉后端检测前去畸变
// （camera/model.py）。仿真要复现「带畸变出图」供去畸变链路验证：渲染管线多走
// 一步——先把场景正常渲染成无畸变离屏图（WebGLRenderTarget），再用全屏 shader
// 按 OpenCV 五系数模型（k1/k2/k3 径向 + p1/p2 切向）逐像素扭曲采样输出。
//
// 数学模型与 render/camera.py project_camera 同源（同一公式，不另造模型）：
// 正向（project_camera）：理想归一化 (xn,yn) → 畸变 (xd,yd) = xn·radial + 切向项。
// 后处理是屏幕空间 warp，需要**反向**映射：输出像素对应畸变坐标 (xd,yd)，求源图
// 采样位置（理想坐标）——无解析逆，用 OpenCV 同款不动点迭代（5 次收敛到亚像素）：
//   p ← (q − tangential(p)) / radial(p)，初值 p = q。
// 零畸变（全 0 系数）时 renderCapture 走直通路径，不进本模块（零开销）。
//
// 色彩空间：渲染进 RenderTarget 时 three 不做输出色彩变换（目标纹理保持工作空间），
// 全屏 pass 写回画布前经 colorspace_fragment 补一次输出变换——最终出图与直通路径
// 色彩一致（线性直出裁决 #743 不受影响）。

import * as THREE from "three";

const VERT = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = vec4(position.xy, 0.0, 1.0);
  }
`;

// 反向迭代 warp：vUv 原点在左下（GL 约定），图像 v 轴向下——像素坐标换算时翻转 y。
// 采样出界由 ClampToEdgeWrapping 拉边（畸变把边缘内容外推后，边角取边缘像素）。
const FRAG = /* glsl */ `
  uniform sampler2D tDiffuse;
  uniform float k1, k2, p1, p2, k3;
  uniform float fx, fy, cx, cy;
  uniform vec2 resolution;
  varying vec2 vUv;

  void main() {
    // 输出像素 → 畸变归一化坐标 q（图像 v 轴向下，vUv.y 翻转）
    vec2 pixel = vec2(vUv.x * resolution.x, (1.0 - vUv.y) * resolution.y);
    vec2 q = vec2((pixel.x - cx) / fx, (pixel.y - cy) / fy);
    // 不动点迭代求理想（无畸变）归一化坐标 p：distort(p) = q
    vec2 p = q;
    for (int i = 0; i < 5; i++) {
      float r2 = dot(p, p);
      float radial = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2;
      vec2 tangential = vec2(
        2.0 * p1 * p.x * p.y + p2 * (r2 + 2.0 * p.x * p.x),
        p1 * (r2 + 2.0 * p.y * p.y) + 2.0 * p2 * p.x * p.y
      );
      p = (q - tangential) / radial;
    }
    // 理想坐标 → 源图采样 uv（同样翻转 y）
    vec2 src = vec2((fx * p.x + cx) / resolution.x, 1.0 - (fy * p.y + cy) / resolution.y);
    gl_FragColor = texture2D(tDiffuse, src);
    #include <colorspace_fragment>
  }
`;

/**
 * 畸变后处理 pass（按出图分辨率懒建/复用离屏目标与全屏几何）。
 *
 * 用法：renderCapture 在畸变非零时调用 renderDistorted 替代直接
 * renderer.render——内部先把场景渲染进离屏目标（MSAA 4× 对齐宿主 antialias），
 * 再全屏 warp 到画布。实例按 (renderer) 持有一份即可，尺寸变化自动重建目标。
 */
export function createDistortionPass() {
  let target = null; // THREE.WebGLRenderTarget（懒建，尺寸变化重建）
  const quadScene = new THREE.Scene();
  const quadCamera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
  const material = new THREE.ShaderMaterial({
    vertexShader: VERT,
    fragmentShader: FRAG,
    uniforms: {
      tDiffuse: { value: null },
      k1: { value: 0 },
      k2: { value: 0 },
      p1: { value: 0 },
      p2: { value: 0 },
      k3: { value: 0 },
      fx: { value: 0 },
      fy: { value: 0 },
      cx: { value: 0 },
      cy: { value: 0 },
      resolution: { value: new THREE.Vector2(1, 1) },
    },
    depthTest: false,
    depthWrite: false,
  });
  quadScene.add(new THREE.Mesh(new THREE.PlaneGeometry(2, 2), material));

  /**
   * 场景 → 畸变出图（渲染进当前画布）。
   *
   * @param {THREE.WebGLRenderer} renderer
   * @param {THREE.Scene} scene
   * @param {THREE.Camera} camera 已设好投影/视图矩阵的出图相机
   * @param {object} payload CapturePayload（distortion 五系数 + 内参 + 分辨率）
   */
  function renderDistorted(renderer, scene, camera, payload) {
    const [k1, k2, p1, p2, k3] = payload.distortion;
    const w = payload.width;
    const h = payload.height;
    if (!target || target.width !== w || target.height !== h) {
      if (target) target.dispose();
      // samples=4：WebGL2 离屏 MSAA，对齐宿主 antialias:true（#752 PR-4 裁决的
      // 抗锯齿口径在畸变路径不降级）
      target = new THREE.WebGLRenderTarget(w, h, { samples: 4 });
    }
    renderer.setRenderTarget(target);
    renderer.render(scene, camera);
    renderer.setRenderTarget(null);

    const u = material.uniforms;
    u.tDiffuse.value = target.texture;
    u.k1.value = k1;
    u.k2.value = k2;
    u.p1.value = p1;
    u.p2.value = p2;
    u.k3.value = k3;
    u.fx.value = payload.fx;
    u.fy.value = payload.fy;
    u.cx.value = payload.cx;
    u.cy.value = payload.cy;
    u.resolution.value.set(w, h);
    renderer.render(quadScene, quadCamera);
  }

  return { renderDistorted };
}

/** 畸变五系数是否全零（全零 = 无畸变，renderCapture 走直通路径不进后处理）。 */
export function isZeroDistortion(coeffs) {
  if (!coeffs) return true;
  return coeffs.every((c) => c === 0);
}
