// SPDX-License-Identifier: Apache-2.0
// 颜色目录唯一 store（#1812）：GET /api/calibration/color/catalog 的读取与缓存。
// ColorCalibView / ImagePreview 共同消费，前端不复制第二套业务色表；接口故障
// 暴露加载/错误态（state.loading / state.error），消费方据此展示，不回退手写色表。
import { reactive } from 'vue'

import { api } from '../api.js'

const state = reactive({
  // [{en, zh, display_hex, block_edge_mm, tray_allowed}, ...]（九行，服务端有序）
  colors: [],
  loaded: false,
  loading: false,
  error: null,
})

let inflight = null

// 返回 store 状态 Promise：成功或失败都 resolve（错误在 state.error），
// 消费方无需 try/catch 也不会产生未处理 rejection；失败后可重试。
export function loadColorCatalog() {
  if (state.loaded) return Promise.resolve(state)
  if (inflight) return inflight
  state.loading = true
  state.error = null
  inflight = api
    .colorCalibCatalog()
    .then((data) => {
      state.colors = data.colors || []
      state.loaded = true
      return state
    })
    .catch((err) => {
      state.error = err
      state.loaded = false
      return state
    })
    .finally(() => {
      state.loading = false
      inflight = null
    })
  return inflight
}

export function colorCatalogState() {
  return state
}

// en → display_hex（画框/图例用）；未加载或未知色不在此映射，调用方回退中性色。
export function displayHexByEn() {
  return Object.fromEntries(state.colors.map((c) => [c.en, c.display_hex]))
}
