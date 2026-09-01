// SPDX-License-Identifier: Apache-2.0
// scene/coords.js —— 场景摆位平面坐标唯一实现（不依赖 three/DOM；变换行为由
// textures.test.mjs 经 trayRingLayout 用例锁定）。
//
// 「工作台局部系 → 托盘局部系」逆 yaw 平面刚体变换的唯一实现（#1118 收敛）：
// applyView 槽色块摆位与 tray_print 打印环版式同调，两处漂移即同一帧视图里
// 槽色块与打印环错位。与 Python 侧 world/coords.py base_to_table 同一数学模型
// （坐标系权威约定见 docs/design/coordinate-system.md）。

/**
 * 工作台局部系点 → 托盘局部系点（纯函数）。
 *
 * 托盘位姿 (x, y, yaw) 与槽位坐标同挂工作台局部系；变换 = 相对托盘中心平移后
 * 绕托盘 yaw 逆旋转。
 *
 * @param {{ x: number, y: number, yaw: number }} tray 视图托盘段位姿（工作台局部系）
 * @param {number} x 点位 x（工作台局部系，米）
 * @param {number} y 点位 y（工作台局部系，米）
 * @returns {{ x: number, y: number }} 托盘局部系坐标（米）
 */
export function trayLocalPoint(tray, x, y) {
  const dx = x - tray.x;
  const dy = y - tray.y;
  const c = Math.cos(tray.yaw);
  const s = Math.sin(tray.yaw);
  return { x: c * dx + s * dy, y: -s * dx + c * dy };
}
