// SPDX-License-Identifier: Apache-2.0
// 颜色目录 store（#1812）：加载成功缓存不二次请求 / 失败置 error 不抛未处理
// rejection / 失败后可重试恢复。store 是模块级单例，每个用例经
// vi.resetModules()+动态 import 取全新模块态。
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  api: { colorCalibCatalog: vi.fn() },
}))

vi.mock('../../src/api.js', () => ({ api: mocks.api }))

const CATALOG = {
  colors: [
    { en: 'RED', zh: '红', display_hex: '#ef4444', block_edge_mm: 30.0, tray_allowed: true },
    { en: 'CYAN', zh: '青', display_hex: '#06b6d4', block_edge_mm: 28.0, tray_allowed: false },
  ],
}

async function loadStore() {
  vi.resetModules()
  return await import('../../src/stores/colorCatalog.js')
}

describe('colorCatalog store', () => {
  beforeEach(() => {
    vi.resetModules()
    mocks.api.colorCalibCatalog.mockReset()
  })

  it('加载成功：填充 colors、loaded=true，缓存命中不二次请求', async () => {
    mocks.api.colorCalibCatalog.mockResolvedValue(CATALOG)
    const store = await loadStore()

    const state = await store.loadColorCatalog()
    expect(state.loaded).toBe(true)
    expect(state.loading).toBe(false)
    expect(state.error).toBeNull()
    expect(state.colors).toEqual(CATALOG.colors)
    expect(store.displayHexByEn()).toEqual({ RED: '#ef4444', CYAN: '#06b6d4' })

    // 缓存命中：再次调用不发新请求
    await store.loadColorCatalog()
    expect(mocks.api.colorCalibCatalog).toHaveBeenCalledTimes(1)
  })

  it('加载失败：error 置位、loaded=false、colors 为空，不抛未处理 rejection', async () => {
    mocks.api.colorCalibCatalog.mockRejectedValue(new Error('HTTP 503'))
    const store = await loadStore()

    const state = await store.loadColorCatalog()
    expect(state.loaded).toBe(false)
    expect(state.error).not.toBeNull()
    expect(state.colors).toEqual([])
    expect(store.displayHexByEn()).toEqual({})
  })

  it('失败后可重试恢复', async () => {
    mocks.api.colorCalibCatalog.mockRejectedValueOnce(new Error('HTTP 503'))
    mocks.api.colorCalibCatalog.mockResolvedValue(CATALOG)
    const store = await loadStore()

    let state = await store.loadColorCatalog()
    expect(state.error).not.toBeNull()
    expect(state.loaded).toBe(false)

    state = await store.loadColorCatalog() // 重试
    expect(state.loaded).toBe(true)
    expect(state.error).toBeNull()
    expect(state.colors).toEqual(CATALOG.colors)
    expect(mocks.api.colorCalibCatalog).toHaveBeenCalledTimes(2)
  })
})
