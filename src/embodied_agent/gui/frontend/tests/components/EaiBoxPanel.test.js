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

describe('EaiBoxPanel', () => {
  beforeEach(() => {
    localStorage.clear()
    for (const mock of Object.values(api)) mock.mockReset()
  })

  it('test 请求失败时渲染 .msg.fail 并复位 loading', async () => {
    api.eaiBoxTest.mockRejectedValue(new Error('后端重启'))
    const wrapper = mountPanel()
    await wrapper.vm.test()
    await flushPromises()

    expect(wrapper.vm.loading).toBe(false)
    expect(wrapper.vm.result.ok).toBe(false)
    expect(wrapper.find('.msg').classes()).toContain('fail')
    expect(wrapper.find('.msg').text()).toContain('eaiBoxPanel.testReqFailed')
    expect(wrapper.find('.msg').text()).toContain('后端重启')
  })

  it('start 请求失败时渲染 .msg.fail 且不触发 checkPcSpeech', async () => {
    api.eaiBoxStart.mockRejectedValue(new Error('盒子不可达'))
    const wrapper = mountPanel()
    await wrapper.vm.start()
    await flushPromises()

    expect(wrapper.vm.loading).toBe(false)
    expect(wrapper.vm.result.ok).toBe(false)
    expect(wrapper.find('.msg').text()).toContain('eaiBoxPanel.startReqFailed')
    expect(api.speechStatus).not.toHaveBeenCalled()
  })

  it('stop 请求失败时渲染 .msg.fail', async () => {
    api.eaiBoxStop.mockRejectedValue(new Error('SSH 超时'))
    const wrapper = mountPanel()
    await wrapper.vm.stop()
    await flushPromises()

    expect(wrapper.vm.loading).toBe(false)
    expect(wrapper.vm.result.ok).toBe(false)
    expect(wrapper.find('.msg').text()).toContain('eaiBoxPanel.stopReqFailed')
  })

  it('status 请求失败时渲染 .msg.fail', async () => {
    api.eaiBoxStatus.mockRejectedValue(new Error('网络中断'))
    const wrapper = mountPanel()
    await wrapper.vm.status()
    await flushPromises()

    expect(wrapper.vm.loading).toBe(false)
    expect(wrapper.vm.result.ok).toBe(false)
    expect(wrapper.find('.msg').text()).toContain('eaiBoxPanel.statusReqFailed')
  })

  it('mounted 自动刷新失败时渲染 .msg.fail 而不产生未处理 rejection', async () => {
    localStorage.setItem('eaiBox.password', 'secret')
    api.eaiBoxStatus.mockRejectedValue(new Error('后端重启窗口'))
    const wrapper = mountPanel()
    await flushPromises()

    expect(wrapper.find('.msg').classes()).toContain('fail')
    expect(wrapper.find('.msg').text()).toContain('eaiBoxPanel.statusReqFailed')
    expect(wrapper.vm.loading).toBe(false)
  })

  it('checkPcSpeech 探测失败时保留桥接依赖提示，不静默清掉', async () => {
    api.speechStatus.mockRejectedValue(new Error('语音状态不可达'))
    const wrapper = mountPanel()
    expect(wrapper.vm.pcSpeechMissing).toBe(false)

    await wrapper.vm.checkPcSpeech()
    await flushPromises()

    expect(wrapper.vm.pcSpeechMissing).toBe(true)
    expect(wrapper.find('.pc-speech-hint').exists()).toBe(true)
  })

  it('status 成功时按 waiting_pc_speech 设置提示并渲染服务状态', async () => {
    api.eaiBoxStatus.mockResolvedValue({
      ok: true,
      waiting_pc_speech: true,
      msg: '状态已刷新',
      services: {
        bridge: { active: true, enabled: true },
        speech: { active: false, enabled: false },
      },
    })
    const wrapper = mountPanel()
    await wrapper.vm.status()
    await flushPromises()

    expect(wrapper.vm.pcSpeechMissing).toBe(true)
    expect(wrapper.vm.serviceStates.bridge.active).toBe(true)
    expect(wrapper.find('.pc-speech-hint').exists()).toBe(true)
    expect(wrapper.find('.msg').classes()).toContain('ok')
  })

  it('bridge 模式下 start 成功后会探测 PC 语音状态', async () => {
    api.eaiBoxStart.mockResolvedValue({ ok: true, msg: '已启动' })
    api.speechStatus.mockResolvedValue({ running: false })
    const wrapper = mountPanel({ inferenceLocation: 'pc' })
    await wrapper.vm.start()
    await flushPromises()

    expect(api.speechStatus).toHaveBeenCalled()
    expect(wrapper.vm.pcSpeechMissing).toBe(true)
    expect(wrapper.find('.pc-speech-hint').exists()).toBe(true)
  })
})

describe('EaiBoxPanel deploy 轮询', () => {
  beforeEach(() => {
    // deploy 用例独立 describe：自带隔离（外层 describe 的 beforeEach 不作用于此处）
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
