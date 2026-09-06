// SPDX-License-Identifier: Apache-2.0
// scene/pathtrace/index.js —— 路径追踪出图引擎（光线追踪 CAPTURE 管线）。
//
// 与光栅出图（scene/index.js renderCapture 直通路径）共用同一场景：实体摆位
// （applyView）、腕部光（SpotLight）、材质（MeshStandard/Physical，路径追踪原生
// 支持的材质族）零差异；差异只在照明与求值——
//
// - 照明：环境光层映射为 IBL 环境贴图 + 矩形面积光主光（pathtrace/lights.js，
//   连续半影软阴影的物理来源）；腕部光 SpotLight 两引擎共用（PT 原生 MIS 采样）。
//   光参数定义由载荷推入（#923：simulator.yaml `lighting:` 节唯一真相源）——rig
//   在首个载荷到来时才建（那时才有 pathtrace 换算参数）。
// - 求值：WebGLPathTracer（three-gpu-pathtracer，WebGL2 计算着色器路径追踪 +
//   three-mesh-bvh 加速）逐帧累积 N 个采样，经降噪（post.js）与 Neutral tone
//   mapping（../post/tone_map.js，#908/#923）后上屏/进畸变 pass。
//
// 性能契约：出图是「重置 → 累积 N 采样 → 一次读出」的单发流程，不是交互渐进
// （renderToCanvas 关闭，显示/降噪由 post.js 显式驱动）；场景每次出图全量
// setScene 重建 BVH（场景仅几千三角形，重建毫秒级，远比采样累积便宜）。
// 采样数经 payload.pt_samples 下发（Python 侧默认值见 config/mount.py）。

import * as THREE from "three";
import { WebGLPathTracer } from "three-gpu-pathtracer";
import { createDistortionPass, isZeroDistortion } from "../distortion.js";
import { createFinishPass, FINISH_DEFAULTS } from "../post/finish.js";
import { createToneMapPass } from "../post/tone_map.js";
import { applyPTLighting, createPTLightRig } from "./lights.js";
import { createDenoiseQuad } from "./post.js";

// 路径追踪参数（唯一数据源）：反弹次数按本场景（漫反射为主 + 漆面/清漆微反射）
// 定 4——继续增加对本场景观感贡献不可见；filterGlossyFactor 软化锐利高光反射
// 加速收敛；stableNoise 锁定噪点种子序列——同世界状态重复出图结果一致
const PT_BOUNCES = 4;
const PT_FILTER_GLOSSY = 0.5;
// 材质贴图图集尺寸（路径追踪把场景全部贴图重打包进单张图集）：任务卡照片 +
// 程序纹理的容纳上限
const PT_TEXTURE_SIZE = 2048;

/**
 * 创建路径追踪出图引擎（出图页懒建：首个 engine=pathtrace 载荷到来时）。
 *
 * @param {ReturnType<import("../index.js").createScene>} sceneCtx 场景上下文
 * @returns {{ render(payload): Promise<void> }} render 把出图画到画布（调用方
 *   负责 toBlob 读出）
 */
