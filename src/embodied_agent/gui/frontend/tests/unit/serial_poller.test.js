// SPDX-License-Identifier: Apache-2.0
import { expect, it } from 'vitest'

import { SerialPoller } from '../../src/serial_poller.js'

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

it('慢请求期间绝不启动第二个请求', async () => {
  let active = 0
  let maxActive = 0
  let calls = 0
  const poller = new SerialPoller(async () => {
    active += 1
    maxActive = Math.max(maxActive, active)
    calls += 1
    await wait(8)
    active -= 1
    return calls
  }, { intervalMs: 1 })

  poller.start()
  await wait(35)
  poller.stop()
  expect(maxActive).toBe(1)
  expect(calls).toBeGreaterThanOrEqual(2)
})

it('stop 时中止在途请求', async () => {
  let aborted = false
  let resolved = false
  const poller = new SerialPoller((signal) => new Promise((resolve) => {
    signal.addEventListener('abort', () => { aborted = true })
    setTimeout(() => { resolved = true; resolve('late') }, 30)
  }))

  poller.start()
  await wait(2)
  poller.stop()
  await wait(2)
  expect(aborted).toBe(true)
  expect(resolved).toBe(false)
})

it('页面隐藏时暂停轮询，恢复可见后立即刷新', async () => {
  const documentRef = new EventTarget()
  documentRef.hidden = false
  let calls = 0
  const poller = new SerialPoller(async () => { calls += 1 }, {
    intervalMs: 3,
    documentRef,
  })

  try {
    poller.start()
    await wait(8)
    documentRef.hidden = true
    documentRef.dispatchEvent(new Event('visibilitychange'))
    const hiddenCalls = calls
    await wait(10)
    expect(calls).toBe(hiddenCalls)

    documentRef.hidden = false
    documentRef.dispatchEvent(new Event('visibilitychange'))
    await wait(3)
    expect(calls).toBeGreaterThan(hiddenCalls)
  } finally {
    poller.stop()
  }
})

it('计划内任务 rejection 被收敛且轮询继续', async () => {
  let calls = 0
  let errors = 0
  const callbacks = []
  const timer = {
    setTimeout(callback, _delay) {
      callbacks.push(callback)
      return callbacks.length
    },
    clearTimeout() {},
  }
  const poller = new SerialPoller(async () => {
    calls += 1
    throw new Error('offline')
  }, {
    intervalMs: 2,
    timer,
    onError: () => { errors += 1 },
  })

  poller.start()
  for (let i = 0; i < 3; i += 1) {
    callbacks.shift()()
    await wait(0)
  }
  poller.stop()

  expect(calls).toBeGreaterThanOrEqual(3)
  expect(errors).toBe(calls)
})

it('失败后按显式重试间隔调度', async () => {
  const callbacks = []
  const delays = []
  const timer = {
    setTimeout(callback, delay) {
      callbacks.push(callback)
      delays.push(delay)
      return callbacks.length
    },
    clearTimeout() {},
  }
  const poller = new SerialPoller(async () => { throw new Error('offline') }, {
    intervalMs: 3,
    retryIntervalMs: 17,
    timer,
  })

  poller.start()
  callbacks.shift()()
  await wait(0)

  expect(delays).toEqual([0, 17])
  poller.stop()
})

it('未配置重试间隔时失败退避默认为两倍正常间隔', async () => {
  const callbacks = []
  const delays = []
  const timer = {
    setTimeout(callback, delay) {
      callbacks.push(callback)
      delays.push(delay)
      return callbacks.length
    },
    clearTimeout() {},
  }
  const poller = new SerialPoller(async () => { throw new Error('offline') }, {
    intervalMs: 3,
    timer,
  })

  poller.start()
  callbacks.shift()()
  await wait(0)

  expect(delays).toEqual([0, 6])
  poller.stop()
})
