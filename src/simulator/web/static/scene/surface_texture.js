// SPDX-License-Identifier: Apache-2.0
// scene/surface_texture.js —— Python 规范程序纹理的 WebGL 消费端（#956）。

const surfaceTextureCache = new Map();

export function applySurfaceTextureUpdates(updates, refs, THREE) {
  for (const update of updates ?? []) cacheSurfaceTexture(update, THREE);
  for (const ref of refs ?? []) {
    const cached = surfaceTextureCache.get(ref.id);
    if (!cached) throw new Error(`表面纹理缓存缺失: ${ref.id}`);
    if (cached.fingerprint !== ref.fingerprint) throw new Error(`表面纹理指纹不匹配: ${ref.id}`);
  }
}

export function surfaceTexture(id) {
  return surfaceTextureCache.get(id)?.texture ?? null;
}

function cacheSurfaceTexture(update, THREE) {
  const previous = surfaceTextureCache.get(update.id);
  if (previous?.fingerprint === update.fingerprint) return;
  const raw = base64ToBytes(update.bytes_b64);
  const expected = update.width * update.height * update.channels;
  if (raw.length !== expected) throw new Error(`表面纹理像素长度不匹配: ${update.id}`);
  let data;
  let format;
  if (update.encoding === "R8" || update.encoding === "RGB8") {
    // R8/RGB8（逐行紧密、图像首行在数组头）→ RGBA 展开。R8 单通道值复制进 RGB
    // 三通道 (v,v,v,255)——与 OptiX create_texture_resource 同构，且 three 光栅
    // （roughnessmap_fragment）与 pathtracer（get_surface_record）的 roughnessMap
    // 都采样 **G 通道**，RedFormat 的 swizzle (R,0,0,1) 会让 .g 恒 0、粗糙度归零
    // 成镜面（#1112）。
    // RGBA 展开走 Uint32 视图一次写 4 字节（小端 0xAABBGGRR）——首帧全量纹理
    // ~630 万像素（#956 paper 2048² + steel 1024²×2），逐字节循环是 #989 首帧
    // prepare 超时的主因之一（行序预翻转对齐 TextureLoader 语义不变）。
    // DataTexture 消费同一 buffer 的 Uint8Array 视图：直接传 Uint32Array 会被
    // three/WebGL 按元素语义处理而非原始字节（台面曾因此全黑，#990 回归教训）。
    const channels = update.encoding === "R8" ? 1 : 3;
    const height = update.height;
    const width = update.width;
    const buffer = new ArrayBuffer(width * height * 4);
    const words = new Uint32Array(buffer);
    for (let y = 0; y < height; y++) {
      const srcRow = (height - 1 - y) * width;
      const dstRow = y * width;
      for (let x = 0; x < width; x++) {
        const src = (srcRow + x) * channels;
        const red = raw[src];
        const green = channels === 1 ? red : raw[src + 1];
        const blue = channels === 1 ? red : raw[src + 2];
        words[dstRow + x] = 0xff000000 | (blue << 16) | (green << 8) | red;
      }
    }
    data = new Uint8Array(buffer);
    format = THREE.RGBAFormat;
  } else {
    throw new Error(`未知表面纹理编码: ${update.encoding}`);
  }
  const texture = new THREE.DataTexture(data, update.width, update.height, format, THREE.UnsignedByteType);
  texture.colorSpace = update.color_space === "srgb" ? THREE.SRGBColorSpace : THREE.NoColorSpace;
  texture.magFilter = THREE.LinearFilter;
  texture.minFilter = THREE.LinearFilter;
  texture.wrapS = THREE.RepeatWrapping;
  texture.wrapT = THREE.RepeatWrapping;
  texture.needsUpdate = true;
  surfaceTextureCache.set(update.id, { fingerprint: update.fingerprint, texture });
  previous?.texture.dispose?.();
}

function base64ToBytes(b64) {
  // Uint8Array.from 的映射回调经 V8 内联优化，显著快于逐字节下标赋值循环
  // （首帧全量纹理 base64 解码 ~19MB，#989）
  return Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
}
