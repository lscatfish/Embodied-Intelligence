// SPDX-License-Identifier: Apache-2.0
// scene/materials.js —— 表面材质档案消费（issue #742 / #752 PR-3）。
//
// 材质参数模型 = glTF metallic-roughness（baseColor + metalness + roughness，
// 涂漆面加 clearcoat）。档案目录 simulator_materials/*.json（入库，与
// simulator.yaml 同级）是参数**唯一数据源**：本模块经静态路由 /materials/<名>.json
// 按需 fetch + 缓存，不内嵌第二份参数；Python 侧只传 {surface: 档案名} 映射
// （CapturePayload.materials），不复制档案。
//
// 工厂用 THREE.MeshPhysicalMaterial（MeshStandardMaterial 的超集，clearcoat=0 时
// 观感等同 Standard）——桌面/托盘板统一一类材质，不做双材质类分支。
//
// 本模块刻意**不静态 import three**（scene/camera_math.js 同款先例）：工厂经
// 依赖注入接收 THREE 命名空间，档案校验/参数映射/surface 白名单全部是纯逻辑，
// node --test 可直接 import 单测（tests/simulator/panel_js/materials.test.mjs）。
//
// 错误语义（根 AGENTS.md 禁过度兜底）：未知 surface、档案 fetch 404、档案缺键、
// 参数越界（roughness/metalness/clearcoat 不在 [0,1]）一律抛错，**不做静默回落**。

// 可切换材质的表面白名单（table=桌面 / tray_board=托盘板）。前后端契约一致：
// Python 侧 simulator/config/mount.py 的 load_materials 同一集合（服务端单一来源）。
export const SURFACES = ["table", "tray_board"];

// baseColor 档案格式："0xRRGGBB" 字符串（glTF 档案人类可读写法）
const BASE_COLOR_RE = /^0x[0-9a-fA-F]{6}$/;

// 档案必需键全集（缺键抛错，不静默补默认）。surface = 档案归属表面（table /
// tray_board，合法值 = SURFACES 白名单）——服务端 GET /api/materials 按它归组
// per-surface available，POST 只允许激活该 surface 的档案；前端下拉随之只显示
// 本表面档位（目录即唯一数据源，归属字段天然属于档案）。
const PROFILE_KEYS = [
  "name",
  "label",
  "surface",
  "baseColor",
  "metalness",
  "roughness",
  "clearcoat",
  "clearcoatRoughness",
];

// [0,1] 有界参数键（越界抛错）
const BOUNDED_KEYS = ["metalness", "roughness", "clearcoat", "clearcoatRoughness"];

/**
 * 校验并规范化材质档案（纯函数）：档案 JSON → 规范化参数对象。
 *
 * 缺键（含 surface）/ surface 不在 SURFACES 白名单 / baseColor 非 "0xRRGGBB" /
 * 有界参数非数值或越界 [0,1] / name/label 非非空字符串 → 抛错（档案是唯一数据源，
 * 坏档案必须暴露，不静默回落）。
 *
 * @param {object} json 档案 JSON（/materials/<名>.json 响应）
 * @returns {{name: string, label: string, surface: string, baseColor: number,
 *   metalness: number, roughness: number, clearcoat: number, clearcoatRoughness: number}}
 */
export function parseProfile(json) {
  if (typeof json !== "object" || json === null) {
    throw new Error(`材质档案必须是 JSON 对象，得到 ${typeof json}`);
  }
  const missing = PROFILE_KEYS.filter((k) => !(k in json));
  if (missing.length > 0) {
    throw new Error(`材质档案缺少必需键: ${missing.join(", ")}（合法键：${PROFILE_KEYS.join(" / ")}）`);
  }
  for (const key of ["name", "label"]) {
    if (typeof json[key] !== "string" || !json[key].trim()) {
      throw new Error(`材质档案 \`${key}\` 必须是非空字符串，得到 ${JSON.stringify(json[key])}`);
    }
  }
  if (!SURFACES.includes(json.surface)) {
    throw new Error(`材质档案 \`surface\` 必须是表面白名单值（${SURFACES.join(" / ")}），得到 ${JSON.stringify(json.surface)}`);
  }
  if (typeof json.baseColor !== "string" || !BASE_COLOR_RE.test(json.baseColor)) {
    throw new Error(`材质档案 \`baseColor\` 必须是 "0xRRGGBB" 字符串，得到 ${JSON.stringify(json.baseColor)}`);
  }
  for (const key of BOUNDED_KEYS) {
    const value = json[key];
    if (typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > 1) {
      throw new Error(`材质档案 \`${key}\` 必须是 [0,1] 内数值，得到 ${JSON.stringify(value)}`);
    }
  }
  // 可选键：texture = 程序纹理族名（非空字符串；族合法性由 textures/ 注册表在
  // 应用时校验，与 lighting「未知 id 出图时抛错」同分工）
  const texture = json.texture ?? null;
  if (texture !== null && (typeof texture !== "string" || !texture.trim())) {
    throw new Error(`材质档案 \`texture\` 必须是非空字符串（纹理族名），得到 ${JSON.stringify(json.texture)}`);
  }
  return {
    name: json.name,
    label: json.label,
    surface: json.surface,
    baseColor: Number.parseInt(json.baseColor, 16),
    metalness: json.metalness,
    roughness: json.roughness,
    clearcoat: json.clearcoat,
    clearcoatRoughness: json.clearcoatRoughness,
    texture,
  };
}

