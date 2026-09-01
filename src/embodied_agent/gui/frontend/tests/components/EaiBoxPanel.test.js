// SPDX-License-Identifier: Apache-2.0
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import EaiBoxPanel from '../../src/components/EaiBoxPanel.vue'

const api = vi.hoisted(() => ({
  eaiBoxTest: vi.fn(),
  eaiBoxDeploy: vi.fn(),
  eaiBoxDeployStatus: vi.fn(),
  eaiBoxStart: vi.fn(),
  eaiBoxStop: vi.fn(),
  eaiBoxStatus: vi.fn(),
  speechStatus: vi.fn(),
  speechStart: vi.fn(),
}))

vi.mock('../../src/api.js', () => ({ api }))

const mountPanel = (props = {}) => mount(EaiBoxPanel, {
  props: {
    inferenceLocation: 'pc',
    savedInferenceLocation: 'pc',
    ...props,
  },
})

describe('EaiBoxPanel deploy 轮询', () => {
  beforeEach(() => {
    localStorage.clear()
    for (const mock of Object.values(api)) mock.mockReset()
    api.eaiBoxDeploy.mockResolvedValue({ ok: true, started: true })
    api.eaiBoxDeployStatus.mockResolvedValue({ ok: true, running: false, result: null, steps: [] })
  })

  it('部署进行中卸载组件：stop 轮询，此后不再发 status 请求', async () => {
    vi.useFakeTimers()
    api.eaiBoxDeployStatus.mockResolvedValue({ ok: true, running: true, steps: [{ name: 'step', ok: true }] })
    const wrapper = mountPanel()

    await wrapper.vm.deploy()
    // 立即 tick：首轮 status（SerialPoller.start 以 0ms 调度首轮）
    await vi.advanceTimersByTimeAsync(0)
    await flushPromises()
    expect(api.eaiBoxDeployStatus).toHaveBeenCalledTimes(1)
    expect(wrapper.vm.loading).toBe(true)

    wrapper.unmount()
    // 已卸载并 stop：推进时间不得再触发请求
    await vi.advanceTimersByTimeAsync(10000)
    expect(api.eaiBoxDeployStatus).toHaveBeenCalledTimes(1)
  })

  it('部署完成（running=false）：停轮询并复位 loading，result 为终态', async () => {
    vi.useFakeTimers()
    api.eaiBoxDeployStatus.mockResolvedValue({
      ok: true,
      running: false,
      result: { ok: true, msg: 'done' },
      steps: [],
    })
    const wrapper = mountPanel()

    await wrapper.vm.deploy()
    await vi.advanceTimersByTimeAsync(0)
    await flushPromises()

    expect(wrapper.vm.loading).toBe(false)
    expect(wrapper.vm.result.ok).toBe(true)
    expect(wrapper.vm.result.msg).toBe('done')
    // 终态已 stop：推进时间不再发请求
    await vi.advanceTimersByTimeAsync(10000)
    expect(api.eaiBoxDeployStatus).toHaveBeenCalledTimes(1)
  })

  it('部署请求失败：fail result + loading 复位，不启动轮询', async () => {
    api.eaiBoxDeploy.mockRejectedValue(new Error('box 不可达'))
    const wrapper = mountPanel()

    await wrapper.vm.deploy()
    await flushPromises()

    expect(wrapper.vm.loading).toBe(false)
    expect(wrapper.vm.result.ok).toBe(false)
    expect(api.eaiBoxDeployStatus).not.toHaveBeenCalled()
  })
})
