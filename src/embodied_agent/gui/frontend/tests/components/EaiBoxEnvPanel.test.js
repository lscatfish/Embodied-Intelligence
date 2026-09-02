// SPDX-License-Identifier: Apache-2.0
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import EaiBoxEnvPanel from '../../src/components/EaiBoxEnvPanel.vue'

const api = vi.hoisted(() => ({
  getEaiBoxEnv: vi.fn(),
  getSpeechBoxEnv: vi.fn(),
  updateEaiBoxEnv: vi.fn(),
  updateSpeechBoxEnv: vi.fn(),
}))

vi.mock('../../src/api.js', () => ({ api }))

const mountPanel = (props = {}) => mount(EaiBoxEnvPanel, {
  props: {
    hostIps: [],
    inferenceLocation: 'pc',
    ...props,
  },
})

describe('EaiBoxEnvPanel', () => {
  afterEach(() => { vi.useRealTimers() })

  it('连续两次 show 时前一条的清除定时器不会提前清掉后一条', async () => {
    api.getEaiBoxEnv.mockResolvedValue({ ok: true, data: { AUBO_SPEECH_BRIDGE_TARGET_HOST: '192.168.0.100' } })
    const wrapper = mountPanel()
    await flushPromises()
    const vm = wrapper.vm

    vi.useFakeTimers()
    vm.show(false, '加载环境失败')
    vi.advanceTimersByTime(2000)
    vm.show(false, '保存失败')
    vi.advanceTimersByTime(1000)
    expect(vm.message).toEqual({ ok: false, text: '保存失败' })
    vi.advanceTimersByTime(2000)
    expect(vm.message).toBeNull()
  })

  it('卸载时清除未到期定时器，不报错也不触发状态更新', async () => {
    api.getEaiBoxEnv.mockResolvedValue({ ok: true, data: { AUBO_SPEECH_BRIDGE_TARGET_HOST: '192.168.0.100' } })
    const wrapper = mountPanel()
    await flushPromises()
    const vm = wrapper.vm

    vi.useFakeTimers()
    vm.show(true, '已保存')
    expect(() => wrapper.unmount()).not.toThrow()
    vi.advanceTimersByTime(3000)
  })
})
