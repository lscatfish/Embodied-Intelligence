// SPDX-License-Identifier: Apache-2.0
import { flushPromises, shallowMount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  toolStatus: vi.fn(),
  toolStart: vi.fn(),
  toolStepPrepare: vi.fn(),
  toolStepConfirm: vi.fn(),
  toolStepSkip: vi.fn(),
  toolDeleteEccentricity: vi.fn(),
  toolCancel: vi.fn(),
  toolEnd: vi.fn(),
}))

vi.mock('../../src/api.js', () => ({ api }))

// SerialPoller 替身（照 ArmMovePanel.test.js 惯例）：捕获 task/options，start/stop 可断言
const pollers = vi.hoisted(() => [])
vi.mock('../../src/serial_poller.js', () => ({
  SerialPoller: class {
    constructor(task, options) {
      this.task = task
      this.options = options
      this.start = vi.fn()
      this.stop = vi.fn()
      pollers.push(this)
    }
  },
}))

import ToolCalibView from '../../src/views/ToolCalibView.vue'

const mountView = () => shallowMount(ToolCalibView)

const idleStatus = () => ({ stage: 'idle', sequence: [], current: null })
const tipStatus = () => ({
  stage: 'tip',
  sequence: [{ id: 'tip', label: '杯尖双触', state: 'active' }],
  current: 'tip',
  tip_touches: [],
})

describe('ToolCalibView 会话轮询（issue #1079 统一 SerialPoller）', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.toolStatus.mockResolvedValue(idleStatus())
    pollers.length = 0
    vi.spyOn(window, 'confirm').mockReturnValue(true)
  })

  it('idle 态不建轮询器，进入 tip 建立并启动（500ms）', async () => {
    const wrapper = mountView()
    await flushPromises()
    expect(pollers.length).toBe(0)

    api.toolStart.mockResolvedValue(tipStatus())
    await wrapper.find('button.primary').trigger('click')
    await flushPromises()
    expect(pollers.length).toBe(1)
    expect(pollers[0].start).toHaveBeenCalled()
    expect(pollers[0].options.intervalMs).toBe(500)
  })

  it('轮询 task 经 signal 调 toolStatus，轮询到离开 tip 即停止', async () => {
    api.toolStatus.mockResolvedValue(tipStatus())
    const wrapper = mountView()
    await flushPromises()
    const poller = pollers[0]

    api.toolStatus.mockClear()
    await poller.task('sig')
    expect(api.toolStatus).toHaveBeenCalledWith({ signal: 'sig' })

    poller.options.onResult({ stage: 'complete', sequence: [], current: null })
    await flushPromises()
    expect(wrapper.vm.stage).toBe('complete')
    expect(poller.stop).toHaveBeenCalled()
  })

  it('恢复中会话（mounted 即 tip）建立轮询，卸载停止', async () => {
    api.toolStatus.mockResolvedValue(tipStatus())
    const wrapper = mountView()
    await flushPromises()
    expect(pollers.length).toBe(1)

    wrapper.unmount()
    expect(pollers[0].stop).toHaveBeenCalled()
  })
})
