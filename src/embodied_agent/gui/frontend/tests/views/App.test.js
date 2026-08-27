// SPDX-License-Identifier: Apache-2.0
import { flushPromises, shallowMount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import App from '../../src/App.vue'

const mocks = vi.hoisted(() => ({
  socket: { on: vi.fn(), off: vi.fn() },
  api: { getInferenceLocation: vi.fn() },
  setLocale: vi.fn(),
}))

vi.mock('../../src/socket.js', () => ({ default: mocks.socket }))
vi.mock('../../src/api.js', () => ({ api: mocks.api }))
vi.mock('../../src/i18n/index.js', () => ({ setLocale: mocks.setLocale }))

const mountApp = () => shallowMount(App, {
  global: {
    stubs: {
      RouterLink: true,
      RouterView: true,
      ServiceStatusBar: true,
    },
  },
})

describe('App', () => {
  beforeEach(() => {
    localStorage.clear()
    mocks.socket.on.mockReset()
    mocks.socket.off.mockReset()
    mocks.api.getInferenceLocation.mockReset()
  })

  it('挂载时只读取一次推理位置并同时初始化草稿和已保存值', async () => {
    mocks.api.getInferenceLocation.mockResolvedValue({ location: 'box', box_ip: '192.168.1.20' })
    const wrapper = mountApp()
    await flushPromises()

    expect(mocks.api.getInferenceLocation).toHaveBeenCalledOnce()
    expect(wrapper.vm.inferenceLocationState).toEqual({
      location: 'box',
      savedLocation: 'box',
      boxIp: '192.168.1.20',
      savedBoxIp: '192.168.1.20',
      loaded: true,
    })
  })

  it('读取失败时保留安全默认值并结束加载态', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    mocks.api.getInferenceLocation.mockRejectedValue(new Error('offline'))
    const wrapper = mountApp()
    await flushPromises()

    expect(wrapper.vm.inferenceLocationState).toEqual({
      location: 'pc',
      savedLocation: 'pc',
      boxIp: '',
      savedBoxIp: '',
      loaded: true,
    })
  })

  it('卸载时保留其他组件监听器并只移除自己的 handler', () => {
    mocks.api.getInferenceLocation.mockResolvedValue({ location: 'pc', box_ip: '' })
    const wrapper = mountApp()
    const handlers = Object.fromEntries(mocks.socket.on.mock.calls)

    wrapper.unmount()

    expect(mocks.socket.off).toHaveBeenCalledWith('connect', handlers.connect)
    expect(mocks.socket.off).toHaveBeenCalledWith('disconnect', handlers.disconnect)
    expect(mocks.socket.off).toHaveBeenCalledTimes(2)
  })
})
