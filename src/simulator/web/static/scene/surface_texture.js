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
  if (update.encoding === "R8") {
    data = raw;
    format = THREE.RedFormat;
  } else if (update.encoding === "RGB8") {
    data = new Uint8Array(update.width * update.height * 4);
    for (let y = 0; y < update.height; y++) {
      const srcRow = update.height - 1 - y;
      for (let x = 0; x < update.width; x++) {
        const src = (srcRow * update.width + x) * 3;
        const dst = (y * update.width + x) * 4;
        data[dst] = raw[src];
        data[dst + 1] = raw[src + 1];
        data[dst + 2] = raw[src + 2];
        data[dst + 3] = 255;
      }
    }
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
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}
