import assert from 'node:assert/strict'
import test from 'node:test'

import { SerialPoller } from './serial_poller.js'

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

test('SerialPoller never overlaps slow requests', async () => {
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
  assert.equal(maxActive, 1)
  assert.ok(calls >= 2)
})

test('SerialPoller aborts an in-flight request on stop', async () => {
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
  assert.equal(aborted, true)
  assert.equal(resolved, false)
})

test('SerialPoller pauses while the document is hidden and refreshes on return', async () => {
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
    assert.equal(calls, hiddenCalls)

    documentRef.hidden = false
    documentRef.dispatchEvent(new Event('visibilitychange'))
    await wait(3)
    assert.ok(calls > hiddenCalls)
  } finally {
    poller.stop()
  }
})

test('SerialPoller contains scheduled task rejections and keeps polling', async () => {
  let calls = 0
  let errors = 0
  const poller = new SerialPoller(async () => {
    calls += 1
    throw new Error('offline')
  }, {
    intervalMs: 2,
    onError: () => { errors += 1 },
  })

  poller.start()
  await wait(12)
  poller.stop()

  assert.ok(calls >= 2)
  assert.equal(errors, calls)
})

test('SerialPoller schedules the retry interval after a failure', async () => {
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

  assert.deepEqual(delays, [0, 17])
  poller.stop()
})
