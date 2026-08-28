// SPDX-License-Identifier: Apache-2.0
import { afterEach, expect, it, vi } from 'vitest'

import { api } from '../../src/api.js'

const response = (data) => ({
  ok: true,
  status: 200,
  text: async () => JSON.stringify(data),
})

afterEach(() => {
  vi.unstubAllGlobals()
})

it('请求完成后移除外部 abort 监听器', async () => {
  const controller = new AbortController()
  const originalAdd = controller.signal.addEventListener.bind(controller.signal)
  const originalRemove = controller.signal.removeEventListener.bind(controller.signal)
  let added = 0
  let removed = 0
  controller.signal.addEventListener = (...args) => { added += 1; return originalAdd(...args) }
  controller.signal.removeEventListener = (...args) => { removed += 1; return originalRemove(...args) }
  vi.stubGlobal('fetch', vi.fn(async (_url, options) => {
    expect(options.signal.aborted).toBe(false)
    return response([{ name: '机器人', ok: true, msg: '已连接' }])
  }))

  await api.getServiceStatus({ signal: controller.signal })

  expect(added).toBe(1)
  expect(removed).toBe(1)
})

it('请求超时中止在途 fetch', async () => {
  vi.stubGlobal('fetch', vi.fn((_url, options) => new Promise((_resolve, reject) => {
    options.signal.addEventListener('abort', () => reject(options.signal.reason), { once: true })
  })))

  await expect(api.getServiceStatus({ timeoutMs: 5 })).rejects.toMatchObject({ name: 'AbortError' })
})
