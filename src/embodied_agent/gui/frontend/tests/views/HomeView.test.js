// SPDX-License-Identifier: Apache-2.0
import { flushPromises, shallowMount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import HomeView from '../../src/views/HomeView.vue'
import { makeTaskRecord, makeTaskSession } from '../fixtures/task_image.js'

const mocks = vi.hoisted(() => ({
  socket: { on: vi.fn(), off: vi.fn() },
  api: {
    getConfig: vi.fn(),
    getTaskImagePreview: vi.fn(),
    getHostIps: vi.fn(),
    textCommand: vi.fn(),
    updateConfig: vi.fn(),
    precheck: vi.fn(),
  },
}))

vi.mock('../../src/socket.js', () => ({ default: mocks.socket }))
vi.mock('../../src/api.js', () => ({ api: mocks.api }))

const makeInferenceState = () => ({
  location: 'pc',
  savedLocation: 'pc',
  boxIp: '',
  savedBoxIp: '',
  loaded: true,
})

const mountView = (inferenceLocationState = makeInferenceState()) => shallowMount(HomeView, {
  global: { provide: { inferenceLocationState } },
})

const registeredHandlers = () => Object.fromEntries(mocks.socket.on.mock.calls)

describe('HomeView', () => {
  beforeEach(() => {
    mocks.socket.on.mockReset()
    mocks.socket.off.mockReset()
    mocks.api.getConfig.mockReset().mockResolvedValue({})
    mocks.api.getTaskImagePreview.mockReset().mockResolvedValue({ session: makeTaskSession() })
    mocks.api.getHostIps.mockReset().mockResolvedValue({ ips: [] })
    mocks.api.textCommand.mockReset().mockResolvedValue({})
    mocks.api.updateConfig.mockReset().mockResolvedValue({ ok: true, restart_required: [] })
    mocks.api.precheck.mockReset().mockResolvedValue({ items: [] })
  })

  it('卸载时用原 handler 引用移除全部 Socket 监听器', async () => {
    const wrapper = mountView()
    await flushPromises()
    const handlers = registeredHandlers()

    expect(Object.keys(handlers)).toEqual(expect.arrayContaining([
      'connect',
      'disconnect',
      'state.update',
      'task_image.snapshot',
      'task_image.upsert',
      'task_image.activity',
    ]))

    wrapper.unmount()
    for (const [event, handler] of Object.entries(handlers)) {
      expect(mocks.socket.off).toHaveBeenCalledWith(event, handler)
    }
  })

  it('原子合并较新的图片记录和活动，并丢弃旧 revision', async () => {
    const wrapper = mountView()
    await flushPromises()
    const handlers = registeredHandlers()
    const nextActivity = { code: 'locating_block', params: { block_color: '红' } }
    const nextRecord = makeTaskRecord({
      record_id: 'record-2',
      sequence: 2,
      revision: 2,
      image_url: '/api/images/task-2.jpg',
    })

    handlers['task_image.upsert']({
      session_id: 'session-1',
      revision: 2,
      activity: nextActivity,
      record: nextRecord,
    })
    await nextTick()

    expect(wrapper.vm.imageSession.revision).toBe(2)
    expect(wrapper.vm.imageSession.activity).toEqual(nextActivity)
    expect(wrapper.vm.imageSession.records.map(record => record.record_id)).toEqual(['record-1', 'record-2'])

    handlers['task_image.activity']({
      session_id: 'session-1',
      revision: 2,
      activity: { code: 'stale' },
    })
    await nextTick()
    expect(wrapper.vm.imageSession.activity).toEqual(nextActivity)
  })

  it('收到其他会话的增量时重新读取完整快照', async () => {
    const wrapper = mountView()
    await flushPromises()
    const replacement = makeTaskSession({ session_id: 'session-2', revision: 1 })
    mocks.api.getTaskImagePreview.mockClear()
    mocks.api.getTaskImagePreview.mockResolvedValue({ session: replacement })

    registeredHandlers()['task_image.upsert']({
      session_id: 'session-2',
      revision: 2,
      activity: { code: 'working' },
      record: makeTaskRecord({ record_id: 'other-record' }),
    })
    await flushPromises()

    expect(mocks.api.getTaskImagePreview).toHaveBeenCalledOnce()
    expect(wrapper.vm.imageSession.session_id).toBe('session-2')
  })

  it('推理位置草稿与已保存值分离，失败时同时恢复位置和盒子 IP', async () => {
    const inferenceLocationState = makeInferenceState()
    inferenceLocationState.savedBoxIp = '192.168.1.20'
    const wrapper = mountView(inferenceLocationState)
    await flushPromises()

    wrapper.vm.selectInferenceLocation('box')
    wrapper.vm.speechBoxIp = '192.168.1.99'
    expect(inferenceLocationState.location).toBe('box')
    expect(inferenceLocationState.savedLocation).toBe('pc')

    wrapper.vm.revertInferenceLocation()
    expect(inferenceLocationState.location).toBe('pc')
    expect(inferenceLocationState.boxIp).toBe('192.168.1.20')
  })

  // issue #1077：四处 async 处理失败时必须显式提示，不得静默（事件处理 + 挂载加载）
  it('文本指令失败时 alert 提示具体原因（Agent 未启动等）', async () => {
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})
    const wrapper = mountView()
    await flushPromises()
    mocks.api.textCommand.mockRejectedValue(new Error('Agent 未启动'))

    await wrapper.vm.onTextCommand('启动任务')

    expect(alertSpy).toHaveBeenCalledWith('textCommand.sendFailed')
  })

  it('配置保存失败时 alert 提示且不再重读配置', async () => {
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})
    const wrapper = mountView()
    await flushPromises()
    mocks.api.getConfig.mockClear()
    mocks.api.updateConfig.mockRejectedValue(new Error('非法字段'))

    await wrapper.vm.onSaveConfig({ some_key: 'x' })

    expect(alertSpy).toHaveBeenCalledWith('configPanel.saveFailed')
    expect(mocks.api.getConfig).not.toHaveBeenCalled()
  })

  it('配置保存成功时提示需重启项并重读配置', async () => {
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})
    const wrapper = mountView()
    await flushPromises()
    mocks.api.getConfig.mockClear()
    mocks.api.updateConfig.mockResolvedValue({ ok: true, restart_required: ['web_port'] })

    await wrapper.vm.onSaveConfig({ web_port: '9090' })
    await flushPromises()

    expect(alertSpy).toHaveBeenCalledTimes(1)
    expect(alertSpy).toHaveBeenCalledWith('configPanel.restartRequiredweb_port')
    expect(mocks.api.getConfig).toHaveBeenCalledTimes(1)
  })

  it('预检失败时 alert 提示且保留旧 items', async () => {
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})
    const wrapper = mountView()
    await flushPromises()
    wrapper.vm.precheckItems = [{ name: 'robot', ok: true }]
    mocks.api.precheck.mockRejectedValue(new Error('预检异常'))

    await wrapper.vm.onPrecheck()

    expect(alertSpy).toHaveBeenCalledWith('precheckPanel.runFailed')
    expect(wrapper.vm.precheckItems).toEqual([{ name: 'robot', ok: true }])
  })

  it('挂载时配置加载失败 alert 提示而不是静默空白', async () => {
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})
    mocks.api.getConfig.mockRejectedValue(new Error('HTTP 503'))

    mountView()
    await flushPromises()

    expect(alertSpy).toHaveBeenCalledWith('configPanel.loadFailed')
  })
})
