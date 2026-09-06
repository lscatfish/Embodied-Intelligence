// SPDX-License-Identifier: Apache-2.0
// scene/post/finish.js —— 镜头收尾 pass（暗角 + 固定颗粒噪声）。
//
// 真实相机出图的两个恒有特征（反伽马参照图可见）：镜头暗角（画面四角辐照度
// 余弦衰减，cos⁴ 定律的近似）与传感器颗粒噪声。本 pass 把两者合进一次全屏
// 着色，是光栅与路径追踪两引擎**共用的最后第二道工序**（最后工序 = 畸变 warp，
// 非零畸变时）：
//
//   场景/PT → (降噪) → finish（暗角 × 颗粒，线性域）→（畸变 warp）→ 画布
//
// 物理口径：暗角是镜头光学效应（辐照度乘性衰减，作用于线性辐照）；颗粒是传感器
// 固定模式噪声（逐像素坐标哈希——不随帧变化，与真机固定模式噪声同形态，也保证
// 同世界状态重复出图结果确定）。两效果都在**线性域**应用（目标非 null 时 three
// 不做输出变换；上屏时经 colorspace_fragment 转 sRGB）。
//
// 强度纪律（验收口径 docs/design/12 §1）：默认场景保持「好识别」——暗角/颗粒
// 克制（角部衰减 ~12%、颗粒 ±1.2% 线性 ≈ 真机传感器 σ_luma 1.0 DN 同量级，
// #1419 实测定参），六色检测色域不受影响的量级（#1420 检出回归 + webgl 语义
// 测试锁定）。本模块承接 #743「线性直出」裁决在拟真目标下的演进：
// 不做曝光/白平衡/风格化调色，只补相机恒有物理特征。
//
// 纯 GLSL/three，无 DOM 依赖（node 不可测的部分只有着色器外观，由人眼把关）。

import * as THREE from "three";

const VERT = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = vec4(position.xy, 0.0, 1.0);
  }
`;

const FRAG = /* glsl */ `
  uniform sampler2D tDiffuse;
  uniform vec2 resolution;
  uniform float vignette; // 角部最大衰减（0.12 ≈ 四角压暗 12%）
  uniform float grain; // 颗粒幅度（线性域 ±）
  varying vec2 vUv;

  // 逐像素确定性哈希（固定模式噪声：同坐标同值，帧间不闪）
  float hash(vec2 p) {
    return fract(sin(dot(p, vec2(12.9898, 78.233))) * 43758.5453);
  }

  void main() {
    vec4 color = texture2D(tDiffuse, vUv);
    // 暗角：近似 cos⁴ 定律——归一化角距 r（中心 0 → 角 1），1 - vignette·r² 平滑衰减
    vec2 centered = (vUv - 0.5) * 2.0;
    float r2 = dot(centered, centered) * 0.5; // 角部 = 1
    color.rgb *= 1.0 - vignette * r2;
    // 颗粒：亮度加性噪声（色度不动——传感器亮度噪声为主，色彩颗粒观感脏）
    color.rgb += (hash(gl_FragCoord.xy) - 0.5) * 2.0 * grain;
    gl_FragColor = color;
    #include <tonemapping_fragment>
    #include <colorspace_fragment>
  }
`;

// 强度参数（唯一调参点）：角部衰减与颗粒幅度。颗粒默认 0.012 对齐真机实测
// （#1419：白纸平场 σ_luma≈1.0 DN @ luma≈205 DN 换算，实测记录
// docs/research/2026-09-06-真机传感器噪声实测.md；原 0.003 为拍脑袋值），
// 面板可调 0.0~0.05 经 payload 逐帧下发（0 = 关闭颗粒像素级直通）
export const FINISH_DEFAULTS = { vignette: 0.12, grain: 0.012 };

/**
 * 创建镜头收尾 pass。
 *
 * @param {{vignette?: number, grain?: number}} [opts] uniform 初值；grain 逐帧
 *   由 render(..., grain) 覆盖（两条链以 payload.grain 为权威，#1419）
 * @returns {{
 *   ensureTarget(w: number, h: number, type?: number): THREE.WebGLRenderTarget,  // 线性中间目标（type 默认 UnsignedByteType，PT 链传 HalfFloatType，#1110）
 *   render(renderer, srcTexture, target, w, h, grain?): void,  // srcTexture 经暗角+颗粒到 target（null = 画布）
 * }}
 */
export function createFinishPass({ vignette = FINISH_DEFAULTS.vignette, grain = FINISH_DEFAULTS.grain } = {}) {
  let target = null;
  const quadScene = new THREE.Scene();
  const quadCamera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
  const material = new THREE.ShaderMaterial({
    vertexShader: VERT,
    fragmentShader: FRAG,
    uniforms: {
      tDiffuse: { value: null },
      resolution: { value: new THREE.Vector2(1, 1) },
      vignette: { value: vignette },
      grain: { value: grain },
    },
    depthTest: false,
    depthWrite: false,
    // #1348：renderer.toneMapping=Neutral（面板直渲高光不削顶）后，本 pass 上屏时
    // three 会按 TONE_MAPPING 定义再压一次——两引擎的 tone map 都已在显式 pass
    // （post/tone_map.js）做过，这里关掉材质级 tone mapping 防二次应用
    toneMapped: false,
  });
  quadScene.add(new THREE.Mesh(new THREE.PlaneGeometry(2, 2), material));

  /** 懒建/复用线性中间目标（MSAA 4×——零畸变光栅路径下它同时是场景渲染目标，
   *  对齐宿主 antialias 口径；全屏 pass 落图时多重采样无害）。
   *  type 两档：UnsignedByteType（值域 ≤ 1 的显示级缓冲）与 HalfFloatType——
   *  线性 HDR（辐照可 > 1）写进定点目标即被钳到 [0,1]，tone map 只见截断数据
   *  （#1110 PT 链、#1348 光栅链同此口径：两引擎场景目标都传 HalfFloatType）。 */
  function ensureTarget(w, h, type = THREE.UnsignedByteType) {
    if (!target || target.width !== w || target.height !== h || target.texture.type !== type) {
      if (target) target.dispose();
      target = new THREE.WebGLRenderTarget(w, h, { samples: 4, type });
    }
    return target;
  }

  /**
   * 暗角 + 颗粒：srcTexture → target（null = 画布，输出色彩变换由 three 按目标
   * 自动取舍：上屏 sRGB、离屏保持线性）。grain 缺省用构造期初值（#1419：逐帧
   * 以 payload.grain 为权威传入）。
   */
  function render(renderer, srcTexture, dst, w, h, grain_ = grain) {
    material.uniforms.tDiffuse.value = srcTexture;
    material.uniforms.resolution.value.set(w, h);
    material.uniforms.grain.value = grain_;
    renderer.setRenderTarget(dst);
    renderer.render(quadScene, quadCamera);
    renderer.setRenderTarget(null);
  }

  return { ensureTarget, render };
}
