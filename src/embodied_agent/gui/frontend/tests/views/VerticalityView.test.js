// SPDX-License-Identifier: Apache-2.0
import { flushPromises, shallowMount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  verticalityStatus: vi.fn(),
  verticalityStart: vi.fn(),
  verticalityStepConfirm: vi.fn(),
  verticalityDeleteCorrection: vi.fn(),
  verticalityCancel: vi.fn(),
  verticalityEnd: vi.fn(),
  verticalityResolveRecovery: vi.fn(),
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

import VerticalityView from '../../src/views/VerticalityView.vue'

const mountView = () => shallowMount(VerticalityView)

const idleStatus = () => ({ stage: 'idle', sequence: [], current: null })
const joggingStatus = () => ({
  stage: 'jogging',
  sequence: [{ id: 'jogging', label: '点动', state: 'active' }],
  current: 'jogging',
  boundary_remaining_deg: 40,
})

describe('VerticalityView 会话轮询（issue #1079 统一 SerialPoller）', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.verticalityStatus.mockResolvedValue(idleStatus())
    pollers.length = 0
    vi.spyOn(window, 'confirm').mockReturnValue(true)
  })

  it('idle 态不建轮询器，进入 jogging 建立并启动（500ms）', async () => {
    const wrapper = mountView()
    await flushPromises()
    expect(pollers.length).toBe(0)

    api.verticalityStart.mockResolvedValue(joggingStatus())
    await wrapper.find('input[type="checkbox"]').setValue(true)
    await wrapper.find('button.primary').trigger('click')
    await flushPromises()
    expect(pollers.length).toBe(1)
    expect(pollers[0].start).toHaveBeenCalled()
    expect(pollers[0].options.intervalMs).toBe(500)
  })

  it('轮询 task 经 signal 调 verticalityStatus，onResult 更新状态', async () => {
    api.verticalityStatus.mockResolvedValue(joggingStatus())
    const wrapper = mountView()
    await flushPromises()
    expect(pollers.length).toBe(1)

    api.verticalityStatus.mockClear()
    await pollers[0].task('sig')
    expect(api.verticalityStatus).toHaveBeenCalledWith({ signal: 'sig' })

    api.verticalityStatus.mockResolvedValueOnce({ ...joggingStatus(), boundary_remaining_deg: 12.5 })
    await pollers[0].task()
    pollers[0].options.onResult({ ...joggingStatus(), boundary_remaining_deg: 12.5 })
    await flushPromises()
    expect(wrapper.vm.status.boundary_remaining_deg).toBe(12.5)
  })

  it('轮询到 stage 离开 jogging 即停止轮询器', async () => {
    api.verticalityStatus.mockResolvedValue(joggingStatus())
    const wrapper = mountView()
    await flushPromises()
    const poller = pollers[0]
    expect(poller.stop).not.toHaveBeenCalled()

    poller.options.onResult({ stage: 'complete', sequence: [], current: null })
    await flushPromises()
    expect(wrapper.vm.stage).toBe('complete')
    expect(poller.stop).toHaveBeenCalled()
    expect(wrapper.vm.poller).toBe(null)
  })

  it('恢复中会话（mounted 即 jogging）建立轮询，卸载停止', async () => {
    api.verticalityStatus.mockResolvedValue(joggingStatus())
    const wrapper = mountView()
    await flushPromises()
    expect(pollers.length).toBe(1)
    expect(pollers[0].start).toHaveBeenCalled()

    wrapper.unmount()
    expect(pollers[0].stop).toHaveBeenCalled()
  })
})
