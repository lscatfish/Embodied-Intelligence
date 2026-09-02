// SPDX-License-Identifier: Apache-2.0
// 运动互斥 409 → 本地化提示（issue #1062）：goto 快捷前往被统一运动控制闸拒绝时，
// 前端按 detail.active 渲染「被谁占用 / 未激活」文案（motionControl locale 单源，
// 不透传服务端字符串）；非互斥 409 或其他错误返回 null，调用方走通用错误展示。
import { i18n } from '../i18n/index.js'

export function motionBusyMessage(e) {
  if (!(e && e.status === 409 && e.detail && e.detail.active !== undefined)) return null
  if (e.detail.active) return i18n.global.t('motionControl.occupiedBy', { module: e.detail.active })
  return i18n.global.t('motionControl.notActivatedHint')
}