/**
 * 档案 → THREE.MeshPhysicalMaterial 工厂（Standard 超集，clearcoat=0 观感等同
 * Standard）。THREE 经参数注入（本模块不静态 import three，node 可测）。
 *
 * @param {ReturnType<typeof parseProfile>} profile parseProfile 规范化档案
 * @param {object} THREE three.js 命名空间（宿主页注入）
 * @returns {THREE.MeshPhysicalMaterial}
 */
export function materialFromProfile(profile, THREE) {
  return new THREE.MeshPhysicalMaterial({
    color: profile.baseColor,
    metalness: profile.metalness,
    roughness: profile.roughness,
    clearcoat: profile.clearcoat,
    clearcoatRoughness: profile.clearcoatRoughness,
  });
}

/**
 * surface → 场景网格映射（buildEntities 产物）：table → 桌面网格、
 * tray_board → 托盘板网格。未知 surface 抛错（白名单见 SURFACES）。
 */
export function surfaceMesh(entities, surface) {
  if (surface === "table") return entities.tableMesh;
  if (surface === "tray_board") return entities.trayBoard;
  throw new Error(`未知材质表面: ${surface}（可选：${SURFACES.join(" / ")}）`);
}

// 档案缓存（fetch 一次，此后切换零开销）：默认模块级 Map，测试可注入独立实例
const profileCache = new Map();

/**
 * 按档案名取材质档案（静态路由 /materials/<名>.json → 校验 → 缓存）。
 *
 * fetch 失败 / 404 / JSON 解析失败 / 档案不合法 → 抛错（不静默回落）；命中缓存
 * 不再发请求。fetchImpl/cache 可注入（node 单测用）。
 *
 * @param {string} name 档案名（= simulator_materials/<name>.json 文件名主干）
 * @param {{fetchImpl?: typeof fetch, cache?: Map}} [opts]
 * @returns {Promise<ReturnType<typeof parseProfile>>}
 */
export async function fetchProfile(name, opts = {}) {
  const doFetch = opts.fetchImpl ?? ((url) => fetch(url));
  const cache = opts.cache ?? profileCache;
  if (cache.has(name)) return cache.get(name);
  const response = await doFetch(`/materials/${name}.json`);
  if (!response.ok) {
    throw new Error(`材质档案获取失败: /materials/${name}.json → HTTP ${response.status}`);
  }
  const profile = parseProfile(await response.json());
  cache.set(name, profile);
  return profile;
}

/**
 * 按 {surface: 档案名} 映射对场景实体换材质（面板页与出图页共用）。
 *
 * 只换 mesh.material：receiveShadow/castShadow/userData.drag 是网格自身属性，
 * 天然保留（阴影与拖拽语义不受材质切换影响）。未知 surface / 档案名非字符串 /
 * 档案不合法 → 抛错，不做静默回落。active 为空（null/{}）时保持现状不动。
 *
 * @param {object} entities buildEntities 产物（tableMesh/trayBoard）
 * @param {Record<string, string> | null} active {surface: 档案名}
 * @param {object} THREE three.js 命名空间（宿主页注入）
 * @param {{fetchImpl?: typeof fetch, cache?: Map}} [opts]
 */
export async function applyMaterials(entities, active, THREE, opts = {}) {
  if (!active) return;
  for (const [surface, name] of Object.entries(active)) {
    if (!SURFACES.includes(surface)) {
      throw new Error(`未知材质表面: ${surface}（可选：${SURFACES.join(" / ")}）`);
    }
    if (typeof name !== "string" || !name.trim()) {
      throw new Error(`材质档案名必须是非空字符串（surface=${surface}），得到 ${JSON.stringify(name)}`);
    }
    const mesh = surfaceMesh(entities, surface);
    const profile = await fetchProfile(name, opts);
    // 归属校验：档案 surface 字段须与应用目标一致（错配抛错不兜底——Python 侧
    // load_materials 只校验档案名非空字符串，归组合法性由本模块应用时把关，
    // 与 lighting「未知 id 由 JS 出图时校验」同分工）
    if (profile.surface !== surface) {
      throw new Error(`材质档案 ${name} 不属于表面 ${surface}（档案归属：${profile.surface}）`);
    }
    const material = materialFromProfile(profile, THREE);
    // 程序纹理（拟真渲染）：档案可选 `texture` 键声明纹理族（纸/喷漆钢板），
    // 贴图集由 scene/textures/ 注册表生成（族名非法应用时抛错，不静默回落）；
    // 动态 import 保持本模块 node 可测（纹理生成依赖 DOM canvas，仅在档案
    // 声明纹理族且真实应用时才加载）
    if (profile.texture) {
      const { surfaceMaps } = await import("./textures/index.js");
      Object.assign(material, surfaceMaps(profile.texture, THREE));
    }
    mesh.material = material;
  }
}
