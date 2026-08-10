import assert from 'node:assert/strict'
import test from 'node:test'

import { api } from './api.js'

const response = (data) => ({
  ok: true,
  status: 200,
  text: async () => JSON.stringify(data),
})

test('request removes the external abort listener after completion', async (t) => {
  const controller = new AbortController()
  const originalAdd = controller.signal.addEventListener.bind(controller.signal)
  const originalRemove = controller.signal.removeEventListener.bind(controller.signal)
  let added = 0
  let removed = 0
  controller.signal.addEventListener = (...args) => { added += 1; return originalAdd(...args) }
  controller.signal.removeEventListener = (...args) => { removed += 1; return originalRemove(...args) }
  const originalFetch = globalThis.fetch
  t.after(() => { globalThis.fetch = originalFetch })
  globalThis.fetch = async (_url, options) => {
    assert.equal(options.signal.aborted, false)
    return response([{ name: '机器人', ok: true, msg: '已连接' }])
  }

  await api.getServiceStatus({ signal: controller.signal })

  assert.equal(added, 1)
  assert.equal(removed, 1)
})

test('request timeout aborts the active fetch', async (t) => {
  const originalFetch = globalThis.fetch
  t.after(() => { globalThis.fetch = originalFetch })
  globalThis.fetch = (_url, options) => new Promise((_resolve, reject) => {
    options.signal.addEventListener('abort', () => reject(options.signal.reason), { once: true })
  })

  await assert.rejects(
    api.getServiceStatus({ timeoutMs: 5 }),
    (error) => error?.name === 'AbortError',
  )
})
