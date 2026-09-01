// SPDX-License-Identifier: Apache-2.0
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import EaiBoxPanel from '../../src/components/EaiBoxPanel.vue'

const api = vi.hoisted(() => ({
  eaiBoxTest: vi.fn(),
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
