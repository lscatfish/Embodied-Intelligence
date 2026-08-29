// SPDX-License-Identifier: Apache-2.0
// scene/materials.js —— 表面材质应用（issue #742 / #752 PR-3；#923 改为消费
// Python 推入的已校验档案）。
//
// 材质参数模型 = glTF metallic-roughness（baseColor + metalness + roughness，
// 涂漆面加 clearcoat）。档案目录 simulator_materials/*.json（入库，与
// simulator.yaml 同级）是参数唯一数据源：**完整校验在 Python 侧
// render/materials.py 的 MaterialCatalog（#923 迁入）**，本模块不再运行时
// fetch/校验档案——面板页经视图载荷 materials 字段、出图页经
// CapturePayload.materials 收到 {surface: 完整档案}（baseColor 已是 int），
// 本模块只做参数映射（materialFromProfile）与应用（applyMaterials 归属把关）。
//
// 工厂用 THREE.MeshPhysicalMaterial（MeshStandardMaterial 的超集，clearcoat=0 时
// 观感等同 Standard）——桌面/托盘板统一一类材质，不做双材质类分支。
//
// 本模块刻意**不静态 import three**（scene/camera_math.js 同款先例）：工厂经
// 依赖注入接收 THREE 命名空间，参数映射/surface 白名单是纯逻辑，node --test 可
// 直接 import 单测（tests/simulator/panel_js/materials.test.mjs——只锁映射与
// 应用行为，不复制完整校验器，#923）。
//
// 错误语义（根 AGENTS.md 禁过度兜底）：未知 surface、档案缺键（Python 校验后
// 不应发生，防御性拒绝）、档案归属错配一律抛错，**不做静默回落**。

// 可切换材质的表面白名单（table=桌面 / tray_board=托盘板）。前后端契约一致：
// Python 侧 simulator/config/mount.py 的 MATERIAL_SURFACES 同一集合（服务端单一来源）。
import { surfaceTexture } from "./surface_texture.js";

export const SURFACES = ["table", "tray_board"];

// 档案必需键全集（Python MaterialProfile.payload 的键集；缺键 = 通道损坏，防御拒绝）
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

/**
 * 档案 → THREE.MeshPhysicalMaterial 工厂（Standard 超集，clearcoat=0 观感等同
 * Standard）。THREE 经参数注入（本模块不静态 import three，node 可测）。
 *
 * @param {object} profile Python 推入的已校验档案（MaterialProfile.payload；键名
 *   保持 glTF 档案原生 camelCase，baseColor 已是 int）
 * @param {object} THREE three.js 命名空间（宿主页注入）
 * @returns {THREE.MeshPhysicalMaterial}
 */
export function materialFromProfile(profile, THREE) {
  const missing = PROFILE_KEYS.filter((k) => !(k in profile));
  if (missing.length > 0) {
    throw new Error(`材质档案缺少必需键: ${missing.join(", ")}（Python 校验后不应发生）`);
  }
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

/**
 * 按 {surface: 完整档案} 映射对场景实体换材质（面板页与出图页共用，#923）。
 *
 * 只换 mesh.material：receiveShadow/castShadow/userData.drag 是网格自身属性，
 * 天然保留（阴影与拖拽语义不受材质切换影响）。未知 surface / 档案归属错配
 * （Python 校验后不应发生，防御拒绝）→ 抛错，不做静默回落。active 为空
 * （null/{}）时保持现状不动。
 *
 * @param {object} entities buildEntities 产物（tableMesh/trayBoard）
 * @param {Record<string, object> | null} active {surface: 完整材质档案}（Python
 *   推入的已校验 payload，无运行时 fetch）
 * @param {object} THREE three.js 命名空间（宿主页注入）
 * @param {object|null} bindings 表面纹理绑定（{surface: {map_ids, repeat_u, repeat_v}}）。
 *   出图页恒传 payload 字段（含空对象）——档案声明纹理而缺绑定 = 通道损坏，抛错；
 *   缺省（null）= 面板观察窗观感路径（无 Python 纹理下发通道）——跳过纹理挂载，
 *   只应用材质基体（#990：缺省 {} 曾把面板页当成出图页，每轮轮询抛错致材质永不生效）
 * @param {Array} refs 表面纹理引用清单（出图页随 bindings 同传）
 */
export async function applyMaterials(entities, active, THREE, bindings = null, refs = []) {
  if (!active) return;
  for (const [surface, profile] of Object.entries(active)) {
    if (!SURFACES.includes(surface)) {
      throw new Error(`未知材质表面: ${surface}（可选：${SURFACES.join(" / ")}）`);
    }
    if (typeof profile !== "object" || profile === null) {
      throw new Error(`材质档案必须是 Python 推入的档案对象（surface=${surface}），得到 ${typeof profile}`);
    }
    const mesh = surfaceMesh(entities, surface);
    // 归属校验（防御性：Python MaterialCatalog.profile 已把关，错配即通道损坏）
    if (profile.surface !== surface) {
      throw new Error(`材质档案 ${profile.name} 不属于表面 ${surface}（档案归属：${profile.surface}）`);
    }
    const material = materialFromProfile(profile, THREE);
    // 程序纹理只消费 Python 随快照下发的规范资源，不在 JS 重算。
    if (profile.texture && bindings !== null) {
      const binding = bindings[surface];
      if (!binding) throw new Error(`表面纹理绑定缺失: ${surface}`);
      for (const id of binding.map_ids ?? []) {
        const ref = refs.find((item) => item.id === id);
        const texture = surfaceTexture(id);
        if (!texture || !ref) throw new Error(`表面纹理资源缺失: ${id}`);
        if (ref.map_type === "albedo") material.map = texture;
        else if (ref.map_type === "roughness") material.roughnessMap = texture;
        else if (ref.map_type === "normal") material.normalMap = texture;
      }
      for (const texture of [material.map, material.roughnessMap, material.normalMap]) {
        if (texture) {
          texture.repeat.set(binding.repeat_u, binding.repeat_v);
          texture.offset.set(0, 0);
        }
      }
      material.needsUpdate = true;
    }
    mesh.material = material;
  }
}
