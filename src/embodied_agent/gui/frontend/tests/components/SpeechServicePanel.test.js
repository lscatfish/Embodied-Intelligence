// SPDX-License-Identifier: Apache-2.0
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import SpeechServicePanel from '../../src/components/SpeechServicePanel.vue'

const api = vi.hoisted(() => ({
  getConfig: vi.fn(),
  speechStatus: vi.fn(),
  speechStart: vi.fn(),
  speechStop: vi.fn(),
  speechPortCheck: vi.fn(),
  getSpeechEnv: vi.fn(),
  updateSpeechEnv: vi.fn(),
  updateInferenceLocation: vi.fn(),
}))

vi.mock('../../src/api.js', () => ({ api }))

const mountPanel = (props = {}) => mount(SpeechServicePanel, {
  props: {
    inferenceLocation: 'pc',
    savedInferenceLocation: 'pc',
    speechBoxIp: '',
    savedSpeechBoxIp: '',
    ...props,
  },
})

describe('SpeechServicePanel', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset()
    api.getConfig.mockResolvedValue({ '语音': { speech_url: 'http://127.0.0.1:8765' } })
    api.speechStatus.mockResolvedValue({ running: false, reachable: false, ready: false, url: '', msg: '' })
    api.getSpeechEnv.mockResolvedValue({ wakeup_engine: 'azure', readiness: { azure: true, kws: true } })
  })
  afterEach(() => { vi.useRealTimers() })

  it('选择推理位置只发出草稿事件，不直接提交配置', async () => {
    const wrapper = mountPanel()
    await flushPromises()

    await wrapper.find('select.location-select').setValue('box')

    expect(wrapper.emitted('select-inference-location')).toEqual([['box']])
    expect(api.updateInferenceLocation).not.toHaveBeenCalled()
  })

  it('应用成功时采用服务端返回的实际位置和盒子 IP', async () => {
    api.updateInferenceLocation.mockResolvedValue({
      ok: true,
      location: 'box',
      box_ip: '192.168.1.20',
      speech_url: 'http://192.168.1.20:8765',
      msg: '已应用',
    })
    const wrapper = mountPanel({
      inferenceLocation: 'box',
      savedInferenceLocation: 'pc',
      speechBoxIp: ' 192.168.1.20 ',
    })
    await flushPromises()
    vi.spyOn(wrapper.vm, 'show').mockImplementation(() => {})

    await wrapper.vm.applyLocation()

    expect(api.updateInferenceLocation).toHaveBeenCalledWith('box', ' 192.168.1.20 ')
    expect(wrapper.emitted('location-applied')).toEqual([[
      { location: 'box', boxIp: '192.168.1.20' },
    ]])
    expect(wrapper.emitted('location-reverted')).toBeUndefined()
    expect(wrapper.vm.speechUrl).toBe('http://192.168.1.20:8765')
  })

  it('应用失败时请求父组件恢复位置和盒子 IP', async () => {
    api.updateInferenceLocation.mockRejectedValue(new Error('盒子不可达'))
    const wrapper = mountPanel({
      inferenceLocation: 'box',
      savedInferenceLocation: 'pc',
      speechBoxIp: '192.168.1.99',
    })
    await flushPromises()
    vi.spyOn(wrapper.vm, 'show').mockImplementation(() => {})

    await wrapper.vm.applyLocation()

    expect(wrapper.emitted('location-reverted')).toEqual([[]])
    expect(wrapper.emitted('location-applied')).toBeUndefined()
    expect(wrapper.vm.applying).toBe(false)
  })

  it('连续两次 show 时前一条的清除定时器不会提前清掉后一条', async () => {
    const wrapper = mountPanel()
    await flushPromises()
    const vm = wrapper.vm

    vi.useFakeTimers()
    vm.show(false, '盒子未就绪')
    vi.advanceTimersByTime(3000)
    vm.show(false, '状态获取失败')
    vi.advanceTimersByTime(1000)
    expect(vm.message).toEqual({ ok: false, text: '状态获取失败' })
    vi.advanceTimersByTime(3000)
    expect(vm.message).toBeNull()
  })

  it('已应用 PC 推理、草稿为盒子时保存引擎仍弹重启确认并重启本地服务', async () => {
    // 回归：重启确认必须按 saved 推理位置判断——草稿切到盒子未应用时，
    // 本地服务仍按已应用路由运行，保存引擎不能静默不重启（issue #1081）
    api.speechStatus.mockResolvedValue({ running: true, reachable: true, ready: true, url: 'http://127.0.0.1:8765', msg: '' })
    api.updateSpeechEnv.mockResolvedValue({ ok: true, box_env_synced: true, msg: '已同步' })
    api.speechStop.mockResolvedValue({ ok: true, msg: '' })
    api.speechStart.mockResolvedValue({ ok: true, msg: '' })
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true)
    const wrapper = mountPanel({ inferenceLocation: 'box', savedInferenceLocation: 'pc' })
    await flushPromises()
    vi.spyOn(wrapper.vm, 'show').mockImplementation(() => {})
    wrapper.vm.wakeupEngine = 'kws'

    await wrapper.vm.saveEngine()

    expect(api.updateSpeechEnv).toHaveBeenCalledWith('kws')
    expect(confirmSpy).toHaveBeenCalled()
    expect(api.speechStop).toHaveBeenCalled()
    expect(api.speechStart).toHaveBeenCalled()
  })

  it('已应用盒子推理、草稿切回 PC 时启动按钮仍禁用', async () => {
    // 回归：启动按钮按 saved 推理位置判断——saved=box 时本地服务不属于
    // 已应用路由，即使草稿切回 pc 也不应放行（issue #1081）
    const wrapper = mountPanel({ inferenceLocation: 'pc', savedInferenceLocation: 'box' })
    await flushPromises()

    expect(wrapper.find('button.start-btn').attributes('disabled')).toBeDefined()
  })

  it('点击检查端口调用 port-check API 并展示后端诊断消息', async () => {
    api.speechPortCheck.mockResolvedValue({
      ok: true,
      port: 9765,
      in_use: true,
      pid: 4321,
      process_name: 'SpeechReleaseServer.exe',
      msg: '端口 9765 已被 PID 4321（SpeechReleaseServer.exe）占用，语音服务无法绑定该端口，请先释放',
    })
    const wrapper = mountPanel()
    await flushPromises()

    await wrapper.find('button.port-check-btn').trigger('click')
    await flushPromises()

    expect(api.speechPortCheck).toHaveBeenCalledTimes(1)
    expect(wrapper.vm.message).toEqual({
      ok: true,
      text: expect.stringContaining('SpeechReleaseServer.exe'),
    })
    // 诊断操作不刷新服务状态，也不触发状态请求
    expect(api.speechStatus).toHaveBeenCalledTimes(1)
  })

  it('端口检查失败时展示失败消息并复位 checking 状态', async () => {
    api.speechPortCheck.mockRejectedValue(new Error('请求超时'))
    const wrapper = mountPanel()
    await flushPromises()

    await wrapper.find('button.port-check-btn').trigger('click')
    await flushPromises()

    expect(wrapper.vm.message.ok).toBe(false)
    expect(wrapper.vm.message.text).toContain('端口检查失败')
    expect(wrapper.vm.checking).toBe(false)
    expect(wrapper.find('button.port-check-btn').attributes('disabled')).toBeUndefined()
  })
})
