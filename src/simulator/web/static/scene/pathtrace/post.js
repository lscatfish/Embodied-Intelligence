// SPDX-License-Identifier: Apache-2.0
// scene/pathtrace/post.js —— 路径追踪出图的全屏后处理 pass（降噪）。
//
// 路径追踪累积结果住在线性 HDR 浮点目标（WebGLPathTracer.target.texture）里，
// 上屏前经 glslSmartDeNoise 智能降噪（three-gpu-pathtracer 的 DenoiseMaterial，
// 边缘保持双边滤波）抑制蒙特卡洛噪点。DenoiseMaterial 自带 three 标准输出变换
// （tonemapping_fragment/colorspace_fragment）：渲染到画布时输出 sRGB 终图，
// 渲染到离屏目标保持线性——畸变路径（scene/distortion.js）正是利用这一点，
// 先落离屏目标再做镜头 warp 上屏。
//
// 色彩空间裁决（docs/design/12 §5 线性直出）：PT 链的 tone map 只走显式 pass
// （post/tone_map.js）——renderer 级 toneMapping（#1348 起 = Neutral，供面板
// 直渲）对渲到离屏目标的材质不生效，本 pass 恒落离屏目标，不被二次压缩；
// 本模块不引入任何曝光/白平衡后处理。

import { FullScreenQuad } from "three/examples/jsm/postprocessing/Pass.js";
import { DenoiseMaterial } from "three-gpu-pathtracer";

// 降噪参数（glslSmartDeNoise）：sigma 空间核半径、kSigma 核截断、threshold 边缘
// 保持阈值——threshold 越小保边越强（方块边缘/任务卡文字不糊）；当前取值对
// 32~64 采样的残余噪点量级调定
const DENOISE = { sigma: 2.0, kSigma: 1.0, threshold: 0.08 };

/** 智能降噪 quad：render(map, target) 输出降噪纹理（target=null 直出画布）。 */
export function createDenoiseQuad() {
  const material = new DenoiseMaterial();
  // DenoiseMaterial 无参数访问器，直接写 uniforms（构造传参会落成普通属性不生效）
  material.uniforms.sigma.value = DENOISE.sigma;
  material.uniforms.kSigma.value = DENOISE.kSigma;
  material.uniforms.threshold.value = DENOISE.threshold;
  const quad = new FullScreenQuad(material);
  return {
    /** @param {THREE.WebGLRenderer} renderer @param {THREE.Texture} map @param {THREE.WebGLRenderTarget | null} target */
    render(renderer, map, target) {
      material.uniforms.map.value = map;
      renderer.setRenderTarget(target);
      quad.render(renderer);
      renderer.setRenderTarget(null);
    },
  };
}