export function createPathTraceEngine(sceneCtx) {
  const { renderer, scene, baseGroup, camera } = sceneCtx;

  const pt = new WebGLPathTracer(renderer);
  // 单发出图配置：关闭交互渐进特性（光栅垫底/动态低清/淡入），直累积直读
  pt.renderDelay = 0;
  pt.minSamples = 1;
  pt.fadeDuration = 0;
  pt.rasterizeScene = false;
  pt.dynamicLowRes = false;
  pt.renderToCanvas = false;
  pt.stableNoise = true;
  pt.bounces = PT_BOUNCES;
  pt.filterGlossyFactor = PT_FILTER_GLOSSY;
  pt.tiles.set(1, 1); // 非交互出图无需分块调度，单块一次画全幅
  pt.textureSize.set(PT_TEXTURE_SIZE, PT_TEXTURE_SIZE);

  // PT 光配装：面积光 + IBL 环境。rig 首帧才建（PT 换算参数在载荷里，#923）；
  // 一次性把场景切到 PT 照明——光栅主光隐藏（getLights 只收集 visible 灯，
  // 两引擎同页共存不重复计光）、环境贴图常驻（本页只服务本引擎；光栅 ambient
  // 对 PT 无物理意义，由环境贴图接替）
  let rig = null;

  const denoise = createDenoiseQuad();
  // tone map / 收尾 / 畸变 pass（与光栅路径同模块同形态）：构造零 GPU 开销
  // （目标懒建）
  const toneMapPass = createToneMapPass();
  const finishPass = createFinishPass();
  const distortionPass = createDistortionPass();
  let warmedUp = false;

  // 触发一次编译并等异步编译完成（着色器编译闸：isCompiling 期间 renderSample
  // 的 update 被跳过，不累积样本）；编译完成的程序在 three 程序缓存里常驻，
  // 同变体再次编译零开销
  async function triggerAndWaitCompile() {
    pt.renderSample();
    while (pt.isCompiling) {
      await new Promise((resolve) => setTimeout(resolve, 16));
    }
  }

  /**
   * 路径追踪出一帧画到画布。调用顺序约定与光栅路径一致——须在 applyView /
   * 材质切换 / 任务卡贴图刷新之后调用（本函数末端 setScene 全量重建，把当前
   * 场景状态烘焙进 BVH 与贴图图集）。
   *
   * 出图链（#923）：PT 累积 → 降噪 → Neutral tone map（HDR 线性 → 显示域，
   * #908）→ 镜头收尾（暗角+颗粒）→（非零畸变时）GLSL warp 上屏。
   */
  async function render(payload) {
    if (!rig) {
      rig = createPTLightRig(baseGroup, payload.lighting.pathtrace);
      sceneCtx.lights.sun.visible = false;
      sceneCtx.lights.ambient.visible = false;
      rig.key.visible = true;
      scene.environment = rig.env;
    }
    if (payload.lighting) {
      applyPTLighting(rig, payload.lighting);
      scene.environmentIntensity = rig.envIntensity;
    }

    renderer.setSize(payload.width, payload.height, false);
    pt.setScene(scene, camera);
    await triggerAndWaitCompile();
    if (!warmedUp) {
      warmedUp = true;
      // 预热腕部光另一可见性变体：可见灯数量变化改变着色器 define → 触发重编译
      // （实测 ~10s/变体）。首帧把开/关两个变体都编译进程序缓存，DO_00 协议
      // 运行时切换零停顿（不预热则首次 LIGHT_ON/OFF 后的出图超 10s 超时阈值）
      const wrist = sceneCtx.lights.wrist;
      if (wrist) {
        wrist.light.visible = !wrist.light.visible;
        pt.setScene(scene, camera);
        await triggerAndWaitCompile();
        wrist.light.visible = !wrist.light.visible;
        pt.setScene(scene, camera);
        await triggerAndWaitCompile();
      }
    }
    const samples = payload.pt_samples ?? 16;
    for (let i = 0; i < samples; i++) {
      pt.renderSample();
    }

    // 统一出图链（与光栅同构 + tone map）：PT 累积 → 降噪 → tone map（线性 HDR
    // → 显示域，#908/#923——只在 PT 分支应用，光栅不重复）→ 镜头收尾（暗角+
    // 颗粒，线性域）→（非零畸变时）GLSL warp 上屏。收尾/畸变两 pass 与光栅路径
    // 共用同一模块（finishTarget 作线性中间缓冲，distortionPass.ensureTarget
    // 作 warp 输入缓冲）。finishTarget 必须 HalfFloat：降噪输出是线性 HDR（辐照
    // 可 > 1），默认 8 位目标写入即钳 [0,1]、tone map 只见截断数据（#1110；
    // pathtrace 能力探测已保证 EXT_color_buffer_float）
    const finishTarget = finishPass.ensureTarget(payload.width, payload.height, THREE.HalfFloatType);
    denoise.render(renderer, pt.target.texture, finishTarget);
    const toneTarget = toneMapPass.ensureTarget(payload.width, payload.height);
    toneMapPass.render(renderer, finishTarget.texture, toneTarget, payload.exposure ?? 1.0);
    if (!isZeroDistortion(payload.distortion)) {
      finishPass.render(renderer, toneTarget.texture, distortionPass.ensureTarget(payload.width, payload.height), payload.width, payload.height, payload.grain ?? FINISH_DEFAULTS.grain);
      distortionPass.warpToCanvas(renderer, payload);
    } else {
      finishPass.render(renderer, toneTarget.texture, null, payload.width, payload.height, payload.grain ?? FINISH_DEFAULTS.grain);
    }
  }

  return { render };
}
