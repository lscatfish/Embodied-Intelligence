// SPDX-License-Identifier: Apache-2.0
// scene/post/tone_map.js —— Neutral tone mapping（#908/#923：HDR 出图进入
// sRGB OETF/8 位目标前的显示变换；#1414 增通光量曝光增益）。
//
// 路径追踪累积与光栅场景（近距腕部光直射）都在线性 HDR 域产生 > 1 的辐照
// （强光橙/黄顶面经腕部光 + 主光叠加远超 1.0），直接 sRGB OETF 会硬裁白——
// 高光失去层次、通道按反射率不对称削顶（橙 R 先满漂黄，#1348），真机相机有
// tone mapping 曲线。本模块实现 three.js NeutralToneMapping 同数学（r170 源码
// 逐行对照，MIT 许可）：亮部压缩 + 高光去饱和，肤色/彩色物体高光不偏色。
//
// 插入点（#923 定案，#1348 扩展到光栅）：路径追踪链「PT 累积 → 降噪 →
// **tone map** → 镜头收尾（暗角+颗粒）→（畸变 warp）→ 画布」（pathtrace/
// index.js render() 调用）；光栅链「场景 → HDR 中间目标 → **tone map** →
// 镜头收尾 →（畸变 warp）→ 画布」（scene/index.js renderCapture 光栅分支
// 调用）——两条链都只应用一次，不得在多个 shader pass 复制公式。面板页直渲
// 画布由 renderer.toneMapping=Neutral 在材质内完成（three 仅对上屏渲染应用），
// finish.js 已 toneMapped=false 防二次应用。
//
// 曝光（#1414 通光量）：线性域增益 multiplier，乘在 Neutral 曲线**之前**（两链
// 同一 uniform 语义，pathtrace/post.js 只是降噪 quad 非注入点）；exposure=1.0
// 恒等（与现状逐位一致——回归红线）。
//
// 双实现纪律：neutralToneMap 纯函数住零依赖模块 tone_map_math.js（node --test
// 固定向量锁定，供 PR-B/C 的 OptiX/CUDA 镜像同一公式对拍）与本文件 GLSL pass
// 同公式；改公式必须两处同改 + 更新固定向量测试。
//
// 纯 GLSL/three，无 DOM 依赖（node 可测纯函数；着色器外观由人眼把关）。

import * as THREE from "three";
import { neutralToneMap } from "./tone_map_math.js";

export { neutralToneMap };

const VERT = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = vec4(position.xy, 0.0, 1.0);
  }
`;

// three.js r170 NeutralToneMapping（tonemapping_pars_fragment.glsl.js）逐行对照；
// 曝光增益（#1414）经 uniform exposure 乘在 Neutral 曲线前（1.0 = 恒等直通）
const FRAG = /* glsl */ `
  uniform sampler2D tDiffuse;
  uniform float exposure;
  varying vec2 vUv;

  vec3 neutralToneMapping(vec3 color) {
    const float StartCompression = 0.8 - 0.04;
    const float Desaturation = 0.15;
    float x = min(color.r, min(color.g, color.b));
    float offset = x < 0.08 ? x - 6.25 * x * x : 0.04;
    color -= offset;
    float peak = max(color.r, max(color.g, color.b));
    if (peak < StartCompression) return color;
    float d = 1.0 - StartCompression;
    float newPeak = 1.0 - d * d / (peak + d - StartCompression);
    color *= newPeak / peak;
    float g = 1.0 - 1.0 / (Desaturation * (peak - newPeak) + 1.0);
    return mix(color, vec3(newPeak), g);
  }

  void main() {
    vec4 color = texture2D(tDiffuse, vUv);
    color.rgb = neutralToneMapping(color.rgb * exposure);
    gl_FragColor = color;
  }
`;

/**
 * 创建 tone mapping pass（线性 HDR 纹理 → tone mapped 线性纹理；不做色彩空间
 * 转换——OETF 由后续上屏 pass 的 colorspace_fragment 承担）。
 *
 * @param {number} [exposure=1] 线性域曝光增益（#1414；uniform 初值，逐帧由
 *   render(..., exposure) 覆盖——两链以 payload.exposure 为权威）
 * @returns {{ ensureTarget(w: number, h: number): THREE.WebGLRenderTarget,
 *   render(renderer, srcTexture, target, exposure?): void }}
 */
export function createToneMapPass(exposure = 1.0) {
  let target = null;
  const quadScene = new THREE.Scene();
  const quadCamera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
  const material = new THREE.ShaderMaterial({
    vertexShader: VERT,
    fragmentShader: FRAG,
    uniforms: { tDiffuse: { value: null }, exposure: { value: exposure } },
    depthTest: false,
    depthWrite: false,
  });
  quadScene.add(new THREE.Mesh(new THREE.PlaneGeometry(2, 2), material));

  /** 懒建/复用线性中间目标（全屏 pass 输入，无 MSAA）。HalfFloatType：输入域
   *  是 HDR（> 1）经 tone map 压回的线性显示值，8 位定点量化会在暗部产生色带
   *  且吃掉后续收尾 pass 的 ±0.3% 颗粒（#1110 同链裁决；本 pass 仅 PT 出图链
   *  使用，EXT_color_buffer_float 已被 pathtrace 能力探测保证）。 */
  function ensureTarget(w, h) {
    if (!target || target.width !== w || target.height !== h) {
      if (target) target.dispose();
      target = new THREE.WebGLRenderTarget(w, h, { type: THREE.HalfFloatType });
    }
    return target;
  }

  /** tone map：srcTexture → target（线性域进出）；exposure 缺省用构造期初值 */
  function render(renderer, srcTexture, target_, exposure_ = exposure) {
    material.uniforms.tDiffuse.value = srcTexture;
    material.uniforms.exposure.value = exposure_;
    renderer.setRenderTarget(target_);
    renderer.render(quadScene, quadCamera);
    renderer.setRenderTarget(null);
  }

  return { ensureTarget, render };
}
